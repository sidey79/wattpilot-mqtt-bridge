"""MqttBridge of wattpilot-api, restricted to read-only unless writes are enabled explicitly."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from dataclasses import replace
from typing import Any

import aiomqtt
from wattpilot_api.exceptions import WattpilotError
from wattpilot_api.models import MqttConfig
from wattpilot_api.mqtt import MqttBridge

from .commands import PayloadError, parse_bool, parse_departure, parse_energy_wh

_LOGGER = logging.getLogger(__name__)

# Written only through nexttrip/*: ftt needs the DST correction and fte is in Wh (the topic takes kWh).
# wattpilot-api marks them read/write, so the generic property topic must not reach them.
_NEXT_TRIP_PROPERTIES = ("ftt", "fte", "fre")


def _payload_text(message: Any) -> str:
    raw = message.payload
    return raw.decode("utf-8", errors="replace") if isinstance(raw, bytes) else str(raw)


class GuardedMqttBridge(MqttBridge):
    """Differences to the library bridge:

    * Executes commands only if ``write_enabled`` (default: off). Without it the library bridge runs
      read-only (no ``<prop>/set`` subscription); only ``refresh/set`` is handled.
    * Own command topics (``refresh``, ``nexttrip/*``) through ``add_command``; the generic topics of
      ``ftt``, ``fte`` and ``fre`` are rejected.
    * ``available`` follows the wallbox connection instead of the broker connection.
    * A failed publish (broker gone) is reported through ``on_failure`` so the process can restart.
    """

    def __init__(
        self,
        wattpilot: Any,
        config: MqttConfig,
        api_def: Any,
        *,
        write_enabled: bool = False,
        on_failure: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(wattpilot, replace(config, read_only=not write_enabled), api_def)
        self._write_enabled = write_enabled
        self._on_failure = on_failure
        self._availability: bool | None = None
        self._availability_lock = asyncio.Lock()
        self._unsubscribe_connection: Callable[[], None] | None = None
        # Topics this bridge subscribes to itself (the generic ``+`` filter already covers the guards).
        self._command_topics: list[str] = []
        self._command(self._topic("refresh/set"), self._on_refresh)
        if write_enabled:
            self._command(self._topic("nexttrip/departure/set"), self._on_departure)
            self._command(self._topic("nexttrip/energy/set"), self._on_energy)
            self._command(self._topic("nexttrip/continue/set"), self._on_continue)
            for name in _NEXT_TRIP_PROPERTIES:
                guard = self._subst(self._config.topic_property_set, {"propName": name})
                self.add_command(guard, self._reject_generic)

    def _command(self, topic: str, handler: Callable[[Any], Any]) -> None:
        self._command_topics.append(topic)
        self.add_command(topic, handler)

    async def start(self) -> None:
        if self._write_enabled:
            _LOGGER.warning("Write commands are ENABLED (WATTPILOT_WRITE_ENABLED=true)")
        else:
            _LOGGER.info("Read-only mode: only the refresh topic is subscribed")
        # Register before the first sync so no connection change slips through in between.
        self._unsubscribe_connection = self._wp.on_connection_change(self._on_connection_change)
        # The library connects (through our _connect), reconnects with backoff, republishes after a
        # reconnect and runs the listener.
        await super().start()
        # Publish the current state once; the library only publishes on later changes.
        for name in self._properties:
            pd = self._api_def.properties.get(name)
            if pd is not None and name in self._wp.all_properties:
                await self.publish_property(pd, self._wp.all_properties[name])

    async def _connect(self) -> None:
        """Open a broker connection with last will, then subscribe.

        Replaces the library's version (used by start() and by every reconnect): ``available`` follows the
        wallbox instead of being ``online`` as soon as the broker is reachable.
        """
        available_topic = self._subst(self._config.topic_available, {})
        client = aiomqtt.Client(
            hostname=self._config.host,
            port=self._config.port,
            identifier=self._config.client_id,
            username=self._config.username,
            password=self._config.password,
            will=aiomqtt.Will(topic=available_topic, payload="offline", qos=0, retain=True),
        )
        await client.__aenter__()
        try:
            for topic in self._subscriptions():
                await client.subscribe(topic)
            self._client = client
            # A new connection (also after a broker restart without persistence): publish the state again.
            self._availability = None
            await self._sync_availability()
        except BaseException:
            self._client = None
            with contextlib.suppress(Exception):
                await client.__aexit__(None, None, None)
            raise

    def _subscriptions(self) -> list[str]:
        topics: list[str] = []
        if not self._config.read_only:
            topics.append(self._subst(self._config.topic_property_set, {"propName": "+"}))
        topics += self._config.extra_subscriptions
        topics += self._command_topics
        return list(dict.fromkeys(topics))

    def _topic(self, suffix: str) -> str:
        return f"{self._config.topic_base}/{suffix}"

    async def _on_refresh(self, _message: aiomqtt.Message) -> None:
        await self.refresh()

    async def _on_departure(self, message: aiomqtt.Message) -> None:
        await self._set_departure(_payload_text(message))

    async def _on_energy(self, message: aiomqtt.Message) -> None:
        await self._set_energy(_payload_text(message))

    async def _on_continue(self, message: aiomqtt.Message) -> None:
        await self._set_continue(_payload_text(message))

    async def _reject_generic(self, message: aiomqtt.Message) -> None:
        _LOGGER.warning("Set topic %s is not writable here; use the nexttrip/* topics", message.topic)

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
        try:
            # wattpilot-api converts to seconds, adds the DST hour (tds 1/2, local time from TZ) and wraps at 24 h.
            await self._wp.set_next_trip(departure)
        except WattpilotError as exc:
            _LOGGER.error("MQTT set command for next trip departure failed: %s", exc)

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
        async with self._availability_lock:
            ready = self._wallbox_ready()
            if ready == self._availability or self._client is None:
                return
            topic = self._subst(self._config.topic_available, {})
            await self._client.publish(topic, payload="online" if ready else "offline", qos=0, retain=True)
            self._availability = ready
            _LOGGER.info("Wallbox %s, %s = %s", "connected" if ready else "disconnected", topic,
                         "online" if ready else "offline")

    async def _on_connection_change(self, _connected: bool) -> None:
        # wattpilot-api calls this on every session ready/lost edge. Publish the current wallbox state
        # instead of the edge value, so a quick flap cannot leave a stale retained message.
        try:
            await self._sync_availability()
        except Exception as exc:  # noqa: BLE001 - broker gone: let the process restart
            _LOGGER.error("MQTT publish failed (%s)", type(exc).__name__)
            if self._on_failure is not None:
                self._on_failure()

    async def stop(self) -> None:
        if self._unsubscribe_connection is not None:
            self._unsubscribe_connection()
            self._unsubscribe_connection = None
        await super().stop()

    async def _set_continue(self, payload: str) -> None:
        try:
            value = parse_bool(payload)
        except PayloadError as exc:
            _LOGGER.warning("Rejected nexttrip/continue: %s", exc)
            return
        _LOGGER.info("MQTT set command: nexttrip continue (fre) = %s", str(value).lower())
        try:
            # The generic set topic rejects fre (see __init__); only this topic writes it.
            await self._wp.set_property("fre", value)
        except WattpilotError as exc:
            _LOGGER.error("MQTT set command for next trip continue failed: %s", exc)
