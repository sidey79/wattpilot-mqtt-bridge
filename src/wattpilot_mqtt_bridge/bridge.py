"""MqttBridge of wattpilot-api, restricted to read-only unless writes are enabled explicitly."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from typing import Any

import aiomqtt
from wattpilot_api.exceptions import WattpilotError
from wattpilot_api.mqtt import MqttBridge

from .commands import PayloadError, next_trip_seconds, parse_bool, parse_departure, parse_energy_wh

_LOGGER = logging.getLogger(__name__)


def _payload_text(message: Any) -> str:
    raw = message.payload
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)


class GuardedMqttBridge(MqttBridge):
    """Differences to the library bridge:

    * Subscribes to ``<prop>/set`` and executes commands only if ``write_enabled`` (default: off).
    * Optional broker credentials and an MQTT last will (``available`` = ``offline``).
    * A failed publish (broker gone) is reported through ``on_failure`` so the process can restart;
      aiomqtt does not reconnect on its own.
    """

    def __init__(
        self,
        *args: Any,
        write_enabled: bool = False,
        username: str | None = None,
        password: str | None = None,
        on_failure: Callable[[], None] | None = None,
        availability_interval: float = 1.0,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._write_enabled = write_enabled
        self._username = username
        self._password = password
        self._on_failure = on_failure
        self._availability_interval = availability_interval
        self._availability: bool | None = None
        self._availability_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        available_topic = self._subst(self._config.topic_available, {})
        self._client = aiomqtt.Client(
            hostname=self._config.host,
            port=self._config.port,
            identifier=self._config.client_id,
            username=self._username,
            password=self._password,
            will=aiomqtt.Will(topic=available_topic, payload="offline", retain=True),
        )
        await self._client.__aenter__()
        # online only once the wallbox is logged in and its properties are known
        await self._sync_availability()

        topics = [self._topic("refresh/set")]
        if self._write_enabled:
            _LOGGER.warning("Write commands are ENABLED (WATTPILOT_WRITE_ENABLED=true)")
            topics += [
                self._subst(self._config.topic_property_set, {"propName": "+"}),
                self._topic("nexttrip/departure/set"),
                self._topic("nexttrip/energy/set"),
                self._topic("nexttrip/continue/set"),
            ]
        else:
            _LOGGER.info("Read-only mode: only the refresh topic is subscribed")
        for topic in topics:
            await self._client.subscribe(topic)
        self._listen_task = asyncio.create_task(self._listen_loop())

        if not self._properties:
            self._properties = list(self._wp.all_properties.keys())
        self._unsubscribe_props = self._wp.on_property_change(self._on_property_change)
        # Publish the current state once; the library only publishes on later changes.
        for name in self._properties:
            pd = self._api_def.properties.get(name)
            if pd is not None and name in self._wp.all_properties:
                await self.publish_property(pd, self._wp.all_properties[name])
        self._availability_task = asyncio.create_task(self._watch_availability())

    def _topic(self, suffix: str) -> str:
        return f"{self._config.topic_base}/{suffix}"

    async def _on_mqtt_message(self, message: aiomqtt.Message) -> None:
        topic = str(message.topic)
        try:
            if topic == self._topic("refresh/set"):
                await self.refresh()
            elif not self._write_enabled:
                return
            elif topic == self._topic("nexttrip/departure/set"):
                await self._set_departure(_payload_text(message))
            elif topic == self._topic("nexttrip/energy/set"):
                await self._set_energy(_payload_text(message))
            elif topic == self._topic("nexttrip/continue/set"):
                await self._set_continue(_payload_text(message))
            else:
                await super()._on_mqtt_message(message)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad command must not stop the listener
            _LOGGER.error("MQTT command on %s failed: %s", topic, type(exc).__name__)

    async def refresh(self) -> None:
        """Publish the last known state again. No new query to the wallbox."""
        self._availability = None  # also re-publish available
        await self._sync_availability()
        count = 0
        for name in self._properties:
            pd = self._api_def.properties.get(name)
            if pd is not None and name in self._wp.all_properties:
                await self.publish_property(pd, self._wp.all_properties[name])
                count += 1
        _LOGGER.info("Refresh: published %d properties from the last known state", count)

    async def _set_departure(self, payload: str) -> None:
        try:
            departure = parse_departure(payload)
        except PayloadError as exc:
            _LOGGER.warning("Rejected nexttrip/departure: %s", exc)
            return
        _LOGGER.info("MQTT set command: nexttrip departure = %s", departure.strftime("%H:%M"))
        ftt = next_trip_seconds(departure, self._wp.all_properties.get("tds"), self._dst_active())
        try:
            await self._wp.set_property("ftt", ftt)
        except WattpilotError as exc:
            _LOGGER.error("MQTT set command for next trip departure failed: %s", exc)

    @staticmethod
    def _dst_active() -> bool:
        return time.localtime().tm_isdst > 0  # local time zone from TZ

    async def _set_energy(self, payload: str) -> None:
        try:
            wh = parse_energy_wh(payload)
        except PayloadError as exc:
            _LOGGER.warning("Rejected nexttrip/energy: %s", exc)
            return
        _LOGGER.info("MQTT set command: nexttrip energy = %d Wh", wh)
        try:
            # fte is in Wh; wp.set_next_trip_energy would write kWh and is not used. esk stays untouched.
            await self._wp.set_property("fte", wh)
        except WattpilotError as exc:
            _LOGGER.error("MQTT set command for next trip energy failed: %s", exc)

    def _on_publish_done(self, task: asyncio.Task[None]) -> None:
        failed = not task.cancelled() and task.exception() is not None
        super()._on_publish_done(task)
        if failed and self._on_failure is not None:
            self._on_failure()

    # ---- availability follows the wallbox connection ----

    def _wallbox_ready(self) -> bool:
        return bool(self._wp.connected and self._wp.properties_initialized)

    async def _sync_availability(self) -> None:
        """Publish ``available`` (retained) when the wallbox state differs from the last published one."""
        ready = self._wallbox_ready()
        if ready == self._availability or self._client is None:
            return
        topic = self._subst(self._config.topic_available, {})
        await self._client.publish(topic, payload="online" if ready else "offline", qos=0, retain=True)
        self._availability = ready
        _LOGGER.info("Wallbox %s, %s = %s", "connected" if ready else "disconnected", topic,
                     "online" if ready else "offline")

    async def _watch_availability(self) -> None:
        # wattpilot-api offers no connection event; `connected` and `properties_initialized` are public.
        while True:
            await asyncio.sleep(self._availability_interval)
            try:
                await self._sync_availability()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 - broker gone: let the process restart
                _LOGGER.error("MQTT publish failed (%s)", type(exc).__name__)
                if self._on_failure is not None:
                    self._on_failure()
                return

    async def stop(self) -> None:
        if self._availability_task is not None:
            self._availability_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._availability_task
            self._availability_task = None
        await super().stop()

    async def _set_continue(self, payload: str) -> None:
        try:
            value = parse_bool(payload)
        except PayloadError as exc:
            _LOGGER.warning("Rejected nexttrip/continue: %s", exc)
            return
        _LOGGER.info("MQTT set command: nexttrip continue (fre) = %s", str(value).lower())
        try:
            # fre has no rw flag in the library definition, so the generic property topics reject it;
            # only this dedicated topic writes it.
            await self._wp.set_property("fre", value)
        except WattpilotError as exc:
            _LOGGER.error("MQTT set command for next trip continue failed: %s", exc)
