import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from wattpilot_api.client import Wattpilot
from wattpilot_api.definition import load_api_definition
from wattpilot_api.models import MqttConfig

from tests.mock_wattpilot import MockWattpilot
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


def fake_client() -> MagicMock:
    client = MagicMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=None)
    client.publish = AsyncMock()
    client.subscribe = AsyncMock()
    return client


def published(client: MagicMock) -> list[str]:
    return [c.kwargs["payload"] for c in client.publish.await_args_list
            if c.args and c.args[0] == "wattpilot/available"]


class AvailabilityTest(unittest.TestCase):
    def run_scenario(self) -> list[str]:
        wp = MagicMock()
        wp.connected = False
        wp.properties_initialized = False
        wp.all_properties = {}
        callbacks = []
        wp.on_connection_change.side_effect = lambda cb: callbacks.append(cb) or (lambda: callbacks.remove(cb))
        client = fake_client()
        bridge = GuardedMqttBridge(wp, MqttConfig(host="x"), load_api_definition(split_properties=True))

        async def change(connected: bool, initialized: bool) -> None:
            wp.connected, wp.properties_initialized = connected, initialized
            for cb in list(callbacks):
                await cb(connected and initialized)

        async def run() -> list[str]:
            with patch("wattpilot_mqtt_bridge.bridge.aiomqtt.Client", return_value=client):
                await bridge.start()
                self.assertEqual(published(client), ["offline"])  # wallbox not reachable: offline
                await change(True, False)  # logged in, properties not yet known: still offline
                self.assertEqual(published(client), ["offline"])
                await change(True, True)
                await change(True, True)  # repeated edge: nothing new to publish
                await change(False, False)  # link lost
                await change(True, True)  # reconnected
                await bridge.stop()
                self.assertEqual(callbacks, [])  # unsubscribed on stop
            return published(client)

        return asyncio.run(run())

    def test_status_changes(self) -> None:
        self.assertEqual(self.run_scenario(), ["offline", "online", "offline", "online", "offline"])  # last: library publishes offline on stop

    def test_wallbox_already_ready_at_start_is_online(self) -> None:
        wp = MagicMock()
        wp.connected = True
        wp.properties_initialized = True
        wp.all_properties = {}
        client = fake_client()
        bridge = GuardedMqttBridge(wp, MqttConfig(host="x"), load_api_definition(split_properties=True))

        async def run() -> None:
            with patch("wattpilot_mqtt_bridge.bridge.aiomqtt.Client", return_value=client):
                await bridge.start()
                await bridge.stop()

        asyncio.run(run())
        self.assertEqual(published(client), ["online", "offline"])  # offline: library on stop

    def test_publish_failure_in_callback_is_reported(self) -> None:
        called = []
        wp = MagicMock()
        wp.connected = True
        wp.properties_initialized = True
        bridge = GuardedMqttBridge(wp, MqttConfig(host="x"), load_api_definition(split_properties=True),
                                   on_failure=lambda: called.append(1))
        bridge._client = MagicMock()
        bridge._client.publish = AsyncMock(side_effect=RuntimeError("broker gone"))

        asyncio.run(bridge._on_connection_change(True))
        self.assertEqual(called, [1])


class RealLibraryTest(unittest.TestCase):
    """Real wattpilot-api client against the mock wallbox: a dropped link must turn `available` offline."""

    def test_connection_loss_and_reconnect(self) -> None:
        async def until(client: MagicMock, expected: list[str]) -> None:
            async with asyncio.timeout(10):
                while published(client) != expected:
                    await asyncio.sleep(0.02)

        async def run() -> list[str]:
            mock = MockWattpilot("secret")
            server = await mock.serve(0, "127.0.0.1")
            port = server.sockets[0].getsockname()[1]
            wp = Wattpilot(f"127.0.0.1:{port}", "secret", connect_timeout=5, init_timeout=5, reconnect_delay_min=0.1,
                           reconnect_delay_max=0.2)
            client = fake_client()
            bridge = GuardedMqttBridge(wp, MqttConfig(host="x"), load_api_definition(split_properties=True))
            try:
                with patch("wattpilot_mqtt_bridge.bridge.aiomqtt.Client", return_value=client):
                    await bridge.start()
                    await until(client, ["offline"])
                    await wp.connect()
                    await until(client, ["offline", "online"])
                    server.close()  # link drops
                    await server.wait_closed()
                    await until(client, ["offline", "online", "offline"])
                    server = await mock.serve(port, "127.0.0.1")  # wallbox is back, library reconnects
                    await until(client, ["offline", "online", "offline", "online"])
                    await bridge.stop()
            finally:
                await wp.disconnect()
                server.close()
            return published(client)

        asyncio.run(run())
