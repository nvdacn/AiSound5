import ast
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]


class SourceTests(unittest.TestCase):
	def test_nvda_2023_python_syntax(self):
		for path in (ROOT / "addon/synthDrivers/aisound").glob("*.py"):
			with self.subTest(path=path.name):
				ast.parse(path.read_text(encoding="utf-8"), filename=str(path), feature_version=(3, 7))


if __name__ == "__main__":
	unittest.main()
