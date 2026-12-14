"""Expose NVDA settings and manage one native synthesis/playback instance."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from contextlib import ExitStack
from typing import TYPE_CHECKING, cast

import addonHandler
import config
import nvwave
import speech
from autoSettingsUtils.driverSetting import BooleanDriverSetting, DriverSetting, NumericDriverSetting
from autoSettingsUtils.utils import StringParameterInfo
from speech.commands import (
	BreakCommand,
	CharacterModeCommand,
	IndexCommand,
	LangChangeCommand,
	PitchCommand,
	RateCommand,
	VolumeCommand,
)
from synthDriverHandler import (
	SynthDriver as BaseSynth,
	VoiceInfo,
	getSynth,
	synthIndexReached,
	synthDoneSpeaking,
)

from .engine import DLL_NAME, DLL_DIRECTORY, SAMPLE_RATE, Engine
from .playback import Playback
from .speech import SpeechSettings
from .text import RoutingSettings
from .voices import VOICE_LANGUAGES

if TYPE_CHECKING:
	from speech.types import SpeechSequence

addonHandler.initTranslation()


class SynthDriver(BaseSynth):
	name = "aisound"
	description = "AiSound 5"
	supportedCommands = {
		IndexCommand,
		CharacterModeCommand,
		LangChangeCommand,
		BreakCommand,
		PitchCommand,
		RateCommand,
		VolumeCommand,
	}
	supportedNotifications = {synthIndexReached, synthDoneSpeaking}
	supportedSettings = (
		BaseSynth.VoiceSetting(),
		BaseSynth.RateSetting(),
		# Translators: Speaking rate multiplier; 1.0 keeps the original speed.
		DriverSetting("rateMultiplier", _("Rate multiplier"), availableInSettingsRing=True, defaultVal="10"),
		BaseSynth.PitchSetting(),
		# Translators: The reading style used by Chinese voices.
		DriverSetting("style", _("Reading style"), availableInSettingsRing=True, defaultVal="1"),
		BaseSynth.VolumeSetting(),
		BooleanDriverSetting(
			"dualVoice",
			# Translators: Automatically route text between the primary and second voices.
			_("Dual voice mode"),
			availableInSettingsRing=True,
			defaultVal=True,
		),
		# Translators: Alternate voice for bilingual speech.
		DriverSetting("secondVoice", _("Second voice"), availableInSettingsRing=True, defaultVal="Catherine"),
		NumericDriverSetting(
			"secondRate",
			# Translators: Rate for the second voice.
			_("Second voice rate"),
			availableInSettingsRing=True,
			defaultVal=50,
		),
		NumericDriverSetting(
			"secondPitch",
			# Translators: Pitch for the second voice.
			_("Second voice pitch"),
			availableInSettingsRing=True,
			defaultVal=50,
		),
		NumericDriverSetting(
			"secondVolume",
			# Translators: Volume for the second voice.
			_("Second voice volume"),
			availableInSettingsRing=True,
			defaultVal=100,
		),
		# Translators: Minimum number of integer digits for spelling them out.
		DriverSetting("numberMode", _("Number reading"), availableInSettingsRing=True, defaultVal="4"),
		# Translators: Route digits to the preceding voice instead of the current language voice.
		BooleanDriverSetting("numbersFollow", _("Numbers follow the previous voice"), defaultVal=False),
		BooleanDriverSetting(
			"punctuationFollow",
			# Translators: Route punctuation to the preceding language.
			_("Punctuation follows the previous voice"),
			defaultVal=True,
		),
	)

	@classmethod
	def check(cls) -> bool:
		return all((DLL_DIRECTORY / name).is_file() for name in (DLL_NAME, "Resource.irf", "Resource.en.irf"))

	def __init__(self) -> None:
		self._canSave = False
		self._terminated = False
		self._playback = None
		self._voice = "YanPing"
		self._lastIndex: int | None = None
		self._speaking = False
		self.rate, self.pitch, self.volume = 50, 50, 100
		self.style = "1"
		self.rateMultiplier = "10"
		self.secondVoice = "Catherine"
		self.secondRate, self.secondPitch, self.secondVolume = 50, 50, 100
		self.dualVoice, self.numbersFollow, self.punctuationFollow = True, False, True
		self.numberMode = "4"
		super().__init__()
		with ExitStack() as cleanup:
			_ = cleanup.callback(super().terminate)
			engine = Engine()
			_ = cleanup.callback(engine.close)
			try:
				device = cast("Mapping[str, str]", config.conf["audio"])["outputDevice"]
			except KeyError:
				device = cast("Mapping[str, str]", config.conf["speech"])["outputDevice"]
			player = nvwave.WavePlayer(
				channels=2,
				samplesPerSec=SAMPLE_RATE,
				bitsPerSample=16,
				outputDevice=device,
			)
			_ = cleanup.callback(player.close)
			self._playback = Playback(engine, player, self._onIndex, self._onDone, self._onError)
			_ = cleanup.pop_all()

	def initSettings(self) -> None:
		self._canSave = True
		try:
			super().initSettings()
		except BaseException:
			self._canSave = False
			self.terminate()
			raise

	def saveSettings(self) -> None:
		if self._canSave:
			super().saveSettings()

	def _getAvailableVoices(self) -> OrderedDict[str, VoiceInfo]:
		names = (
			# Translators: Voice name and language in the synthesizer settings.
			("BabyXu", _("Baby Xu, Mandarin")),
			# Translators: Voice name and language in the synthesizer settings.
			("DaLong", _("Da Long, Cantonese")),
			# Translators: Voice name and language in the synthesizer settings.
			("DonaldDuck", _("Donald Duck, Mandarin")),
			# Translators: Voice name and language in the synthesizer settings.
			("DuoXu", _("Duo Xu, Mandarin")),
			# Translators: Voice name and language in the synthesizer settings.
			("JiuXu", _("Jiu Xu, Mandarin")),
			# Translators: Voice name and language in the synthesizer settings.
			("XiaoFeng", _("Xiao Feng, Mandarin")),
			# Translators: Voice name and language in the synthesizer settings.
			("XiaoMei", _("Xiao Mei, Cantonese")),
			# Translators: Voice name and language in the synthesizer settings.
			("XiaoPing", _("Xiao Ping, Mandarin")),
			# Translators: Voice name and language in the synthesizer settings.
			("YanPing", _("Yan Ping, Mandarin")),
			# Translators: Voice name and language in the synthesizer settings.
			("Catherine", _("Catherine, English")),
		)
		return OrderedDict(
			(voice, VoiceInfo(voice, displayName, VOICE_LANGUAGES[voice])) for voice, displayName in names
		)

	def _get_availableSecondvoices(self) -> OrderedDict[str, VoiceInfo]:
		return self.availableVoices

	def _get_availableStyles(self) -> dict[str, StringParameterInfo]:
		return {
			# Translators: Chinese words are read continuously, using native style 1.
			"1": StringParameterInfo("1", _("Continuous (default)")),
			# Translators: Native style 0 separates and lengthens Chinese syllables.
			"0": StringParameterInfo("0", _("Separated characters")),
			# Translators: The engine's third style; it can sound the same as continuous reading.
			"2": StringParameterInfo("2", _("Native style 2")),
		}

	def _get_availableRatemultipliers(self) -> dict[str, StringParameterInfo]:
		return {
			str(n): StringParameterInfo(
				str(n),
				# Translators: Speaking rate multiplier, for example 1.5 times.
				_("{factor} times").format(factor=f"{n / 10:.1f}"),
			)
			for n in range(10, 61)
		}

	def _get_availableNumbermodes(self) -> dict[str, StringParameterInfo]:
		return {
			str(n): StringParameterInfo(
				str(n),
				# Translators: Number of digits at which to spell an integer digit by digit.
				_("Read {count} or more digits one at a time").format(count=n),
			)
			for n in range(2, 17)
		}

	def _get_voice(self) -> str:
		return self._voice

	def _set_voice(self, value: str) -> None:
		if value not in VOICE_LANGUAGES:
			raise ValueError("Unknown voice")
		if value != self._voice:
			self.cancel()
			self._voice = value
			if self.secondVoice == value:
				self.secondVoice = "YanPing" if value == "Catherine" else "Catherine"

	def _get_secondVoice(self) -> str:
		return self._secondVoice

	def _set_secondVoice(self, value: str) -> None:
		if value not in VOICE_LANGUAGES:
			raise ValueError("Unknown second voice")
		self._secondVoice = value

	def _get_rate(self) -> int:
		return self._rate

	def _set_rate(self, value: int) -> None:
		self._rate = max(0, min(100, int(value)))

	def _get_rateMultiplier(self) -> str:
		return self._rateMultiplier

	def _set_rateMultiplier(self, value: str) -> None:
		self._rateMultiplier = str(max(10, min(60, int(value))))

	def _get_pitch(self) -> int:
		return self._pitch

	def _set_pitch(self, value: int) -> None:
		self._pitch = max(0, min(100, int(value)))

	def _get_style(self) -> str:
		return self._style

	def _set_style(self, value: str) -> None:
		if value not in ("0", "1", "2"):
			raise ValueError("Unknown reading style")
		self._style = value

	def _get_volume(self) -> int:
		return self._volume

	def _set_volume(self, value: int) -> None:
		self._volume = max(0, min(100, int(value)))

	def _get_lastIndex(self) -> int | None:
		return self._lastIndex

	def _get_isSpeaking(self) -> bool:
		return self._speaking

	def _onIndex(self, index: int) -> None:
		self._lastIndex = index
		synthIndexReached.notify(synth=self, index=index)

	def _onDone(self) -> None:
		self._speaking = False
		synthDoneSpeaking.notify(synth=self)

	def _onError(self) -> None:
		if getSynth() is self:
			speech.cancelSpeech()
		self.cancel()

	def speak(self, speechSequence: SpeechSequence) -> None:
		if self._terminated or self._playback is None:
			return
		snapshot = SpeechSettings(
			RoutingSettings(
				self.voice,
				self.secondVoice,
				self.dualVoice,
				self.numbersFollow,
				self.punctuationFollow,
				int(self.numberMode),
			),
			(self.rate, self.pitch, self.volume),
			(self.secondRate, self.secondPitch, self.secondVolume),
			int(self.rateMultiplier),
			int(self.style),
		)
		self._speaking = self._playback.submit(speechSequence, snapshot)

	def cancel(self) -> None:
		self._speaking = False
		if self._playback is not None:
			self._playback.cancel()

	def pause(self, switch: bool) -> None:
		if self._playback is not None:
			self._playback.pause(switch)

	def terminate(self) -> None:
		if self._terminated:
			return
		self._terminated = True
		self._speaking = False
		try:
			if self._playback is not None:
				self._playback.close()
		finally:
			super().terminate()
