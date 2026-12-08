"""Reading times and date ranges from text. Every function takes ``now`` and ``tz``.

Relative times are subtracted in UTC so a daylight-saving change in between cannot shift
them by an hour. Clock times are read as wall-clock times on today's date in ``tz``.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, time, timedelta, tzinfo

from .units import DURATION_PATTERN, normalize_numbers, parse_duration

FUTURE_TOLERANCE = timedelta(minutes=2)
MAX_AGE = timedelta(days=7)

_EXAMPLES = "'10 minutes ago' or '4:52 pm'"
_AGO_RE = re.compile(rf"({DURATION_PATTERN})\s+ago")
_DAYS_AGO_RE = re.compile(r"(\d+(?:\.\d+)?|\.\d+)\s*(?:d|days?)\s+ago")
_DAYWORD_RE = re.compile(r"\b(yesterday|last night)\b")
_CLOCK_RE = re.compile(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?")
_ISO_RE = re.compile(r"\d{4}-\d{2}-\d{2}[t ]\d")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_SINCE_DAYS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(d|days?|w|wks?|weeks?)")


def _clean(text: str) -> str:
    t = text.strip().lower()
    t = re.sub(r"\b([ap])\.\s*m\b\.?", r"\1m", t)
    t = t.rstrip(".,!? ")
    t = re.sub(r"^at\s+", "", t)
    return re.sub(r"\s+", " ", t)


def _clock(dt: datetime) -> str:
    return f"{dt.hour % 12 or 12}:{dt.minute:02d} {'AM' if dt.hour < 12 else 'PM'}"


def _check_range(dt: datetime, now: datetime, tz: tzinfo, bare_clock: bool = False) -> datetime:
    dt_utc, now_utc = dt.astimezone(UTC), now.astimezone(UTC)  # compare real instants
    if dt_utc - now_utc > FUTURE_TOLERANCE:
        shown = _clock(dt.astimezone(tz))
        if bare_clock:
            raise ValueError(
                f"That time ({shown}) is in the future. "
                f"If you meant yesterday, say yesterday at {shown.lower()}."
            )
        raise ValueError(
            f"That time ({shown}) is in the future. Try: '10 minutes ago' or an earlier time."
        )
    if now_utc - dt_utc > MAX_AGE:
        raise ValueError("That is more than 7 days ago, which is probably a mistake.")
    return min(dt_utc, now_utc).astimezone(tz)  # a few seconds of clock drift is clamped to now


def _wall_check(dt: datetime) -> datetime:
    """Reject a wall-clock time that does not exist or happens twice (clocks changing)."""
    if dt.astimezone(UTC).astimezone(dt.tzinfo).replace(tzinfo=None) != dt.replace(tzinfo=None):
        raise ValueError(f"{_clock(dt)} does not exist that day because the clocks change.")
    if dt.replace(fold=1).utcoffset() != dt.replace(fold=0).utcoffset():
        raise ValueError(
            "That time happens twice tonight. Say how long ago instead, like 15 minutes ago."
        )
    return dt


def _local(day: date, hour: int, minute: int, tz: tzinfo) -> datetime:
    return _wall_check(datetime.combine(day, time(hour, minute), tzinfo=tz))


def parse_when(text: str, now: datetime, tz: tzinfo) -> datetime:
    """A moment from "now", "10 min ago", "an hour and a half ago", "4:52pm", "16:52" or ISO."""
    t = _clean(text)
    if t in ("now", "right now", "just now"):
        return now.astimezone(tz)

    days = _DAYS_AGO_RE.fullmatch(t)
    if days:
        then = now.astimezone(UTC) - timedelta(days=float(days.group(1)))
        return _check_range(then, now, tz)

    rel = _AGO_RE.fullmatch(normalize_numbers(t))
    if rel:
        seconds = parse_duration(rel.group(1))
        then = now.astimezone(UTC) - timedelta(seconds=seconds)
        return _check_range(then, now, tz)

    dayword = _DAYWORD_RE.search(t)
    if dayword:  # "yesterday at 4:52 pm", "4:52 pm yesterday", "last night at 11:45 pm"
        t = _clean(f"{t[: dayword.start()]} {t[dayword.end() :]}")
        if not ((c := _CLOCK_RE.fullmatch(t)) and (c.group(2) or c.group(3))):
            raise ValueError(f"I couldn't read the time {text.strip()!r}. Try: 'yesterday at 4:52 pm'.")

    clock = _CLOCK_RE.fullmatch(t)
    if clock and (clock.group(2) or clock.group(3)):
        hour, minute, ampm = int(clock.group(1)), int(clock.group(2) or 0), clock.group(3)
        if ampm:
            valid = 1 <= hour <= 12
            hour = hour % 12 + (12 if ampm == "pm" else 0)
        else:
            valid = hour <= 23
        if valid and minute <= 59:
            day = now.astimezone(tz).date()
            if dayword:
                if dayword.group(1) == "last night" and hour < 18:
                    raise ValueError(
                        "I'm not sure which night you mean. Say how long ago instead, "
                        "like 10 minutes ago."
                    )
                day -= timedelta(days=1)
            return _check_range(_local(day, hour, minute, tz), now, tz, bare_clock=not dayword)
        raise ValueError(f"{text.strip()!r} is not a real time of day. Try: {_EXAMPLES}.")

    if _ISO_RE.match(t):
        try:
            dt = datetime.fromisoformat(text.strip().upper())
        except ValueError:
            raise ValueError(f"I couldn't read {text.strip()!r}. Try: {_EXAMPLES}.") from None
        if dt.tzinfo is None:
            dt = _wall_check(dt.replace(tzinfo=tz))
        return _check_range(dt, now, tz)

    raise ValueError(f"I couldn't read the time {text.strip()!r}. Try: {_EXAMPLES}.")


def parse_date_bound(
    text: str, tz: tzinfo, *, end: bool = False, now: datetime | None = None
) -> datetime:
    """A start or end of a range. A bare date is local midnight, or 23:59:59 with ``end``."""
    t = text.strip().lower()
    day: date | None = None
    if t in ("today", "yesterday"):
        if now is None:
            raise ValueError(f"'{t}' needs the current time, which was not given.")
        day = now.astimezone(tz).date() - timedelta(days=1 if t == "yesterday" else 0)
    elif _DATE_RE.fullmatch(t):
        try:
            day = date.fromisoformat(t)
        except ValueError:
            raise ValueError(f"{text.strip()!r} is not a real date. Try: 2026-12-05.") from None
    if day is not None:
        if end:
            return datetime.combine(day, time(23, 59, 59), tzinfo=tz)
        return datetime.combine(day, time(0, 0), tzinfo=tz)
    if _ISO_RE.match(t):
        try:
            dt = datetime.fromisoformat(text.strip())
        except ValueError:
            raise ValueError(f"I couldn't read {text.strip()!r}. Try: 2026-12-05.") from None
        return dt if dt.tzinfo else dt.replace(tzinfo=tz)
    raise ValueError(f"I couldn't read the date {text.strip()!r}. Try: 2026-12-05 or today.")


def parse_since(text: str, now: datetime, tz: tzinfo) -> datetime:
    """The start for `nanit logs --since`: "24h", "90m", "7d", "2w" or a date bound."""
    t = text.strip().lower()
    days = _SINCE_DAYS_RE.fullmatch(t)
    if days:
        per_unit = 7 if days.group(2).startswith("w") else 1
        return (now.astimezone(UTC) - timedelta(days=float(days.group(1)) * per_unit)).astimezone(
            tz
        )
    try:
        return (now.astimezone(UTC) - timedelta(seconds=parse_duration(t))).astimezone(tz)
    except ValueError:
        pass
    try:
        return parse_date_bound(text, tz, now=now)
    except ValueError:
        raise ValueError(
            f"I couldn't read {text.strip()!r}. Try: 24h, 7d or 2026-12-05."
        ) from None
