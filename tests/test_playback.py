from threading import Event, Thread, current_thread
import weakref
import unittest
from unittest.mock import patch

from support import EVENTS, commands as c, pumpEvents
from test_speech import SETTINGS
from aisound.playback import Playback


class Engine:
	def __init__(self):
		self.calls = []
		self.started = Event()
		self.cancelled = Event()
		self.closed = False
		self.block = False

	def render(self, generation, voice, parameters, rateMultiplier, style, text, feed):
		self.calls.append((generation, voice, parameters, rateMultiplier, style, text))
		self.started.set()
		if self.block:
			assert self.cancelled.wait(3), "Cancellation did not reach the core"
			return False
		return feed(b"\x01\x00\x01\x00" * 320)

	def cancel(self, generation):
		self.cancelled.set()

	def close(self):
		self.closed = True


class Player:
	def __init__(self):
		self.audio = []
		self.callbacks = []
		self.draining = Event()
		self.release = Event()
		self.release.set()
		self.stopped = Event()
		self.closed = False
		self.paused = False
		self.fail = False
		self.trim = True

	def feed(self, data, onDone=None):
		if self.fail:
			raise OSError("Device disconnected")
		self.audio.append(data)
		if onDone:
			self.callbacks.append(onDone)

	def idle(self):
		self.draining.set()
		assert self.release.wait(3), "Playback drain was never released"
		for callback in self.callbacks:
			callback()
		self.callbacks.clear()

	def stop(self):
		self.callbacks.clear()
		self.paused = False
		self.trim = True
		self.release.set()
		self.stopped.set()

	def pause(self, switch):
		self.paused = switch

	def close(self):
		self.closed = True

	def startTrimmingLeadingSilence(self, switch):
		self.trim = switch


class PlaybackTests(unittest.TestCase):
	def setUp(self):
		pumpEvents()
		self.engine, self.player = Engine(), Player()
		self.notifications = []
		self.playback = Playback(
			self.engine,
			self.player,
			lambda index: self.notifications.append(index),
			lambda: self.notifications.append("done"),
			lambda: self.notifications.append("error"),
		)
		self.addCleanup(self.playback.close)

	def waitForControl(self):
		p = self.playback
		with p.condition:
			self.assertTrue(
				p.condition.wait_for(
					lambda: p._stopDone == p._stopRequest and p._devicePaused == p.paused,
					timeout=3,
				),
			)

	def waitForNotification(self):
		callback = EVENTS.get(timeout=3)
		callback()
		pumpEvents()

	def test_index_and_done_wait_for_played_audio(self):
		self.player.release.clear()
		self.playback.submit(["甲", c.IndexCommand(5)], SETTINGS)
		self.assertTrue(self.player.draining.wait(3))
		pumpEvents()
		self.assertEqual(self.notifications, [])
		self.player.release.set()
		self.waitForNotification()
		if "done" not in self.notifications:
			self.waitForNotification()
		self.assertEqual(self.notifications, [5, "done"])

	def test_index_only_sequence(self):
		self.playback.submit([c.IndexCommand(1), c.IndexCommand(2)], SETTINGS)
		while "done" not in self.notifications:
			self.waitForNotification()
		self.assertEqual(self.notifications, [1, 2, "done"])
		self.assertEqual(self.player.audio, [])
		self.assertFalse(self.player.draining.is_set())

	def test_break_duration_is_not_rate_boosted(self):
		self.playback.submit([c.BreakCommand(25)], SETTINGS)
		self.waitForNotification()
		self.assertEqual(len(b"".join(self.player.audio)), 16000 * 4 * 25 // 1000)
		self.assertFalse(any(b"".join(self.player.audio)))
		self.assertFalse(self.player.trim)
		self.assertEqual(self.engine.calls, [])

	def test_zero_break_does_not_disable_trimming(self):
		self.playback.submit([c.BreakCommand(0)], SETTINGS)
		self.waitForNotification()
		self.assertTrue(self.player.trim)
		self.assertEqual(self.player.audio, [])

	def test_cancelled_break_does_not_change_new_stream_trimming(self):
		ready = self.playback._waitUntilReady
		checks = 0

		def cancelAfterReady(generation):
			nonlocal checks
			result = ready(generation)
			checks += 1
			if checks == 2:
				self.playback.cancel()
				self.waitForControl()
			return result

		with patch.object(self.playback, "_waitUntilReady", side_effect=cancelAfterReady):
			self.playback._play(0, [c.BreakCommand(20)], SETTINGS)
		self.assertTrue(self.player.trim)
		self.assertFalse(self.player.audio)

	def test_cancelled_work_does_not_prepare_text(self):
		self.playback.cancel()
		with patch("aisound.playback.iterSpeechOperations") as prepare:
			self.playback._play(0, ["discarded"], SETTINGS)
		prepare.assert_not_called()

	def test_idle_worker_releases_input(self):
		class TrackedText(str):
			pass

		released = Event()
		text = TrackedText("retained input")
		reference = weakref.ref(text, lambda _: released.set())
		self.playback.submit([text], SETTINGS)
		del text
		self.waitForNotification()
		self.assertTrue(released.wait(3), "Idle worker retained the completed speech sequence")
		self.assertIsNone(reference())

	def test_pause_retains_queue_and_resume(self):
		self.playback.pause(True)
		self.waitForControl()
		self.playback.submit(["甲"], SETTINGS)
		self.assertFalse(self.engine.started.is_set())
		self.assertFalse(self.player.stopped.is_set())
		self.playback.pause(False)
		self.waitForNotification()
		self.assertEqual(self.notifications, ["done"])
		self.assertEqual(self.engine.calls[0][-1], "甲")

	def test_cancel_while_paused_and_submit_new_speech(self):
		self.playback.pause(True)
		self.waitForControl()
		self.playback.submit(["旧", c.IndexCommand(1)], SETTINGS)
		self.playback.cancel()
		self.playback.submit(["新", c.IndexCommand(2)], SETTINGS)
		self.assertTrue(self.engine.cancelled.is_set(), "Native cancellation must not wait for audio control")
		while "done" not in self.notifications:
			self.waitForNotification()
		self.assertEqual([call[-1] for call in self.engine.calls], ["新"])
		self.assertEqual(self.notifications, [2, "done"])

	def test_cancel_discards_delayed_callbacks(self):
		self.player.release.clear()
		self.playback.submit(["旧", c.IndexCommand(7)], SETTINGS)
		self.assertTrue(self.player.draining.wait(3))
		callbacks = list(self.player.callbacks)
		self.playback.cancel()
		self.waitForControl()
		for callback in callbacks:
			callback()
		pumpEvents()
		self.assertEqual(self.notifications, [])

	def test_close_cancels_native_work_before_first_pcm(self):
		self.engine.block = True
		self.playback.submit(["甲"], SETTINGS)
		self.assertTrue(self.engine.started.wait(3))
		self.playback.close()
		self.assertFalse(self.playback.thread.is_alive())
		self.assertFalse(self.playback._controls.is_alive())
		self.assertTrue(self.engine.closed and self.player.closed)
		pumpEvents()
		self.assertEqual(self.notifications, [])

	def test_close_while_paused_is_idempotent(self):
		self.playback.pause(True)
		self.waitForControl()
		self.playback.submit(["甲"], SETTINGS)
		self.playback.close()
		self.playback.close()
		with patch.object(self.engine, "cancel") as cancel:
			self.playback.cancel()
		cancel.assert_not_called()
		self.assertFalse(self.playback.thread.is_alive())
		self.assertTrue(self.engine.closed and self.player.closed)

	def test_player_close_error_still_closes_engine(self):
		with patch.object(self.player, "close", side_effect=OSError("Close failed")):
			with self.assertRaisesRegex(OSError, "Close failed"):
				self.playback.close()
		self.assertTrue(self.engine.closed)
		self.assertFalse(self.playback.thread.is_alive())
		self.assertFalse(self.playback._controls.is_alive())

	def test_worker_start_failure_stops_control_thread(self):
		start = Thread.start
		owners = []

		def failWorker(thread):
			if thread.name == "AiSound5":
				raise MemoryError("Thread startup failed")
			owners.append(thread._target.__self__)
			start(thread)

		try:
			with patch("aisound.playback.Thread.start", failWorker):
				with self.assertRaisesRegex(MemoryError, "Thread startup"):
					Playback(Engine(), Player(), lambda _: None, lambda: None, lambda: None)
			self.assertFalse(owners[0]._controls.is_alive())
		finally:
			for owner in owners:
				owner._endControls()

	def test_cancel_interrupts_blocked_feed_even_with_pause_pending(self):
		entered, release = Event(), Event()
		pausePending = Event()
		pendingAudio = []
		stop = self.player.stop
		waitFor = self.playback.condition.wait_for

		def observeControl(predicate, timeout=None):
			result = waitFor(predicate, timeout)
			if current_thread() is self.playback._controls and self.playback.paused:
				pausePending.set()
			return result

		def stopAndRelease():
			stop()
			pendingAudio.clear()
			release.set()

		def feed(data, onDone=None):
			entered.set()
			self.assertTrue(release.wait(3))
			pendingAudio.append(data)

		with (
			patch.object(self.player, "feed", side_effect=feed),
			patch.object(self.player, "stop", side_effect=stopAndRelease),
			patch.object(self.playback.condition, "wait_for", side_effect=observeControl),
		):
			self.playback.submit(["旧", c.IndexCommand(1)], SETTINGS)
			try:
				self.assertTrue(entered.wait(3))
				self.playback.pause(True)
				self.assertTrue(pausePending.wait(1), "Pending pause must not block the control thread")
				self.playback.cancel()
				self.assertTrue(self.engine.cancelled.wait(3))
				self.assertTrue(self.player.stopped.wait(1), "Stop must interrupt blocked feed")
			finally:
				release.set()
			self.waitForControl()
			self.assertFalse(pendingAudio, "Cancelled feed survived the stop boundary")
		self.playback.submit(["新", c.IndexCommand(2)], SETTINGS)
		while "done" not in self.notifications:
			self.waitForNotification()
		self.assertEqual(self.notifications, [2, "done"])

	def test_control_failure_rejects_work_and_can_close(self):
		for stage in ("idle", "render", "drain"):
			with self.subTest(stage=stage):
				engine, player = Engine(), Player()
				errors = Event()
				playback = Playback(engine, player, lambda _: None, lambda: None, errors.set)
				try:
					if stage != "idle":
						engine.block = stage == "render"
						player.release.clear()
						playback.submit(["甲"], SETTINGS)
						self.assertTrue((engine.started if engine.block else player.draining).wait(3))
					with patch.object(player, "pause", side_effect=OSError("Device lost")):
						with self.assertLogs("aisound-tests", level="ERROR"):
							playback.pause(True)
							self.waitForNotification()
					self.assertTrue(errors.is_set())
					self.assertFalse(playback.submit(["discarded"], SETTINGS))
					self.assertTrue(engine.cancelled.wait(0.5), "Control failure did not cancel synthesis")
					self.assertTrue(player.stopped.wait(0.5), "Control failure did not unblock playback")
					playback.close()
				finally:
					# Release fake blocking calls even when testing the broken implementation.
					engine.cancelled.set()
					player.release.set()
					playback.close()
				self.assertFalse(playback.thread.is_alive())
				self.assertFalse(playback._controls.is_alive())
				self.assertTrue(engine.closed and player.closed)

	def test_stop_failure_unblocks_feed_before_close(self):
		entered = Event()
		self.player.release.clear()
		stop = self.player.stop
		remainingFailures = 3

		def stopAfterFailure():
			nonlocal remainingFailures
			if remainingFailures:
				remainingFailures -= 1
				raise OSError("Stop failed")
			stop()

		def blockedFeed(data, onDone=None):
			entered.set()
			self.assertTrue(self.player.release.wait(3))
			self.player.callbacks.append(lambda: self.notifications.append("stale"))

		with (
			patch.object(self.player, "feed", side_effect=blockedFeed),
			patch.object(self.player, "stop", side_effect=stopAfterFailure),
			self.assertLogs("aisound-tests", level="ERROR"),
		):
			try:
				self.playback.submit(["甲"], SETTINGS)
				self.assertTrue(entered.wait(3))
				self.playback.cancel()
				self.waitForNotification()
				with self.assertRaisesRegex(OSError, "Stop failed"):
					self.playback.close()
				self.assertFalse(self.engine.closed, "A running worker still owns the native handle")
				self.playback.close()
				self.assertTrue(self.player.stopped.is_set())
			finally:
				self.player.release.set()
		self.assertEqual(self.notifications, ["error"])
		self.assertFalse(self.player.callbacks)
		self.assertFalse(self.playback.thread.is_alive())
		self.assertFalse(self.playback._controls.is_alive())
		self.assertTrue(self.engine.closed and self.player.closed)

	def test_device_error_cancels_queue_and_reports_error(self):
		self.player.fail = True
		with self.assertLogs("aisound-tests", level="ERROR"):
			self.playback.submit(["甲", c.IndexCommand(4)], SETTINGS)
			self.waitForNotification()
		self.waitForControl()
		self.assertEqual(self.notifications, ["error"])
		self.assertTrue(self.engine.cancelled.is_set())
		self.player.fail = False
		self.playback.submit(["乙"], SETTINGS)
		self.waitForNotification()
		self.assertEqual(self.notifications, ["error", "done"])

	def test_sequence_is_copied_at_submission(self):
		self.playback.pause(True)
		self.waitForControl()
		sequence = ["甲"]
		self.playback.submit(sequence, SETTINGS)
		sequence[0] = "乙"
		self.playback.pause(False)
		self.waitForNotification()
		self.assertEqual(self.engine.calls[0][-1], "甲")


if __name__ == "__main__":
	unittest.main()
