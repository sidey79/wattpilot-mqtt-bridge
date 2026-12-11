"""MqttBridge of wattpilot-api, restricted to read-only unless writes are enabled explicitly."""

from __future__ import annotations

import asyncio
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
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._write_enabled = write_enabled
        self._username = username
        self._password = password
        self._on_failure = on_failure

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
        await self._client.publish(available_topic, payload="online", qos=0, retain=True)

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

    async def _on_mqtt_message(self, message: aiomqtt.Message) -> None:
        if not self._write_enabled:
            return
        await super()._on_mqtt_message(message)

    def _on_publish_done(self, task: asyncio.Task[None]) -> None:
        failed = not task.cancelled() and task.exception() is not None
        super()._on_publish_done(task)
        if failed and self._on_failure is not None:
            self._on_failure()
