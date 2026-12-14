"""Bind the native ABI and own its synchronous render handle and callbacks."""

from __future__ import annotations

import ctypes
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path
from typing import Tuple

from .voices import VOICE_IDS

SpeechParameters = Tuple[int, int, int]

DLL_DIRECTORY = Path(__file__).resolve().parent
SAMPLE_RATE = 16000
DLL_NAME = "HKAISound64.dll" if ctypes.sizeof(ctypes.c_void_p) == 8 else "HKAISound32.dll"
_OUTPUT = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p)
_HAS_E_CANCELLED = -9


class VoiceParameters(ctypes.Structure):
	_pack_ = 8
	_fields_ = [
		("size", ctypes.c_uint32),
		("volume", ctypes.c_int32),
		("speed", ctypes.c_int32),
		("pitch", ctypes.c_int32),
		("boost", ctypes.c_double),
		("channel", ctypes.c_int32),
		("trimSilence", ctypes.c_bool),
		("style", ctypes.c_int32),
	]


@lru_cache(maxsize=1)
def _loadLibrary() -> ctypes.WinDLL:
	lib = ctypes.WinDLL(str(DLL_DIRECTORY / DLL_NAME))
	lib.HAS_NVDA_Open.argtypes = (ctypes.POINTER(ctypes.c_void_p),)
	lib.HAS_NVDA_Open.restype = ctypes.c_int32
	lib.HAS_NVDA_Close.argtypes = (ctypes.c_void_p,)
	lib.HAS_NVDA_Close.restype = None
	lib.HAS_NVDA_Cancel.argtypes = (ctypes.c_void_p, ctypes.c_uint64)
	lib.HAS_NVDA_Cancel.restype = None
	lib.HAS_NVDA_Render.argtypes = (
		ctypes.c_void_p,
		ctypes.c_uint64,
		ctypes.c_uint32,
		ctypes.POINTER(VoiceParameters),
		ctypes.c_wchar_p,
		ctypes.c_uint32,
		_OUTPUT,
		ctypes.c_void_p,
	)
	lib.HAS_NVDA_Render.restype = ctypes.c_int32
	lib.HAS_NVDA_Error.argtypes = ()
	lib.HAS_NVDA_Error.restype = ctypes.c_wchar_p
	return lib


class Engine:
	def __init__(self) -> None:
		self.lib = _loadLibrary()
		self.handle = ctypes.c_void_p()
		self._check(self.lib.HAS_NVDA_Open(ctypes.byref(self.handle)))

	def _check(self, result: int) -> None:
		if result != 0:
			raise RuntimeError(f"HKAISound error {result}: {self.lib.HAS_NVDA_Error()}")

	def render(
		self,
		generation: int,
		voice: str,
		parameters: SpeechParameters,
		rateMultiplier: int,
		style: int,
		text: str,
		feed: Callable[[bytes], bool],
	) -> bool:
		failures: list[BaseException] = []

		@_OUTPUT
		def receive(samples: int, frames: int, user: int | None) -> int:
			try:
				return int(feed(ctypes.string_at(samples, frames * 4)))
			except BaseException as error:
				# Exceptions must never unwind through the C callback boundary.
				failures.append(error)
				return 0

		nativeParameters = VoiceParameters(
			ctypes.sizeof(VoiceParameters),
			parameters[2],
			parameters[0],
			parameters[1],
			rateMultiplier / 10,
			2,
			False,
			style,
		)
		units = len(text.encode("utf-16-le")) // 2
		result = self.lib.HAS_NVDA_Render(
			self.handle,
			generation,
			VOICE_IDS[voice],
			ctypes.byref(nativeParameters),
			text,
			units,
			receive,
			None,
		)
		if failures:
			raise failures.pop()
		if result == _HAS_E_CANCELLED:
			return False
		self._check(result)
		return True

	def cancel(self, generation: int) -> None:
		self.lib.HAS_NVDA_Cancel(self.handle, generation)

	def close(self) -> None:
		if self.handle:
			self.lib.HAS_NVDA_Close(self.handle)
			self.handle = ctypes.c_void_p()
