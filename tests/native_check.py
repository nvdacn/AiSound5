"""Run with each Python architecture after scons; no audio device or NVDA installation is needed."""

import argparse
import ctypes as c
import gc
import hashlib
import json
from pathlib import Path
import struct
import sys
from threading import Event, Thread
from time import perf_counter
from types import ModuleType


ROOT = Path(__file__).resolve().parents[1]
package = ModuleType("aisound")
package.__path__ = [str(ROOT / "addon/synthDrivers/aisound")]
sys.modules[package.__name__] = package

from aisound.engine import DLL_NAME, Engine, VoiceParameters, _OUTPUT  # noqa: E402
from aisound.voices import VOICE_IDS  # noqa: E402


class MemoryCounters(c.Structure):
	_fields_ = [("size", c.c_uint32), ("faults", c.c_uint32)] + [
		(name, c.c_size_t)
		for name in (
			"peakWorkingSet",
			"workingSet",
			"peakPagedPool",
			"pagedPool",
			"peakNonPagedPool",
			"nonPagedPool",
			"pagefile",
			"peakPagefile",
			"private",
		)
	]


def memoryUsage():
	gc.collect()
	kernel = c.WinDLL("kernel32", use_last_error=True)
	kernel.GetCurrentProcess.restype = c.c_void_p
	kernel.GetProcessHandleCount.argtypes = (c.c_void_p, c.POINTER(c.c_uint32))
	kernel.K32GetProcessMemoryInfo.argtypes = (c.c_void_p, c.POINTER(MemoryCounters), c.c_uint32)
	process = kernel.GetCurrentProcess()
	counters = MemoryCounters(size=c.sizeof(MemoryCounters))
	handles = c.c_uint32()
	assert kernel.K32GetProcessMemoryInfo(process, c.byref(counters), c.sizeof(counters))
	assert kernel.GetProcessHandleCount(process, c.byref(handles))
	return counters.private, handles.value


def render(
	engine,
	voice="YanPing",
	text="欢迎使用语音合成器，测试结束。",
	parameters=(50, 50, 100),
	rateMultiplier=10,
	style=1,
):
	blocks, first = [], []
	start = perf_counter()

	def receive(data):
		if not first:
			first.append(perf_counter() - start)
		blocks.append(data)
		return True

	assert engine.render(0, voice, parameters, rateMultiplier, style, text, receive)
	pcm = b"".join(blocks)
	return pcm, {
		"first_pcm_ms": round(first[0] * 1000, 3) if first else None,
		"render_ms": round((perf_counter() - start) * 1000, 3),
		"audio_ms": len(pcm) / 64,
		"sha256": hashlib.sha256(pcm).hexdigest(),
	}


def check():
	assert c.sizeof(VoiceParameters) == 40
	assert VoiceParameters.boost.offset == 16 and VoiceParameters.style.offset == 32
	start = perf_counter()
	engine = Engine()
	results = {
		"bits": struct.calcsize("P") * 8,
		"dll": DLL_NAME,
		"open_ms": round((perf_counter() - start) * 1000, 3),
		"voices": {},
	}
	try:
		for voice in VOICE_IDS:
			text = (
				"Welcome to the speech synthesizer. Testing one two three."
				if voice == "Catherine"
				else "欢迎使用语音合成器，测试结束。"
			)
			pcm, result = render(engine, voice, text)
			assert pcm and any(pcm), voice
			assert all(left == right for left, right in struct.iter_unpack("<hh", pcm))
			results["voices"][voice] = result
			slow, _ = render(engine, voice, text, parameters=(25, 50, 100))
			fast, _ = render(engine, voice, text, parameters=(75, 50, 100))
			assert len(slow) > len(fast), (voice, "Rate did not change audio duration")
			low, _ = render(engine, voice, text, parameters=(50, 25, 100))
			high, _ = render(engine, voice, text, parameters=(50, 75, 100))
			assert low != high, (voice, "Pitch did not change PCM")
			quiet, _ = render(engine, voice, text, parameters=(50, 50, 50))
			assert len(quiet) == len(pcm)
			assert (
				0
				< max(abs(s[0]) for s in struct.iter_unpack("<h", quiet))
				< max(abs(s[0]) for s in struct.iter_unpack("<h", pcm))
			), (voice, "Volume did not change amplitude")
			assert render(engine, voice, text)[0] == pcm, (voice, "Settings leaked into the next render")
			assert not render(engine, voice, " [ \t\u3000 " * 64)[0], (
				voice,
				"Silent-only segment produced PCM",
			)
		results["voice_settings_checked"] = len(VOICE_IDS)
		styles = [render(engine, text="苹果", style=style) for style in (0, 1, 2)]
		# Style 0 lengthens/separates syllables; the normal default must not select it.
		assert len(styles[0][0]) > len(styles[1][0]) * 1.5
		assert render(engine, text="苹果")[0] == styles[1][0]
		results["styles"] = {str(style): result for style, (_, result) in enumerate(styles)}
		pcm, boosted = render(engine, rateMultiplier=30)
		assert boosted["audio_ms"] < results["voices"]["YanPing"]["audio_ms"] * 0.5
		results["boost_3x"] = boosted
		pcm, maximumBoost = render(engine, rateMultiplier=60)
		assert maximumBoost["audio_ms"] < boosted["audio_ms"]
		results["boost_6x"] = maximumBoost
		pcm, _ = render(engine, parameters=(50, 50, 0))
		assert pcm and not any(pcm), "Volume zero must preserve silent PCM"
		for rate in (0, 100):
			pcm, _ = render(engine, parameters=(rate, rate, 100))
			assert pcm and any(pcm)
		assert render(engine, text="")[0] == b""
		assert render(engine, text="😀𠮷测试")[0]
		for text in ("测试\0隐藏", "\ud800", "x" * 32001):
			callback = _OUTPUT(lambda *_: 1)
			parameters = VoiceParameters(40, 100, 50, 50, 1, 2, False, 1)
			assert (
				engine.lib.HAS_NVDA_Render(
					engine.handle,
					0,
					3,
					c.byref(parameters),
					text,
					len(text),
					callback,
					None,
				)
				< 0
			)
		try:
			engine.render(0, "YanPing", (50, 50, 100), 10, 1, "测试", lambda _: 1 / 0)
		except ZeroDivisionError:
			pass
		else:
			raise AssertionError("Callback exception was swallowed")
		# Identical repeated output also detects stale Sonic tails and per-request state leakage.
		expected = render(engine, text="甲乙丙丁", rateMultiplier=30)[0]
		beforeMemory, beforeHandles = memoryUsage()
		for _ in range(12):
			assert render(engine, text="甲乙丙丁", rateMultiplier=30)[0] == expected
		afterMemory, afterHandles = memoryUsage()
		results["repeated_render_private_growth_bytes"] = afterMemory - beforeMemory
		results["repeated_render_handle_growth"] = afterHandles - beforeHandles
		assert afterMemory - beforeMemory < 4 * 1024 * 1024
		assert afterHandles == beforeHandles
		entered, release = Event(), Event()
		completed = []

		def receive(data):
			entered.set()
			assert release.wait(5)
			return True

		worker = Thread(
			target=lambda: completed.append(
				engine.render(0, "YanPing", (50, 50, 100), 10, 1, "连续合成测试" * 100, receive),
			),
		)
		worker.start()
		try:
			assert entered.wait(5), "No first PCM callback"
			try:
				render(engine, text="overlapping request")
			except RuntimeError as error:
				assert "Only one render" in str(error)
			else:
				raise AssertionError("Concurrent render on one handle was accepted")
			start = perf_counter()
			engine.cancel(1)
			release.set()
			worker.join(5)
			assert not worker.is_alive() and completed == [False]
			results["cancel_ms"] = round((perf_counter() - start) * 1000, 3)
		finally:
			release.set()
			worker.join(5)
		assert not engine.render(0, "YanPing", (50, 50, 100), 10, 1, "旧请求", lambda _: True)
		assert engine.render(1, "YanPing", (50, 50, 100), 10, 1, "新请求", lambda _: True)
	finally:
		engine.close()
		engine.close()
	first, second = Engine(), Engine()
	try:
		first.close()
		assert render(second, text="共享资源")[0]
	finally:
		first.close()
		second.close()
	beforeMemory, beforeHandles = memoryUsage()
	for _ in range(8):
		engine = Engine()
		try:
			assert render(engine, text="启动关闭")[0]
		finally:
			engine.close()
	afterMemory, afterHandles = memoryUsage()
	results["reopen_private_growth_bytes"] = afterMemory - beforeMemory
	results["reopen_handle_growth"] = afterHandles - beforeHandles
	assert afterMemory - beforeMemory < 4 * 1024 * 1024
	assert afterHandles == beforeHandles
	return results


if __name__ == "__main__":
	parser = argparse.ArgumentParser()
	parser.add_argument("--output", type=Path, required=True)
	parser.add_argument("--compare", type=Path)
	args = parser.parse_args()
	results = check()
	if args.compare:
		reference = json.loads(args.compare.read_text(encoding="utf-8"))
		for voice, result in results["voices"].items():
			assert result["sha256"] == reference["voices"][voice]["sha256"], voice
		for key in ("boost_3x", "boost_6x"):
			assert results[key]["sha256"] == reference[key]["sha256"], key
		for style, result in results["styles"].items():
			assert result["sha256"] == reference["styles"][style]["sha256"], style
	args.output.parent.mkdir(parents=True, exist_ok=True)
	args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
	print(f"Native {results['bits']}-bit checks passed; report: {args.output}")
