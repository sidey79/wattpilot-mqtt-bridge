import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from wattpilot_api.definition import load_api_definition
from wattpilot_api.models import MqttConfig

from wattpilot_mqtt_bridge.bridge import GuardedMqttBridge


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
