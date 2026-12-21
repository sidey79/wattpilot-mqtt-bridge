import asyncio
import datetime
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from wattpilot_api.client import Wattpilot
from wattpilot_api.definition import load_api_definition
from wattpilot_api.models import MqttConfig

from tests.mock_wattpilot import MockWattpilot
from wattpilot_mqtt_bridge.bridge import GuardedMqttBridge


class _Silent:
    def __aiter__(self):
        return self

    async def __anext__(self):
        await asyncio.Event().wait()


def make(write_enabled: bool) -> tuple[GuardedMqttBridge, MagicMock]:
    wp = MagicMock()
    wp.set_property = AsyncMock()
    wp.set_next_trip = AsyncMock()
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
    client.messages = _Silent()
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


class NextTripTest(unittest.TestCase):
    def run_cmd(self, write_enabled: bool, topic: str, payload: bytes) -> MagicMock:
        bridge, wp = make(write_enabled)
        asyncio.run(bridge._on_mqtt_message(message(topic, payload)))
        return wp

    def test_departure_delegates_to_library(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/departure/set", b"06:00")
        wp.set_next_trip.assert_awaited_once_with(datetime.time(6, 0))
        wp.set_property.assert_not_called()

    def test_departure_invalid_is_rejected(self) -> None:
        wp = self.run_cmd(True, "wattpilot/nexttrip/departure/set", b"25:00")
        wp.set_next_trip.assert_not_called()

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


class LibraryDstTest(unittest.TestCase):
    """The DST rule lives in wattpilot-api; pin the behaviour the bridge relies on."""

    def departure_ftt(self, hh_mm: datetime.time, tds: int, dst: bool) -> int:
        wp = Wattpilot("127.0.0.1", "x")
        wp._all_props = {"tds": tds}
        wp.set_property = AsyncMock()  # type: ignore[method-assign]
        with patch("wattpilot_api.client._is_local_dst_active", return_value=dst):
            asyncio.run(wp.set_next_trip(hh_mm))
        return wp.set_property.await_args.args[1]

    def test_rule(self) -> None:
        six = datetime.time(6, 0)
        self.assertEqual(self.departure_ftt(six, 1, False), 21600)
        self.assertEqual(self.departure_ftt(six, 1, True), 25200)
        self.assertEqual(self.departure_ftt(six, 0, True), 21600)

    def test_wraps_after_23h_in_summer_time(self) -> None:
        self.assertEqual(self.departure_ftt(datetime.time(23, 30), 1, True), 1800)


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


class NextTripGenericPathTest(unittest.TestCase):
    """wattpilot-api >= 1.9 marks ftt/fte/fre as writable; the generic topic must still not reach them."""

    def test_generic_topic_rejects_all_next_trip_properties(self) -> None:
        for name in ("ftt", "fte", "fre"):
            bridge, wp = make(True)
            asyncio.run(bridge._on_mqtt_message(message(f"wattpilot/properties/{name}/set", b"1")))
            wp.set_property.assert_not_called()

    def test_generic_topic_still_writes_other_properties(self) -> None:
        bridge, wp = make(True)
        asyncio.run(bridge._on_mqtt_message(message("wattpilot/properties/esk/set", b"true")))
        wp.set_property.assert_awaited_once()

    def test_next_trip_topics_are_not_caught_by_the_guards(self) -> None:
        bridge, wp = make(True)
        wp.all_properties = {"tds": 0}
        for topic, payload in (("wattpilot/nexttrip/departure/set", b"06:00"),
                               ("wattpilot/nexttrip/energy/set", b"21.6"),
                               ("wattpilot/nexttrip/continue/set", b"true")):
            asyncio.run(bridge._on_mqtt_message(message(topic, payload)))
        wp.set_next_trip.assert_awaited_once()
        self.assertEqual([c.args[0] for c in wp.set_property.await_args_list], ["fte", "fre"])


class ReconnectTest(unittest.TestCase):
    def test_new_connection_subscribes_and_publishes_state_again(self) -> None:
        wp = MagicMock()
        wp.connected = True
        wp.properties_initialized = True
        wp.all_properties = {}
        first, second = fake_client(), fake_client()
        bridge = GuardedMqttBridge(wp, MqttConfig(host="x", username="u", password="p"),
                                   load_api_definition(split_properties=True), write_enabled=True)

        async def run() -> None:
            with patch("wattpilot_mqtt_bridge.bridge.aiomqtt.Client", side_effect=[first, second]) as ctor:
                await bridge._connect()
                await bridge._connect()  # what the library does after a lost broker connection
                self.assertEqual(ctor.call_args.kwargs["username"], "u")
                self.assertEqual(ctor.call_args.kwargs["will"].payload, "offline")

        asyncio.run(run())
        for client in (first, second):
            topics = [c.args[0] for c in client.subscribe.await_args_list]
            self.assertIn("wattpilot/nexttrip/energy/set", topics)
            self.assertEqual(published(client), ["online"])  # retained state may be gone after a broker restart


class SubscriptionTest(unittest.TestCase):
    def test_guards_are_not_subscribed_twice_and_read_only_has_only_refresh(self) -> None:
        for enabled, expected in (
            (True, ["wattpilot/properties/+/set", "wattpilot/refresh/set", "wattpilot/nexttrip/departure/set",
                    "wattpilot/nexttrip/energy/set", "wattpilot/nexttrip/continue/set"]),
            (False, ["wattpilot/refresh/set"]),
        ):
            bridge, _ = make(enabled)
            self.assertEqual(bridge._subscriptions(), expected)
