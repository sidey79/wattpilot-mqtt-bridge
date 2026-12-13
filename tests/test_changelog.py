import logging
import unittest

from wattpilot_mqtt_bridge.changelog import ChangeLogger, format_value, is_sensitive


class ChangeLogTest(unittest.TestCase):
    def test_sensitive_names(self) -> None:
        for name in ("cak", "ccw", "wss", "wifis", "wifi_x", "ssid1", "passwd", "pwd", "key1", "token", "authx",
                     "hashy", "cards", "wak", "CAK"):
            self.assertTrue(is_sensitive(name), name)
        for name in ("amp", "frc", "ftt", "fte", "nrg", "car", "lmo"):
            self.assertFalse(is_sensitive(name), name)

    def test_values_hidden_and_truncated(self) -> None:
        self.assertEqual(format_value("cak", "supersecret"), "<hidden>")
        self.assertEqual(format_value("amp", 10), "10")
        self.assertTrue(len(format_value("nrg", list(range(200)))) <= 60)

    def test_logs_changes_only(self) -> None:
        log = ChangeLogger()
        with self.assertLogs("wattpilot_mqtt_bridge.changes", level=logging.INFO) as cm:
            log("amp", 10)  # first sight: not logged
            log("amp", 10)  # unchanged
            log("amp", 12)
            log("wss", "a")
            log("wss", "SuperSecretSSID")
        text = "\n".join(cm.output)
        self.assertEqual(len(cm.records), 2)
        self.assertIn("amp changed: 12", text)
        self.assertIn("wss changed: <hidden>", text)
        self.assertNotIn("SuperSecretSSID", text)
