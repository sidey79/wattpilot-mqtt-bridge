from __future__ import annotations

import asyncio
import logging
import signal
import sys

from wattpilot_api.client import Wattpilot
from wattpilot_api.definition import load_api_definition
from wattpilot_api.exceptions import AuthenticationError
from wattpilot_api.models import MqttConfig

from . import __version__
from .bridge import GuardedMqttBridge
from .changelog import ChangeLogger
from .config import Config, ConfigError, load_config

_LOGGER = logging.getLogger("wattpilot_mqtt_bridge")
EXIT_CONFIG = 78
EXIT_BROKER = 1


async def run(cfg: Config) -> int:
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    failed = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    wp = Wattpilot(
        cfg.wattpilot_host,
        cfg.wattpilot_password,
        connect_timeout=cfg.connect_timeout,
        init_timeout=cfg.init_timeout,
        auto_reconnect=True,
    )
    # MQTT first: `available` is offline from the start and turns online after the wallbox login.
    bridge = GuardedMqttBridge(
        wp,
        MqttConfig(
            host=cfg.mqtt_host,
            port=cfg.mqtt_port,
            client_id=cfg.client_id,
            topic_base=cfg.base_topic,
            username=cfg.mqtt_username,
            password=cfg.mqtt_password,
            properties=cfg.properties,
        ),
        load_api_definition(split_properties=True),
        write_enabled=cfg.write_enabled,
        on_failure=failed.set,
    )
    try:
        await bridge.start()
    except Exception as exc:  # noqa: BLE001
        _LOGGER.error("MQTT broker unreachable (%s)", type(exc).__name__)
        return EXIT_BROKER
    _LOGGER.info("Bridge running: %s -> mqtt://%s:%d/%s", cfg.wattpilot_host, cfg.mqtt_host, cfg.mqtt_port, cfg.base_topic)

    if cfg.log_changes:
        wp.on_property_change(ChangeLogger())
        _LOGGER.info("WATTPILOT_LOG_CHANGES is on: logging property changes (sensitive values hidden)")

    connector = asyncio.create_task(_connect_wallbox(wp, stop))
    waiters = [asyncio.create_task(stop.wait()), asyncio.create_task(failed.wait())]
    await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
    code = EXIT_BROKER if failed.is_set() and not stop.is_set() else 0
    if code:
        _LOGGER.error("MQTT publish failed; exiting so the container restarts")
    connector.cancel()
    try:
        await bridge.stop()
    except Exception:  # noqa: BLE001 - broker may already be gone
        pass
    await wp.disconnect()
    return code


async def _connect_wallbox(wp: Wattpilot, stop: asyncio.Event) -> None:
    """Initial login with backoff (5s to 300s). Later connection losses are handled by wattpilot-api."""
    delay = 5.0
    while not stop.is_set():
        try:
            await wp.connect()
            return
        except AuthenticationError:
            # Never retry: repeated wrong logins could lock the wallbox out. Fix the secret and restart.
            _LOGGER.error("Wattpilot login rejected. Not retrying; check the password and restart.")
            return
        except Exception as exc:  # noqa: BLE001 - network errors of any kind
            _LOGGER.warning("Wattpilot connect failed (%s), retrying in %.0fs", type(exc).__name__, delay)
            try:
                await asyncio.wait_for(stop.wait(), delay)
            except TimeoutError:
                pass
            delay = min(delay * 2, 300.0)


def main() -> None:
    if "--version" in sys.argv[1:]:
        print(f"wattpilot-mqtt-bridge {__version__}")
        return
    logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
    try:
        cfg = load_config()
    except ConfigError as exc:
        _LOGGER.error("Configuration error: %s", exc)
        sys.exit(EXIT_CONFIG)
    logging.getLogger().setLevel(getattr(logging, cfg.log_level, logging.INFO))
    sys.exit(asyncio.run(run(cfg)))


if __name__ == "__main__":
    main()
