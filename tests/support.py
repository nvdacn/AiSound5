import importlib.util
import logging
from pathlib import Path
from queue import Queue
import sys
from types import ModuleType


ROOT = Path(__file__).resolve().parents[1]
EVENTS = Queue()


def module(name, **attributes):
	value = ModuleType(name)
	value.__dict__.update(attributes)
	sys.modules[name] = value
	return value


# Only the host boundary is stubbed; tests can load NVDA's real commands via NVDA_SOURCE.
def loadCommands():
	import os

	commandsPath = os.environ.get("NVDA_SOURCE")
	if commandsPath:
		path = Path(commandsPath) / "speech/commands.py"
		spec = importlib.util.spec_from_file_location("speech.commands", path)
		commands = importlib.util.module_from_spec(spec)
		sys.modules[spec.name] = commands
		spec.loader.exec_module(commands)
		return commands
	return module(
		"speech.commands",
		**{name: value for name, value in globals().items() if name.endswith("Command")},
	)


class IndexCommand:
	def __init__(self, index):
		self.index = index


class CharacterModeCommand:
	def __init__(self, state):
		self.state = state


class LangChangeCommand:
	def __init__(self, lang):
		self.lang = lang


class BreakCommand:
	def __init__(self, time=0):
		self.time = time


class PhonemeCommand:
	def __init__(self, ipa, text=None):
		self.ipa, self.text = ipa, text


class BaseProsodyCommand:
	def __init__(self, offset=0, multiplier=1):
		self._offset, self._multiplier = offset, multiplier


class RateCommand(BaseProsodyCommand):
	pass


class PitchCommand(BaseProsodyCommand):
	pass


class VolumeCommand(BaseProsodyCommand):
	pass


logger = logging.getLogger("aisound-tests")
logger.debugWarning = logger.warning
module("logHandler", log=logger)
module("config", conf={})
module("synthDriverHandler", getSynth=lambda: None)
module("speech", __path__=[])
commands = loadCommands()
module("characterProcessing", processSpeechSymbol=lambda lang, char: {"!": "exclamation"}.get(char, char))
module("queueHandler", eventQueue=EVENTS, queueFunction=lambda queue, func: queue.put(func))
module("aisound", __path__=[str(ROOT / "addon/synthDrivers/aisound")])


def pumpEvents():
	while not EVENTS.empty():
		EVENTS.get_nowait()()
