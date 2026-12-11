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
