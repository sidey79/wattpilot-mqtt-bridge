import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from wattpilot_api.definition import load_api_definition
from wattpilot_api.models import MqttConfig

from wattpilot_mqtt_bridge.bridge import GuardedMqttBridge


class _Silent:
    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.Event().wait()


def make(write_enabled: bool) -> tuple[GuardedMqttBridge, MagicMock]:
    wp = MagicMock()
    wp.set_property = AsyncMock()
    bridge = GuardedMqttBridge(wp, MqttConfig(host="x"), load_api_definition(split_properties=True),
                               write_enabled=write_enabled)
    return bridge, wp


def message(topic: str, payload: bytes) -> SimpleNamespace:
    return SimpleNamespace(topic=topic, payload=payload)


class GuardTest(unittest.TestCase):
    def test_set_ignored_when_read_only(self) -> None:
        bridge, wp = make(False)
        asyncio.run(bridge._on_mqtt_message(message("wattpilot/properties/amp/set", b"16")))
        wp.set_property.assert_not_called()

    def test_set_executed_when_enabled(self) -> None:
        bridge, wp = make(True)
        asyncio.run(bridge._on_mqtt_message(message("wattpilot/properties/amp/set", b"16")))
        wp.set_property.assert_awaited_once_with("amp", 16)

    def test_publish_failure_is_reported(self) -> None:
        called = []
        bridge, _ = make(False)
        bridge._on_failure = lambda: called.append(1)

        async def boom() -> None:
            raise RuntimeError("broker gone")

        async def run() -> None:
            task = asyncio.create_task(boom())
            await asyncio.wait([task])
            bridge._on_publish_done(task)

        asyncio.run(run())
        self.assertEqual(called, [1])


class AvailabilityTest(unittest.TestCase):
    def run_scenario(self) -> list[str]:
        from unittest.mock import patch

        wp = MagicMock()
        wp.connected = False
        wp.properties_initialized = False
        wp.all_properties = {}
        client = MagicMock()
        client.__aenter__ = AsyncMock(return_value=client)
        client.__aexit__ = AsyncMock(return_value=None)
        client.publish = AsyncMock()
        client.subscribe = AsyncMock()
        client.messages = _Silent()
        bridge = GuardedMqttBridge(wp, MqttConfig(host="x"), load_api_definition(split_properties=True),
                                   availability_interval=0.01)

        def published() -> list[str]:
            return [c.kwargs["payload"] for c in client.publish.await_args_list
                    if c.args and c.args[0] == "wattpilot/available"]

        async def run() -> list[str]:
            async def settle() -> None:
                await asyncio.sleep(0.05)

            with patch("wattpilot_mqtt_bridge.bridge.aiomqtt.Client", return_value=client):
                await bridge.start()
                await settle()  # wallbox not reachable: offline, never online
                self.assertEqual(published(), ["offline"])
                wp.connected = True  # logged in, properties not yet known: still offline
                await settle()
                self.assertEqual(published(), ["offline"])
                wp.properties_initialized = True
                await settle()
                wp.connected = False  # link lost
                await settle()
                wp.connected = True  # reconnected
                await settle()
                await bridge.stop()
            return published()

        return asyncio.run(run())

    def test_status_changes(self) -> None:
        self.assertEqual(self.run_scenario(), ["offline", "online", "offline", "online", "offline"])

    def test_publish_failure_in_watcher_is_reported(self) -> None:
        called = []
        wp = MagicMock()
        wp.connected = False
        bridge = GuardedMqttBridge(wp, MqttConfig(host="x"), load_api_definition(split_properties=True),
                                   on_failure=lambda: called.append(1), availability_interval=0.01)
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock(side_effect=RuntimeError("broker gone"))

        async def run() -> None:
            task = asyncio.create_task(bridge._watch_availability())
            await asyncio.wait([task], timeout=1)

        asyncio.run(run())
        self.assertEqual(called, [1])


class NextTripTest(unittest.TestCase):
    def run_cmd(self, write_enabled: bool, topic: str, payload: bytes, dst: bool = False, tds: int = 1) -> MagicMock:
        bridge, wp = make(write_enabled)
        wp.all_properties = {"tds": tds}
        bridge._dst_active = lambda: dst  # type: ignore[method-assign]
        asyncio.run(bridge._on_mqtt_message(message(topic, payload)))
        return wp

    def test_departure_writes_ftt_winter(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/departure/set", b"06:00", dst=False)
        wp.set_property.assert_awaited_once_with("ftt", 21600)

    def test_departure_adds_hour_in_summer_time(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/departure/set", b"06:00", dst=True)
        wp.set_property.assert_awaited_once_with("ftt", 25200)

    def test_departure_no_correction_without_dst_scheme(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/departure/set", b"06:00", dst=True, tds=0)
        wp.set_property.assert_awaited_once_with("ftt", 21600)

    def test_departure_invalid_is_rejected(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/departure/set", b"25:00")
        wp.set_property.assert_not_called()

    def test_energy_writes_wh_to_fte(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/energy/set", b"21,6")
        wp.set_property.assert_awaited_once_with("fte", 21600)
        self.assertIsInstance(wp.set_property.await_args.args[1], int)

    def test_energy_out_of_range_is_rejected(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/energy/set", b"150")
        wp.set_property.assert_not_called()

    def test_blocked_without_write_enabled(self) -> None:
        for topic, payload in (("wattpilot/nexttrip/departure/set", b"06:00"), ("wattpilot/nexttrip/energy/set", b"21.6")):
            wp = self.run_cmd(False, topic, payload)
            wp.set_property.assert_not_called()

    def test_rejected_command_does_not_raise(self) -> None:
        from wattpilot_api.exceptions import CommandError

        bridge, wp = make(True)
        wp.set_property = AsyncMock(side_effect=CommandError("no"))
        asyncio.run(bridge._on_mqtt_message(message("wattpilot/nexttrip/energy/set", b"20")))


class RefreshTest(unittest.TestCase):
    def test_refresh_republishes_known_properties_even_read_only(self) -> None:
        bridge, wp = make(False)
        bridge._properties = ["amp", "car", "frc"]
        wp.all_properties = {"amp": 10, "car": 2}  # frc not known yet
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock()
        wp.connected = True
        wp.properties_initialized = True
        asyncio.run(bridge._on_mqtt_message(message("wattpilot/refresh/set", b"")))
        topics = [c.args[0] for c in bridge._client.publish.await_args_list]
        self.assertIn("wattpilot/properties/amp/state", topics)
        self.assertIn("wattpilot/properties/car/state", topics)
        self.assertNotIn("wattpilot/properties/frc/state", topics)
        self.assertIn("wattpilot/available", topics)


class RealDstCheckTest(unittest.TestCase):
    def test_default_dst_check_is_callable_and_uses_real_clock(self) -> None:
        bridge, wp = make(True)
        wp.all_properties = {"tds": 1}
        asyncio.run(bridge._on_mqtt_message(message("wattpilot/nexttrip/departure/set", b"06:00")))
        value = wp.set_property.await_args.args[1]
        self.assertIn(value, (21600, 25200))  # without TypeError, winter or summer


class ContinueTest(unittest.TestCase):
    def run_cmd(self, write_enabled: bool, topic: str, payload: bytes) -> MagicMock:
        bridge, wp = make(write_enabled)
        asyncio.run(bridge._on_mqtt_message(message(topic, payload)))
        return wp

    def test_writes_fre_as_bool(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/continue/set", b"OFF")
        wp.set_property.assert_awaited_once_with("fre", False)
        wp = self.run_cmd(True, "wattpilot/nexttrip/continue/set", b"1")
        wp.set_property.assert_awaited_once_with("fre", True)
        self.assertIs(wp.set_property.await_args.args[1], True)

    def test_invalid_payload_rejected(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/continue/set", b"maybe")
        wp.set_property.assert_not_called()

    def test_blocked_without_write_enabled(self) -> None:
        wp = self.run_cmd(False, "wattpilot/nexttrip/continue/set", b"true")
        wp.set_property.assert_not_called()

    def test_generic_property_topic_still_rejects_fre(self) -> None:
        wp = self.run_cmd(True, "wattpilot/properties/fre/set", b"false")
        wp.set_property.assert_not_called()

    def test_subscribed_only_with_write_enabled(self) -> None:
        for enabled, expected in ((True, True), (False, False)):
            bridge, wp = make(enabled)
            wp.connected = False
            client = MagicMock()
            client.__aenter__ = AsyncMock(return_value=client)
            client.__aexit__ = AsyncMock(return_value=None)
            client.publish = AsyncMock()
            client.subscribe = AsyncMock()
            client.messages = _Silent()
            wp.all_properties = {}

            async def go() -> None:
                from unittest.mock import patch

                with patch("wattpilot_mqtt_bridge.bridge.aiomqtt.Client", return_value=client):
                    await bridge.start()
                    await bridge.stop()

            asyncio.run(go())
            topics = [c.args[0] for c in client.subscribe.await_args_list]
            self.assertEqual("wattpilot/nexttrip/continue/set" in topics, expected)
            self.assertIn("wattpilot/refresh/set", topics)


class DefaultPropertiesTest(unittest.TestCase):
    def test_default_properties_are_known_and_special_topics_still_work(self) -> None:
        from wattpilot_mqtt_bridge.config import DEFAULT_PROPERTIES

        api = load_api_definition(split_properties=True)
        for name in DEFAULT_PROPERTIES.split():
            self.assertIn(name, api.properties, name)
        for name in ("fre", "ftt", "fte", "esk", "cco"):
            self.assertIn(name, DEFAULT_PROPERTIES.split())
