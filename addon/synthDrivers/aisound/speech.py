"""Translate NVDA speech commands into bounded synthesis and playback operations."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from itertools import groupby
from operator import itemgetter
from typing import TYPE_CHECKING, cast

import characterProcessing
from logHandler import log
from speech.commands import (
	BaseProsodyCommand,
	BreakCommand,
	CharacterModeCommand,
	IndexCommand,
	LangChangeCommand,
	PhonemeCommand,
	PitchCommand,
	RateCommand,
	VolumeCommand,
)

from .text import RoutingSettings, TextRouter, getNumberText
from .voices import VOICE_LANGUAGES

if TYPE_CHECKING:
	from speech.types import SequenceItemT

	from .engine import SpeechParameters

_PROSODY_FIELDS = {RateCommand: 0, PitchCommand: 1, VolumeCommand: 2}
_MAX_SEGMENT_CHARACTERS = 512


@dataclass(frozen=True)
class SpeechSettings:
	routing: RoutingSettings
	primaryParameters: SpeechParameters
	secondaryParameters: SpeechParameters
	rateMultiplier: int  # Tenths, matching the NVDA setting IDs.
	style: int = 1


@dataclass(frozen=True)
class SpeechSegment:
	voice: str
	parameters: SpeechParameters
	text: str


def _applyProsody(bases: SpeechParameters, changes: list[BaseProsodyCommand | None]) -> SpeechParameters:
	# NVDA 2023.1+ stores the original offset/multiplier here; public conversions use the primary voice.
	def value(index: int) -> int:
		base, change = bases[index], changes[index]
		if change is None:
			return base
		return min(100, max(0, int(base * change._multiplier + change._offset)))

	return value(0), value(1), value(2)


def _getCharacterText(char: str, voice: str) -> str:
	if char.isdecimal():
		return getNumberText(char, 2, voice)
	if char.isascii() and char.isalpha():
		return char
	return str(characterProcessing.processSpeechSymbol(VOICE_LANGUAGES[voice], char))


def _iterJoinedText(sequence: Sequence[SequenceItemT]) -> Iterator[SequenceItemT]:
	# Only commands delimit text; a string boundary can split a word, number or surrogate pair.
	for isText, items in groupby(sequence, lambda item: isinstance(item, str)):
		if isText:
			yield "".join(cast("Iterator[str]", items))
		else:
			yield from items


def iterSpeechOperations(
	sequence: Sequence[SequenceItemT],
	settings: SpeechSettings,
) -> Iterator[SpeechSegment | IndexCommand | BreakCommand]:
	router = TextRouter(settings.routing)
	isSpelling = False
	changes: list[BaseProsodyCommand | None] = [None, None, None]
	for item in _iterJoinedText(sequence):
		if isinstance(item, PhonemeCommand):
			item = item.text or ""
		if isinstance(item, str):
			item = item.replace("\0", " ")
			if not item.isascii():
				try:
					_ = item.encode("utf-16-le")
				except UnicodeEncodeError:
					item = item.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")
			for voice, runs in groupby(router.iterRuns(item, isSpelling), key=itemgetter(0)):
				bases = (
					settings.primaryParameters
					if voice == settings.routing.primaryVoice
					else settings.secondaryParameters
				)
				parameters = _applyProsody(bases, changes)
				pending = ""
				for _, text in runs:
					pending += (
						" ".join(_getCharacterText(ch, voice) for ch in text) + " " if isSpelling else text
					)
					while len(pending) > _MAX_SEGMENT_CHARACTERS:
						cut = (
							max(
								pending.rfind(" ", 1, _MAX_SEGMENT_CHARACTERS + 1),
								pending.rfind("[", 1, _MAX_SEGMENT_CHARACTERS),
							)
							+ 1
							or _MAX_SEGMENT_CHARACTERS
						)
						chunk = pending[:cut]
						if chunk.replace("[", "").strip():
							yield SpeechSegment(voice, parameters, chunk)
						pending = pending[cut:]
				if pending.replace("[", "").strip():
					yield SpeechSegment(voice, parameters, pending.rstrip() if isSpelling else pending)
		elif isinstance(item, (IndexCommand, BreakCommand)):
			yield item
		elif isinstance(item, CharacterModeCommand):
			isSpelling = item.state
		elif isinstance(item, LangChangeCommand):
			router.setLanguage(item.lang)
		elif isinstance(item, (RateCommand, PitchCommand, VolumeCommand)):
			changes[_PROSODY_FIELDS[type(item)]] = item
		else:
			log.debugWarning("Unsupported speech item: %r", item)
