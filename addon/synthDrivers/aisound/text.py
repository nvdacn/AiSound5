"""Route text between voices and expand numbers without preparing whole utterances."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import re
import unicodedata

from .voices import VOICE_LANGUAGES


_PUNCTUATION = "。，、；：？！（）《》〈〉～!,;:_?-."
_PAUSES = str.maketrans(dict.fromkeys(_PUNCTUATION, "["))
_TOKENS = re.compile(
	r"(?P<number>(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:[ \t]*\.\d+)*)"
	+ r"|(?P<newline>[\n-\r\x1c-\x1e\x85\u2028\u2029](?:[ \t]*[\n-\r\x1c-\x1e\x85\u2028\u2029])*)"
	+ r"|[^\d\n-\r\x1c-\x1e\x85\u2028\u2029]{1,256}",
)
_DIGITS_ZH = "零一二三四五六七八九"
_SMALL_EN = "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
_TENS = "zero ten twenty thirty forty fifty sixty seventy eighty ninety".split()


def _englishInteger(number: int) -> str:
	if number < 20:
		return _SMALL_EN[number]
	if number < 100:
		tens, rest = divmod(number, 10)
		return _TENS[tens] + (" " + _SMALL_EN[rest] if rest else "")
	for unit, name in (
		(10**15, "quadrillion"),
		(10**12, "trillion"),
		(10**9, "billion"),
		(10**6, "million"),
		(1000, "thousand"),
		(100, "hundred"),
	):
		if number >= unit:
			head, tail = divmod(number, unit)
			words = _englishInteger(head) + " " + name
			return words + (" " + _englishInteger(tail) if tail else "")
	raise ValueError("Invalid number")


def _chineseInteger(digits: str) -> str:
	digits = digits.lstrip("0")
	if not digits:
		return "零"
	words: list[str] = []
	needsZero = False
	for i, digit in enumerate(digits):
		power = len(digits) - i - 1
		if digit != "0":
			if needsZero:
				words.append("零")
			if digit != "1" or words or power % 4 != 1:
				words.append(_DIGITS_ZH[int(digit)])
			words.append(("", "十", "百", "千")[power % 4])
			needsZero = False
		else:
			needsZero = True
		if power and power % 4 == 0 and any(d != "0" for d in digits[max(0, i - 3) : i + 1]):
			words.append(("", "万", "亿", "兆")[power // 4])
			needsZero = False
	return "".join(words)


def _iterNumberChunks(raw: str, threshold: int, voice: str) -> Iterator[str]:
	isFraction = raw.count(".") == 1
	for i, part in enumerate(re.finditer(r"\d+", raw.replace(",", ""))):
		digits = part[0]
		if i:
			yield " dot " if voice == "Catherine" else " 点 "
		shouldSpell = (
			len(digits) >= threshold
			or (len(digits) > 1 and unicodedata.decimal(digits[0]) == 0)
			or (i == 1 and isFraction)
		)
		if shouldSpell:
			names = _SMALL_EN if voice == "Catherine" else _DIGITS_ZH
			for start in range(0, len(digits), 128):
				if start:
					yield " "
				yield " ".join(names[unicodedata.decimal(ch)] for ch in digits[start : start + 128])
		elif voice == "Catherine":
			yield _englishInteger(int(digits))
		else:
			yield _chineseInteger(str(int(digits)))


def getNumberText(raw: str, threshold: int, voice: str) -> str:
	return "".join(_iterNumberChunks(raw, threshold, voice))


@dataclass(frozen=True)
class RoutingSettings:
	primaryVoice: str = "YanPing"
	secondaryVoice: str = "Catherine"
	dualVoice: bool = True
	numbersFollow: bool = False
	punctuationFollow: bool = True
	numberThreshold: int = 4


class TextRouter:
	def __init__(self, settings: RoutingSettings) -> None:
		self.settings = settings
		self.contextVoice = self.previousVoice = settings.primaryVoice

	def setLanguage(self, tag: str | None) -> None:
		settings = self.settings
		voice = settings.primaryVoice
		if settings.dualVoice and tag:
			target = tag.replace("-", "_").lower()
			primary = VOICE_LANGUAGES[settings.primaryVoice].lower()
			secondary = VOICE_LANGUAGES[settings.secondaryVoice].lower()
			root = target.split("_", 1)[0]
			if target == secondary or (root != primary[:2] and root == secondary[:2]):
				voice = settings.secondaryVoice
		self.contextVoice = self.previousVoice = voice

	def _getVoice(self, char: str) -> str:
		settings = self.settings
		if not settings.dualVoice or settings.primaryVoice == settings.secondaryVoice:
			return settings.primaryVoice
		if char.isspace():
			return self.previousVoice
		if "a" <= char <= "z" or "A" <= char <= "Z":
			root = "en"
		elif "\u4e00" <= char <= "\u9fa5":
			root = "zh"
		else:
			if unicodedata.category(char).startswith("M"):
				return self.previousVoice
			if char.isdecimal():
				return self.previousVoice if settings.numbersFollow else self.contextVoice
			if not char.isalpha():
				return self.previousVoice if settings.punctuationFollow else self.contextVoice
			name = unicodedata.name(char, "")
			if "LATIN" in name:
				root = "en"
			elif name.startswith(("CJK ", "BOPOMOFO ")):
				root = "zh"
			else:
				return self.contextVoice
		for voice in (self.contextVoice, settings.primaryVoice, settings.secondaryVoice):
			if VOICE_LANGUAGES[voice].startswith(root):
				return voice
		return settings.primaryVoice

	def iterRuns(self, text: str, isSpelling: bool = False) -> Iterator[tuple[str, str]]:
		"""Protect whole numeric tokens before routing neutral punctuation."""

		def iterPlainRuns(start: int, end: int) -> Iterator[tuple[str, str]]:
			if not self.settings.dualVoice or self.settings.primaryVoice == self.settings.secondaryVoice:
				for offset in range(start, end, 256):
					chunk = text[offset : min(offset + 256, end)]
					yield self.settings.primaryVoice, chunk if isSpelling else chunk.translate(_PAUSES)
				return
			group = start
			for i in range(start, end):
				voice = self._getVoice(text[i])
				if voice != self.previousVoice or i - group >= 256:
					if group < i:
						yield (
							self.previousVoice,
							text[group:i] if isSpelling else text[group:i].translate(_PAUSES),
						)
					group = i
				self.previousVoice = voice
			if group < end:
				yield (
					self.previousVoice,
					text[group:end] if isSpelling else text[group:end].translate(_PAUSES),
				)

		if isSpelling:
			yield from iterPlainRuns(0, len(text))
		else:
			for match in _TOKENS.finditer(text):
				if match.lastgroup == "newline":
					yield self.previousVoice, "["
					continue
				if match.lastgroup != "number":
					yield from iterPlainRuns(*match.span())
					continue
				self.previousVoice = self._getVoice(match[0][0])
				if self.previousVoice == "Catherine":
					yield self.previousVoice, " "
				for words in _iterNumberChunks(match[0], self.settings.numberThreshold, self.previousVoice):
					yield self.previousVoice, words
				if self.previousVoice == "Catherine":
					yield self.previousVoice, " "
