"""Timezone-aware digest schedule (pure functions). Local wall-clock time is authoritative, so a 9 AM delivery stays
9 AM across DST changes; instants are stored in UTC."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones


def validate_timezone(name: str) -> str:
    """IANA names only (e.g. Asia/Kolkata). Raises ValueError otherwise."""
    if not name or len(name) > 64 or name not in available_timezones():
        raise ValueError("unknown timezone; use an IANA name such as Asia/Kolkata")
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValueError("unknown timezone; use an IANA name such as Asia/Kolkata") from None
    return name


def next_occurrence(frequency: str, tz_name: str, hour: int, weekday: int, after: datetime) -> datetime | None:
    """First scheduled instant strictly after `after` (UTC). None when the digest is disabled."""
    if frequency not in ("daily", "weekly"):
        return None
    tz = ZoneInfo(tz_name)
    start = after.astimezone(tz).date()
    for offset in range(0, 9):
        day = start + timedelta(days=offset)
        if frequency == "weekly" and day.weekday() != weekday:
            continue
        candidate = datetime.combine(day, time(hour), tzinfo=tz).astimezone(UTC)
        if candidate > after:
            return candidate
    raise AssertionError("unreachable: a weekly slot exists within 8 days")
