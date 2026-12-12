"""MqttBridge of wattpilot-api, restricted to read-only unless writes are enabled explicitly."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any

import aiomqtt
from wattpilot_api.mqtt import MqttBridge

_LOGGER = logging.getLogger(__name__)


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

        if self._write_enabled:
            _LOGGER.warning("Write commands are ENABLED (WATTPILOT_WRITE_ENABLED=true)")
            await self._client.subscribe(self._subst(self._config.topic_property_set, {"propName": "+"}))
            self._listen_task = asyncio.create_task(self._listen_loop())
        else:
            _LOGGER.info("Read-only mode: not subscribing to set topics")

        if not self._properties:
            self._properties = list(self._wp.all_properties.keys())
        self._unsubscribe_props = self._wp.on_property_change(self._on_property_change)
        # Publish the current state once; the library only publishes on later changes.
        for name in self._properties:
            pd = self._api_def.properties.get(name)
            if pd is not None and name in self._wp.all_properties:
                await self.publish_property(pd, self._wp.all_properties[name])
        self._availability_task = asyncio.create_task(self._watch_availability())

    async def _on_mqtt_message(self, message: aiomqtt.Message) -> None:
        if not self._write_enabled:
            return
        await super()._on_mqtt_message(message)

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
