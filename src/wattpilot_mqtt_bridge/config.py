"""Configuration from environment variables. Secrets are only read from files."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

# Properties published by default. "nrg" also yields nrg_ptotal etc. (child properties).
DEFAULT_PROPERTIES = "nrg car wh eto amp alw lmo err frc psm ftt fte esk cco fre fwv rssi"


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Config:
    wattpilot_host: str
    wattpilot_password: str
    mqtt_host: str
    mqtt_port: int
    mqtt_username: str | None
    mqtt_password: str | None
    client_id: str
    base_topic: str
    properties: list[str]
    write_enabled: bool
    connect_timeout: float
    init_timeout: float
    log_level: str
    log_changes: bool


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def read_secret_file(path: str, what: str) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        # Only the path and the OS error class, never file content.
        raise ConfigError(f"cannot read {what} file {path}: {type(exc).__name__}") from exc
    # One trailing newline from `echo` is not part of the secret.
    secret = text.rstrip("\r\n")
    if not secret:
        raise ConfigError(f"{what} file {path} is empty")
    return secret


def parse_mqtt_url(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    if parts.scheme != "mqtt" or not parts.hostname:
        raise ConfigError("MQTT_URL must look like mqtt://host:1883 (TLS is not supported)")
    if parts.username or parts.password:
        raise ConfigError("MQTT_URL must not contain credentials; use MQTT_USERNAME and MQTT_PASSWORD or MQTT_PASSWORD_FILE")
    return parts.hostname, parts.port or 1883


DEFAULT_PASSWORD_FILE = "/run/secrets/wattpilot_password"


def resolve_wattpilot_password(e: Mapping[str, str]) -> str:
    """Precedence: WATTPILOT_PASSWORD_FILE (if set) > WATTPILOT_PASSWORD > default secret file if present."""
    explicit_file = e.get("WATTPILOT_PASSWORD_FILE", "").strip()
    if explicit_file:
        return read_secret_file(explicit_file, "password")
    value = e.get("WATTPILOT_PASSWORD", "")
    if value:
        return value
    if Path(DEFAULT_PASSWORD_FILE).is_file():
        return read_secret_file(DEFAULT_PASSWORD_FILE, "password")
    raise ConfigError("no Wattpilot password: set WATTPILOT_PASSWORD or WATTPILOT_PASSWORD_FILE")


def load_config(env: Mapping[str, str] | None = None) -> Config:
    e = os.environ if env is None else env
    host = e.get("WATTPILOT_HOST", "").strip()
    if not host:
        raise ConfigError("WATTPILOT_HOST is required")
    password = resolve_wattpilot_password(e)

    mqtt_host, mqtt_port = parse_mqtt_url(e.get("MQTT_URL", "mqtt://fhem:1883"))
    username = e.get("MQTT_USERNAME") or e.get("MQTT_USER") or None
    mqtt_password_file = (e.get("MQTT_PASSWORD_FILE") or "").strip()
    if mqtt_password_file:
        mqtt_password: str | None = read_secret_file(mqtt_password_file, "MQTT password")
    else:
        mqtt_password = e.get("MQTT_PASSWORD") or None
    if (username is None) != (mqtt_password is None):
        raise ConfigError("MQTT user and MQTT password (MQTT_PASSWORD or MQTT_PASSWORD_FILE) must be set together")

    return Config(
        wattpilot_host=host,
        wattpilot_password=password,
        mqtt_host=mqtt_host,
        mqtt_port=mqtt_port,
        mqtt_username=username,
        mqtt_password=mqtt_password,
        client_id=e.get("MQTT_CLIENT_ID", "wattpilot2mqtt"),
        base_topic=e.get("MQTT_TOPIC_BASE", "wattpilot").strip("/"),
        properties=e.get("MQTT_PROPERTIES", DEFAULT_PROPERTIES).split(),
        write_enabled=_bool(e.get("WATTPILOT_WRITE_ENABLED")),
        connect_timeout=float(e.get("WATTPILOT_CONNECT_TIMEOUT", "30")),
        init_timeout=float(e.get("WATTPILOT_INIT_TIMEOUT", "30")),
        log_level=e.get("LOG_LEVEL", "info").upper(),
        log_changes=_bool(e.get("WATTPILOT_LOG_CHANGES")),
    )
