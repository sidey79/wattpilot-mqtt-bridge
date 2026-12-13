"""Diagnostic log of wallbox property changes (WATTPILOT_LOG_CHANGES). Never logs sensitive values."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

_LOGGER = logging.getLogger("wattpilot_mqtt_bridge.changes")

# Names whose values are never logged (only the name). Known credential/network properties of the
# wallbox plus generic patterns; when in doubt a property is hidden.
_SENSITIVE = re.compile(
    r"^(cak|ccw|cca|cards|facwak|fwan|wak|wan|wcb|wfb|wpb|wifis|wss|wsm|scan|eci|oca|ocu|ocm|hsa"
    r"|wifi.*|ssid.*|pass.*|pwd.*|key.*|token.*|auth.*|hash.*|rfid.*|mac.*|cloud.*|secret.*)$",
    re.IGNORECASE,
)
MAX_VALUE_LEN = 60


def is_sensitive(name: str) -> bool:
    return bool(_SENSITIVE.match(name))


def format_value(name: str, value: Any) -> str:
    if is_sensitive(name):
        return "<hidden>"
    text = json.dumps(value, default=str) if isinstance(value, (dict, list)) else str(value)
    return text if len(text) <= MAX_VALUE_LEN else text[: MAX_VALUE_LEN - 3] + "..."


class ChangeLogger:
    """Property callback: logs a changed value on INFO. Initial values (first sight) are not logged."""

    def __init__(self) -> None:
        self._last: dict[str, Any] = {}

    def __call__(self, name: str, value: Any) -> None:
        try:
            known = name in self._last
            changed = known and self._last[name] != value
            self._last[name] = value
            if changed:
                _LOGGER.info("Property %s changed: %s", name, format_value(name, value))
        except Exception:  # noqa: BLE001 - diagnostics must never disturb the bridge
            pass
