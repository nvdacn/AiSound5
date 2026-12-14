import builtins
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from support import module
import synthDriverHandler
from aisound.speech import iterSpeechOperations


class BaseSynth:
	def __init_subclass__(cls):
		for name in list(vars(cls)):
			if name.startswith("_get_"):
				attribute = name[5:]
				setattr(cls, attribute, property(getattr(cls, name), getattr(cls, "_set_" + attribute, None)))

	@classmethod
	def setting(cls, *args, **kwargs):
		return SimpleNamespace(args=args, **kwargs)

	VoiceSetting = RateSetting = PitchSetting = VolumeSetting = setting

	def __init__(self):
		self.registered = True

	def initSettings(self):
		self.loadSettings()

	def loadSettings(self, onlyChanged=False):
		conf = driver.config.conf.get("speech", {}).get(self.name, {})
		for setting in self.supportedSettings:
			if setting.args and setting.args[0] in conf:
				setattr(self, setting.args[0], conf[setting.args[0]])

	def saveSettings(self):
		pass

	def terminate(self):
		self.registered = False

	@property
	def availableVoices(self):
		return self._getAvailableVoices()


synthDriverHandler.SynthDriver = BaseSynth
synthDriverHandler.VoiceInfo = lambda id, name, language: SimpleNamespace(id=id, name=name, language=language)
synthDriverHandler.synthIndexReached = object()
synthDriverHandler.synthDoneSpeaking = object()
module("addonHandler", initTranslation=lambda: None)
module("nvwave", WavePlayer=Mock())
module("autoSettingsUtils", __path__=[])
module(
	"autoSettingsUtils.driverSetting",
	BooleanDriverSetting=BaseSynth.setting,
	DriverSetting=BaseSynth.setting,
	NumericDriverSetting=BaseSynth.setting,
)
module("autoSettingsUtils.utils", StringParameterInfo=lambda id, name: SimpleNamespace(id=id, name=name))
with patch.object(builtins, "_", lambda text: text, create=True):
	from aisound import driver


class DriverTests(unittest.TestCase):
	def setUp(self):
		self.addCleanup(patch.stopall)
		patch.object(builtins, "_", lambda text: text, create=True).start()
		self.engineClass = patch.object(driver, "Engine").start()
		self.engine = self.engineClass.return_value
		self.playerClass = patch.object(driver.nvwave, "WavePlayer").start()
		self.playbackClass = patch.object(driver, "Playback").start()
		self.playback = self.playbackClass.return_value
		self.playback.submit.return_value = True
		patch.object(
			driver.config,
			"conf",
			{"audio": {"outputDevice": "device-id"}, "speech": {"aisound": {}}},
		).start()

	def create(self):
		synth = driver.SynthDriver()
		self.addCleanup(synth.terminate)
		return synth

	def test_settings_contract_and_submission_snapshot(self):
		synth = self.create()
		self.assertEqual(synth.voice, "YanPing")
		for name in ("voice", "secondVoice", "style", "rateMultiplier", "numberMode"):
			self.assertIn(getattr(synth, name), getattr(synth, f"available{name.capitalize()}s"))
		synth.voice = "DaLong"
		synth.rateMultiplier = "25"
		synth.secondRate = 70
		synth.speak(["test"])
		snapshot = self.playback.submit.call_args.args[1]
		self.assertEqual(snapshot.routing.primaryVoice, "DaLong")
		self.assertEqual(snapshot.rateMultiplier, 25)
		self.assertEqual(snapshot.secondaryParameters, (70, 50, 100))
		synth.secondRate = 20
		self.assertEqual(snapshot.secondaryParameters[0], 70)
		self.playerClass.assert_called_once_with(
			channels=2,
			samplesPerSec=16000,
			bitsPerSample=16,
			outputDevice="device-id",
		)

	def test_multiplier_is_direct_and_defaults_to_original_speed(self):
		synth = self.create()
		synth.initSettings()
		synth.speak(["甲"])
		self.assertEqual(self.playback.submit.call_args.args[1].rateMultiplier, 10)
		synth.rateMultiplier = "60"
		synth.speak(["甲"])
		self.assertEqual(self.playback.submit.call_args.args[1].rateMultiplier, 60)
		synth.rateMultiplier = "10"
		synth.speak(["甲"])
		self.assertEqual(self.playback.submit.call_args.args[1].rateMultiplier, 10)

	def test_reading_style_defaults_and_snapshot(self):
		synth = self.create()
		setting = next(s for s in synth.supportedSettings if s.args and s.args[0] == "style")
		self.assertEqual(setting.defaultVal, "1")
		self.assertTrue(setting.availableInSettingsRing)
		self.assertEqual(synth.style, "1")
		self.assertEqual(set(synth.availableStyles), {"0", "1", "2"})
		synth.speak(["苹果"])
		continuous = self.playback.submit.call_args.args[1]
		self.assertEqual(continuous.style, 1)
		for style in synth.availableStyles:
			synth.style = style
			synth.speak(["苹果"])
			self.assertEqual(self.playback.submit.call_args.args[1].style, int(style))
		self.assertEqual(continuous.style, 1)
		with self.assertRaises(ValueError):
			synth.style = "invalid"
		self.assertEqual(synth.style, "2")

	def test_switching_primary_keeps_a_distinct_second_voice(self):
		synth = self.create()
		synth.voice = "Catherine"
		self.assertEqual(synth.secondVoice, "YanPing")
		synth.voice = "YanPing"
		self.assertEqual(synth.secondVoice, "Catherine")

	def test_all_voice_pairs_and_dual_mode_keep_independent_parameters(self):
		synth = self.create()
		synth.rate, synth.pitch, synth.volume = primaryParams = (25, 35, 80)
		synth.secondRate, synth.secondPitch, synth.secondVolume = secondaryParams = (75, 65, 40)
		for primary in synth.availableVoices:
			previous = synth.voice
			cancelCount = self.playback.cancel.call_count
			synth.voice = primary
			synth.voice = primary
			self.assertEqual(self.playback.cancel.call_count, cancelCount + (primary != previous))
			for secondary in synth.availableSecondvoices:
				synth.secondVoice = secondary
				for dual in (False, True):
					with self.subTest(primary=primary, secondary=secondary, dual=dual):
						synth.dualVoice = dual
						synth.speak(["中文English"])
						sequence, snapshot = self.playback.submit.call_args.args
						ops = list(iterSpeechOperations(sequence, snapshot))
						chinese = secondary if dual and primary == "Catherine" else primary
						english = "Catherine" if dual and "Catherine" in (primary, secondary) else primary
						self.assertEqual(ops[0].voice, chinese)
						self.assertEqual(ops[-1].voice, english)
						self.assertEqual("".join(op.text for op in ops), "中文English")
						for op in ops:
							self.assertEqual(
								op.parameters,
								primaryParams if op.voice == primary else secondaryParams,
							)
		self.engineClass.assert_called_once()
		self.playerClass.assert_called_once()
		self.playbackClass.assert_called_once()

	def test_custom_settings_reload_into_next_submission(self):
		synth = self.create()
		driver.config.conf["speech"]["aisound"].update(
			secondVoice="DaLong",
			secondRate=80,
			secondPitch=25,
			secondVolume=60,
			dualVoice=False,
			numbersFollow=True,
			punctuationFollow=False,
			numberMode="16",
			rateMultiplier="27",
			style="0",
		)
		synth.loadSettings(onlyChanged=True)
		synth.speak(["after"])
		after = self.playback.submit.call_args.args[1]
		self.assertEqual(after.routing.secondaryVoice, "DaLong")
		self.assertEqual(after.secondaryParameters, (80, 25, 60))
		self.assertEqual(
			(after.routing.dualVoice, after.routing.numbersFollow, after.routing.punctuationFollow),
			(False, True, False),
		)
		self.assertEqual((after.routing.numberThreshold, after.rateMultiplier, after.style), (16, 27, 0))

	def test_old_output_device_configuration(self):
		driver.config.conf = {"speech": {"outputDevice": "old-device"}}
		self.create()
		self.assertEqual(self.playerClass.call_args.kwargs["outputDevice"], "old-device")

	def test_partial_initialization_closes_resources(self):
		self.playbackClass.side_effect = RuntimeError("Thread creation failed")
		with self.assertRaisesRegex(RuntimeError, "Thread creation"):
			driver.SynthDriver()
		self.engine.close.assert_called_once()
		self.playerClass.return_value.close.assert_called_once()

	def test_device_initialization_failure_closes_engine(self):
		self.playerClass.side_effect = OSError("No device")
		with self.assertRaisesRegex(OSError, "No device"):
			driver.SynthDriver()
		self.engine.close.assert_called_once()

	def test_termination_unregisters_even_on_close_error(self):
		synth = self.create()
		self.playback.close.side_effect = OSError("Close failed")
		with self.assertRaisesRegex(OSError, "Close failed"):
			synth.terminate()
		self.assertFalse(synth.registered)
		synth.terminate()
		self.playback.close.assert_called_once()

	def test_rejected_submission_is_not_speaking(self):
		synth = self.create()
		self.playback.submit.return_value = False
		synth.speak(["甲"])
		self.assertFalse(synth.isSpeaking)


if __name__ == "__main__":
	unittest.main()
