import tempfile
import unittest
from pathlib import Path

from wattpilot_mqtt_bridge.config import ConfigError, DEFAULT_PROPERTIES, load_config, parse_mqtt_url


class ConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.pw = Path(self.tmp.name) / "pw"
        self.pw.write_text("test-secret\n", encoding="utf-8")

    def env(self, **extra: str) -> dict[str, str]:
        return {"WATTPILOT_HOST": "10.0.0.1", "WATTPILOT_PASSWORD_FILE": str(self.pw), **extra}

    def test_defaults_are_read_only_with_full_property_list(self) -> None:
        cfg = load_config(self.env())
        self.assertEqual(cfg.wattpilot_password, "test-secret")  # trailing newline stripped
        self.assertFalse(cfg.write_enabled)
        self.assertEqual((cfg.mqtt_host, cfg.mqtt_port), ("fhem", 1883))
        self.assertEqual(cfg.client_id, "wattpilot2mqtt")
        self.assertEqual(cfg.base_topic, "wattpilot")
        self.assertEqual(" ".join(cfg.properties), DEFAULT_PROPERTIES)
        self.assertEqual(
            cfg.properties,
            "nrg car wh eto amp alw lmo err frc psm ftt fte esk cco fre fwv rssi".split(),
        )

    def test_write_switch(self) -> None:
        self.assertTrue(load_config(self.env(WATTPILOT_WRITE_ENABLED="true")).write_enabled)
        self.assertFalse(load_config(self.env(WATTPILOT_WRITE_ENABLED="no")).write_enabled)


    def test_password_from_env(self) -> None:
        env = {"WATTPILOT_HOST": "h", "WATTPILOT_PASSWORD": "env-secret"}
        self.assertEqual(load_config(env).wattpilot_password, "env-secret")

    def test_file_wins_over_env(self) -> None:
        cfg = load_config(self.env(WATTPILOT_PASSWORD="env-secret"))
        self.assertEqual(cfg.wattpilot_password, "test-secret")

    def test_empty_file_variable_falls_back_to_env(self) -> None:
        env = {"WATTPILOT_HOST": "h", "WATTPILOT_PASSWORD_FILE": "", "WATTPILOT_PASSWORD": "env-secret"}
        self.assertEqual(load_config(env).wattpilot_password, "env-secret")

    def test_no_password_at_all(self) -> None:
        with self.assertRaises(ConfigError) as ctx:
            load_config({"WATTPILOT_HOST": "h"})
        self.assertNotIn("env-secret", str(ctx.exception))

    def test_missing_or_empty_password_file(self) -> None:
        with self.assertRaises(ConfigError):
            load_config(self.env(WATTPILOT_PASSWORD_FILE=str(self.pw) + ".missing"))
        self.pw.write_text("\n", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(self.env())

    def test_error_does_not_leak_secret(self) -> None:
        self.pw.write_text("", encoding="utf-8")
        with self.assertRaises(ConfigError) as ctx:
            load_config(self.env())
        self.assertNotIn("test-secret", str(ctx.exception))

    def test_mqtt_url(self) -> None:
        self.assertEqual(parse_mqtt_url("mqtt://broker:1884"), ("broker", 1884))
        for bad in ("mqtts://b:8883", "http://b", "mqtt://u:p@b:1883", "broker"):
            with self.assertRaises(ConfigError):
                parse_mqtt_url(bad)

    def test_mqtt_credentials_must_pair(self) -> None:
        with self.assertRaises(ConfigError):
            load_config(self.env(MQTT_USERNAME="fhem"))


class MqttLoginTest(unittest.TestCase):
    BASE = {"WATTPILOT_HOST": "h", "WATTPILOT_PASSWORD": "wp-secret"}

    def test_user_alias_and_password_env(self) -> None:
        cfg = load_config({**self.BASE, "MQTT_USER": "fhem", "MQTT_PASSWORD": "mq-secret"})
        self.assertEqual((cfg.mqtt_username, cfg.mqtt_password), ("fhem", "mq-secret"))

    def test_username_wins_over_user(self) -> None:
        cfg = load_config({**self.BASE, "MQTT_USERNAME": "a", "MQTT_USER": "b", "MQTT_PASSWORD": "x"})
        self.assertEqual(cfg.mqtt_username, "a")

    def test_password_file_wins_over_env(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pw = Path(tmp) / "mq"
            pw.write_text("from-file\n", encoding="utf-8")
            cfg = load_config({**self.BASE, "MQTT_USER": "u", "MQTT_PASSWORD": "from-env", "MQTT_PASSWORD_FILE": str(pw)})
        self.assertEqual(cfg.mqtt_password, "from-file")

    def test_must_be_set_together_without_leaking(self) -> None:
        for env in ({"MQTT_PASSWORD": "mq-secret"}, {"MQTT_USER": "u"}):
            with self.assertRaises(ConfigError) as ctx:
                load_config({**self.BASE, **env})
            self.assertNotIn("mq-secret", str(ctx.exception))

    def test_anonymous_by_default(self) -> None:
        cfg = load_config(self.BASE)
        self.assertEqual((cfg.mqtt_username, cfg.mqtt_password), (None, None))


class LogChangesTest(unittest.TestCase):
    def test_default_off_and_on(self) -> None:
        base = {"WATTPILOT_HOST": "h", "WATTPILOT_PASSWORD": "x"}
        self.assertFalse(load_config(base).log_changes)
        self.assertTrue(load_config({**base, "WATTPILOT_LOG_CHANGES": "true"}).log_changes)


class PropertyOverrideTest(unittest.TestCase):
    def test_override_replaces_default(self) -> None:
        cfg = load_config({"WATTPILOT_HOST": "h", "WATTPILOT_PASSWORD": "x", "MQTT_PROPERTIES": "nrg car"})
        self.assertEqual(cfg.properties, ["nrg", "car"])
