"""Parsing and validation of the bridge's own command payloads (pure functions)."""

from __future__ import annotations

import datetime
import re
from decimal import ROUND_HALF_UP, Decimal

_TIME = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_NUMBER = re.compile(r"^\d{1,4}([.,]\d{1,6})?$")
MAX_KWH = Decimal(100)


class PayloadError(ValueError):
    pass


def parse_departure(payload: str) -> datetime.time:
    """``HH:MM`` (00:00-23:59), nothing else."""
    m = _TIME.match(payload.strip())
    if not m:
        raise PayloadError("departure must be HH:MM (00:00-23:59)")
    return datetime.time(int(m.group(1)), int(m.group(2)))


def parse_energy_wh(payload: str) -> int:
    """kWh (decimal point or comma, 0-100) -> whole Wh for the property ``fte``."""
    text = payload.strip()
    if not _NUMBER.match(text):
        raise PayloadError("energy must be a number in kWh, e.g. 21.6")
    kwh = Decimal(text.replace(",", "."))
    if kwh > MAX_KWH:
        raise PayloadError("energy must be between 0 and 100 kWh")
    return int((kwh * 1000).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def next_trip_seconds(departure: datetime.time, tds: object, dst_active: bool) -> int:
    """Seconds since midnight for ``ftt``. Same rule as wattpilot-api intends: +3600 s while local
    daylight saving time is active and the wallbox uses a DST scheme (``tds`` 1 or 2).

    wattpilot-api 1.6.1 never applies it itself (``astimezone().dst()`` is ``None`` there)."""
    seconds = departure.hour * 3600 + departure.minute * 60
    try:
        scheme = int(tds)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        scheme = 0
    return seconds + 3600 if scheme in (1, 2) and dst_active else seconds


_TRUE = {"true", "1", "on"}
_FALSE = {"false", "0", "off"}


def parse_bool(payload: str) -> bool:
    """``true``/``false``, ``1``/``0``, ``on``/``off`` (case-insensitive); anything else is rejected."""
    text = payload.strip().lower()
    if text in _TRUE:
        return True
    if text in _FALSE:
        return False
    raise PayloadError("payload must be true/false, 1/0 or on/off")
