"""Own synthesis, audio control and playback notifications for one driver instance."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Sequence
from functools import partial
from threading import Condition, Lock, Thread
from typing import TYPE_CHECKING

import queueHandler
from logHandler import log
from speech.commands import IndexCommand

from .engine import Engine, SAMPLE_RATE
from .speech import SpeechSegment, SpeechSettings, iterSpeechOperations

if TYPE_CHECKING:
	import nvwave
	from speech.types import SequenceItemT

_PCM_BLOCK_BYTES = SAMPLE_RATE * 4 // 100  # Release the device lock between 10 ms of audio.
_SILENCE = bytes(_PCM_BLOCK_BYTES)


def _join(thread: Thread) -> None:
	try:
		thread.join()
	except RuntimeError:
		# Windows can fail the native wait after Python has already signalled thread exit.
		if thread.ident is None or thread.is_alive():
			raise
		log.warning("AiSound5 thread exited but join failed", exc_info=True)


class Playback:
	def __init__(
		self,
		engine: Engine,
		player: nvwave.WavePlayer,
		onIndex: Callable[[int], None],
		onDone: Callable[[], None],
		onError: Callable[[], None],
	) -> None:
		self.engine, self.player = engine, player
		self.onIndex, self.onDone, self.onError = onIndex, onDone, onError
		self.condition = Condition()
		self._deviceLock = Lock()
		self.queue: deque[tuple[int, int, tuple[SequenceItemT, ...], SpeechSettings]] = deque()
		self.generation = self.serial = 0
		self.paused = self.closed = False
		self._streamGeneration = 0
		self._hasAudio = False
		self._stopRequest = self._stopDone = 0
		self._devicePaused = self._controlExit = False
		self._deviceFailed = False
		self._controls = Thread(target=self._controlDevice, name="AiSound5 audio control", daemon=True)
		self.thread = Thread(target=self._work, name="AiSound5", daemon=True)
		self._controls.start()
		try:
			self.thread.start()
		except BaseException:
			self._endControls()
			raise

	def submit(self, sequence: Sequence[SequenceItemT], settings: SpeechSettings) -> bool:
		with self.condition:
			if self.closed or self._deviceFailed:
				return False
			self.serial += 1
			self.queue.append((self.generation, self.serial, tuple(sequence), settings))
			self.condition.notify_all()
			return True

	def cancel(self) -> None:
		with self.condition:
			if self.closed:
				return
			self.generation += 1
			# The native call only updates an atomic flag; device I/O stays off the caller thread.
			self.engine.cancel(self.generation)
			self.queue.clear()
			self.paused = False
			self._stopRequest += 1
			self.condition.notify_all()

	def pause(self, switch: bool) -> None:
		with self.condition:
			if self.closed or self._deviceFailed:
				return
			self.paused = switch
			self.condition.notify_all()

	def close(self) -> None:
		with self.condition:
			# A failed stop must allow cleanup to be retried while the worker still owns resources.
			if not hasattr(self, "player"):
				return
			self.cancel()
			self.closed = True
		self._endControls()
		if self._deviceFailed and self.thread.is_alive():
			self._stopDevice()
		_join(self.thread)
		try:
			self.player.close()
		finally:
			# The callbacks hold the driver, and the driver owns this playback instance.
			del self.onIndex, self.onDone, self.onError, self.player
			self.engine.close()

	def _endControls(self) -> None:
		with self.condition:
			self._controlExit = True
			self.condition.notify_all()
		_join(self._controls)

	def _stopDevice(self) -> None:
		if not self._deviceLock.acquire(blocking=False):
			# Interrupt a blocked feed, then clear anything it queued after this stop.
			self.player.stop()
			_ = self._deviceLock.acquire()
		try:
			self.player.stop()
		finally:
			self._deviceLock.release()

	def _controlDevice(self) -> None:
		while True:
			with self.condition:
				_ = self.condition.wait_for(
					lambda: self._stopRequest != self._stopDone
					or self.paused != self._devicePaused
					or self._controlExit,
				)
				ticket = self._stopRequest
				stop = ticket != self._stopDone
				pause = self.paused
				if self._controlExit and not stop:
					return
			try:
				if stop:
					self._stopDevice()
				elif not self._deviceLock.acquire(timeout=0.01):
					# A pending pause must yield to cancellation if the device stops progressing.
					continue
				else:
					try:
						self.player.pause(pause)
					finally:
						self._deviceLock.release()
				with self.condition:
					self._stopDone = ticket
					self._devicePaused = False if stop else pause
					self.condition.notify_all()
			except Exception:
				log.exception("AiSound5 audio control failed")
				with self.condition:
					self._deviceFailed = True
					self.cancel()
					generation = self.generation
				self._notify(generation, self.onError)
				try:
					self._stopDevice()
				except Exception:
					log.exception("AiSound5 could not stop the failed audio device")
				return

	def _waitUntilReady(self, generation: int) -> bool:
		with self.condition:
			_ = self.condition.wait_for(
				lambda: generation != self.generation
				or self.closed
				or self._deviceFailed
				or (not self.paused and not self._devicePaused and self._stopDone == self._stopRequest),
			)
			return generation == self.generation and not self.closed and not self._deviceFailed

	def _send(
		self,
		generation: int,
		data: bytes,
		onDone: Callable[[], None] | None = None,
	) -> None:
		offset = 0
		while self._waitUntilReady(generation):
			# A stop must not finish between checking the generation and feeding the device.
			with self._deviceLock:
				with self.condition:
					if generation != self.generation or self.closed or self._deviceFailed:
						return
					if self.paused or self._devicePaused or self._stopDone != self._stopRequest:
						continue
				end = offset + _PCM_BLOCK_BYTES
				isLastBlock = end >= len(data)
				self.player.feed(
					data[offset:end],
					onDone=onDone if isLastBlock else None,
				)
				if data:
					self._hasAudio = True
				if isLastBlock:
					return
				offset = end

	def _notify(
		self,
		generation: int,
		callback: Callable[..., None],
		*args: int,
		serial: int | None = None,
	) -> None:
		def deliver() -> None:
			if (
				self.generation == generation
				and not self.closed
				and (serial is None or serial == self.serial)
			):
				callback(*args)

		queueHandler.queueFunction(queueHandler.eventQueue, deliver)

	def _work(self) -> None:
		while True:
			with self.condition:
				_ = self.condition.wait_for(lambda: self.closed or bool(self.queue))
				if self.closed:
					return
				generation, serial, sequence, settings = self.queue.popleft()
			if generation != self._streamGeneration:
				self._streamGeneration = generation
				self._hasAudio = False
			try:
				self._play(generation, sequence, settings)
				if not self._waitUntilReady(generation):
					continue
				with self.condition:
					shouldDrain = not self.queue
				if shouldDrain:
					if self._hasAudio:
						self.player.idle()
					self._hasAudio = False
					self._notify(generation, self.onDone, serial=serial)
			except Exception:
				log.exception("AiSound5 playback failed")
				with self.condition:
					if generation != self.generation:
						continue
					self.cancel()
					self._notify(self.generation, self.onError)
			finally:
				del sequence

	def _play(self, generation: int, sequence: Sequence[SequenceItemT], settings: SpeechSettings) -> None:
		if not self._waitUntilReady(generation):
			return

		def feed(data: bytes) -> bool:
			self._send(generation, data)
			return self._waitUntilReady(generation)

		for op in iterSpeechOperations(sequence, settings):
			if not self._waitUntilReady(generation):
				return
			if isinstance(op, SpeechSegment):
				if not self.engine.render(
					generation,
					op.voice,
					op.parameters,
					settings.rateMultiplier,
					settings.style,
					op.text,
					feed,
				):
					return
			elif isinstance(op, IndexCommand):
				if self._hasAudio:
					self._send(
						generation,
						b"",
						onDone=partial(self._notify, generation, self.onIndex, op.index),
					)
				else:
					self._notify(generation, self.onIndex, op.index)
			else:
				remaining = SAMPLE_RATE * max(0, op.time) // 1000 * 4
				if not remaining:
					continue
				# Modern WavePlayer otherwise trims an explicit leading BreakCommand.
				with self._deviceLock:
					with self.condition:
						if generation != self.generation or self.closed or self._deviceFailed:
							return
					if hasattr(self.player, "startTrimmingLeadingSilence"):
						self.player.startTrimmingLeadingSilence(False)
				while remaining and self._waitUntilReady(generation):
					count = min(remaining, len(_SILENCE))
					self._send(generation, _SILENCE[:count])
					remaining -= count
