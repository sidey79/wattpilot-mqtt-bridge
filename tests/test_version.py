import re
import unittest
from pathlib import Path

import wattpilot_mqtt_bridge

ROOT = Path(__file__).resolve().parents[1]


class VersionTest(unittest.TestCase):
    def test_version_file_is_semver(self) -> None:
        version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(version, r"^\d+\.\d+\.\d+(-[0-9A-Za-z.-]+)?$")
        self.assertEqual(wattpilot_mqtt_bridge.__version__, version)
