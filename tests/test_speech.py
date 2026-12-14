from dataclasses import replace
import unittest
from unittest.mock import patch

from support import commands as c
from aisound.speech import SpeechSettings, SpeechSegment, iterSpeechOperations
from aisound.text import RoutingSettings, TextRouter, getNumberText
from aisound import speech, text as textModule


SETTINGS = SpeechSettings(RoutingSettings(), (50, 50, 100), (30, 20, 70), 10)


class SpeechTests(unittest.TestCase):
	def test_language_and_independent_prosody(self):
		ops = list(
			iterSpeechOperations(
				[
					c.RateCommand(multiplier=2),
					c.PitchCommand(offset=10),
					c.VolumeCommand(multiplier=0.5),
					"你好hello",
					c.RateCommand(),
					"hello",
					c.LangChangeCommand("zh-HK"),
					"你好",
				],
				replace(SETTINGS, routing=RoutingSettings(secondaryVoice="Catherine")),
			),
		)
		self.assertEqual(
			[(op.voice, op.parameters) for op in ops],
			[
				("YanPing", (100, 60, 50)),
				("Catherine", (60, 30, 35)),
				("Catherine", (30, 30, 35)),
				("YanPing", (50, 60, 50)),
			],
		)

	def test_zero_base_and_clipping(self):
		settings = replace(SETTINGS, primaryParameters=(0, 0, 0))
		ops = list(
			iterSpeechOperations([c.RateCommand(offset=20), c.PitchCommand(offset=-20), "甲"], settings),
		)
		self.assertEqual(ops[0].parameters, (20, 0, 0))

	def test_parameters_reset_between_sequences(self):
		list(iterSpeechOperations([c.RateCommand(offset=20), "甲"], SETTINGS))
		self.assertEqual(
			list(iterSpeechOperations(["甲"], SETTINGS))[0].parameters,
			SETTINGS.primaryParameters,
		)

	def test_cantonese_language_reset(self):
		router = TextRouter(RoutingSettings(secondaryVoice="XiaoMei"))
		router.setLanguage("zh-HK")
		self.assertEqual(list(router.iterRuns("你好")), [("XiaoMei", "你好")])
		router.setLanguage(None)
		self.assertEqual(list(router.iterRuns("你好")), [("YanPing", "你好")])

	def test_mixed_language_numbers_and_punctuation(self):
		for follow in (True, False):
			with self.subTest(follow=follow):
				runs = list(
					TextRouter(RoutingSettings(numbersFollow=follow, punctuationFollow=follow)).iterRuns(
						"hi1234!你好",
					),
				)
				self.assertEqual(runs[0], ("Catherine", "hi"))
				self.assertEqual(runs[1][0], "Catherine" if follow else "YanPing")
				self.assertTrue(runs[-1][1].endswith("你好"))
		self.assertEqual(
			list(TextRouter(RoutingSettings()).iterRuns("a\u0301é ΩЖ𠀀ㄅ汉")),
			[("Catherine", "a\u0301é "), ("YanPing", "ΩЖ𠀀ㄅ汉")],
		)

	def test_adjacent_strings_keep_decimal(self):
		for length in (0, 510, 511, 512):
			for parts in (("3", ".", "14"), ("123", "4"), ("1,", "234")):
				with self.subTest(length=length, parts=parts):
					sequence = ["甲" * length, *parts]
					self.assertEqual(
						list(iterSpeechOperations(sequence, SETTINGS)),
						list(iterSpeechOperations(["".join(sequence)], SETTINGS)),
					)

	def test_chinese_word_is_one_native_segment(self):
		expected = [SpeechSegment("YanPing", SETTINGS.primaryParameters, "苹果")]
		self.assertEqual(list(iterSpeechOperations(["苹果"], SETTINGS)), expected)
		self.assertEqual(list(iterSpeechOperations(["苹", "果"], SETTINGS)), expected)

	def test_numbers_for_all_chinese_voices(self):
		for voice in ("YanPing", "XiaoMei", "DonaldDuck"):
			self.assertEqual(getNumberText("１２.０３", 4, voice), "十二 点 零 三")
		self.assertEqual(getNumberText("1234", 4, "Catherine"), "one two three four")
		self.assertEqual(getNumberText("1234", 5, "Catherine"), "one thousand two hundred thirty four")
		self.assertEqual(getNumberText("００１", 4, "YanPing"), "零 零 一")
		self.assertEqual(getNumberText("001", 4, "Catherine"), "zero zero one")
		self.assertEqual(getNumberText("101000", 7, "YanPing"), "十万一千")
		self.assertEqual(getNumberText("100010", 7, "YanPing"), "十万零一十")

	def test_long_spelling_prepares_only_the_next_segment(self):
		sequence = [c.CharacterModeCommand(True), "a" * 10000]
		with patch("aisound.speech._getCharacterText", wraps=speech._getCharacterText) as spell:
			ops = iterSpeechOperations(sequence, SETTINGS)
			first = next(ops)
			self.assertLessEqual(spell.call_count, 1024)
			self.assertEqual(" ".join([first.text] + [op.text for op in ops]).split(), ["a"] * 10000)

	def test_long_number_is_spelled_incrementally_including_its_tail(self):
		with patch("aisound.text.unicodedata.decimal", wraps=textModule.unicodedata.decimal) as decimal:
			ops = iterSpeechOperations(["1" * 10000 + "02"], SETTINGS)
			first = next(ops)
			self.assertLessEqual(decimal.call_count, 1024)
			self.assertEqual(
				"".join([first.text] + [op.text for op in ops]).split(),
				["一"] * 10000 + ["零", "二"],
			)

	def test_spelling_symbols_and_phoneme_fallback(self):
		ops = list(
			iterSpeechOperations(
				[
					c.CharacterModeCommand(True),
					"a1!",
					c.CharacterModeCommand(False),
					c.PhonemeCommand("x", "测试"),
				],
				SETTINGS,
			),
		)
		self.assertIn("exclamation", "".join(op.text for op in ops))
		self.assertTrue(ops[-1].text.endswith("测试"))
		self.assertEqual(list(iterSpeechOperations([c.PhonemeCommand("x")], SETTINGS)), [])

	def test_indices_and_breaks_keep_order(self):
		index, pause = c.IndexCommand(42), c.BreakCommand(25)
		ops = list(iterSpeechOperations([index, "甲", pause, "乙", index], SETTINGS))
		self.assertIs(ops[0], index)
		self.assertIs(ops[2], pause)
		self.assertIs(ops[-1], index)

	def test_silent_segments_preserve_commands_and_embedded_pauses(self):
		index, pause = c.IndexCommand(42), c.BreakCommand(25)
		for text in (" ", "-", "[", "\n", "\t\u3000"):
			with self.subTest(text=text):
				self.assertEqual(
					list(iterSpeechOperations([text * 10000, index, pause], SETTINGS)),
					[index, pause],
				)
		for text in ("[hello", "测试[测试", "苹果[", "甲" * 511 + "[乙"):
			with self.subTest(text=text):
				settings = replace(SETTINGS, routing=RoutingSettings(dualVoice=False))
				self.assertEqual("".join(op.text for op in iterSpeechOperations([text], settings)), text)

	def test_long_unicode_is_bounded_and_valid(self):
		for suffix, expected in (("尾", "尾"), ("\ud800\0尾", "\ufffd 尾")):
			with self.subTest(suffix=suffix):
				text = "甲😀" * 20000 + suffix
				ops = list(iterSpeechOperations([text], SETTINGS))
				self.assertTrue(all(isinstance(op, SpeechSegment) and len(op.text) <= 512 for op in ops))
				joined = "".join(op.text for op in ops)
				self.assertEqual(joined, "甲😀" * 20000 + expected)
				joined.encode("utf-16-le")

	def test_surrogate_pair_is_preserved(self):
		self.assertEqual(list(iterSpeechOperations(["\ud83d\ude00"], SETTINGS))[0].text, "😀")
		for length in (0, 511, 512, 2048):
			with self.subTest(length=length):
				ops = list(iterSpeechOperations(["甲" * length + "\ud83d", "", "\ude00"], SETTINGS))
				self.assertEqual("".join(op.text for op in ops), "甲" * length + "😀")


if __name__ == "__main__":
	unittest.main()
