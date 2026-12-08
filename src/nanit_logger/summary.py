"""What the last day looks like, as numbers and as a sentence to read aloud."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta, tzinfo

from .config import Config
from .models import FEED_TYPES, TYPE_BOTTLE, TYPE_DIAPER, Entry, Summary
from .phrases import describe_entry, time_ago, when_phrase

LOOKBACK = timedelta(days=7)


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _count(entries: list[Entry]) -> tuple[int, float, int, int, int]:
    """(feeds, bottle ml, wet, dirty, diapers) for these entries."""
    feeds = sum(1 for e in entries if e.type in FEED_TYPES)
    bottle_ml = sum(e.feed_amount_ml or 0 for e in entries if e.type == TYPE_BOTTLE)
    diapers = [e for e in entries if e.type == TYPE_DIAPER]
    wet = sum(1 for e in diapers if e.change_type in ("pee", "mixed"))
    dirty = sum(1 for e in diapers if e.change_type in ("poo", "mixed"))
    return feeds, bottle_ml, wet, dirty, len(diapers)


def _last_sentence(label: str, none: str, entry: Entry | None, now, tz, units) -> str:
    if entry is None:
        return f"No {none} logged in the last 7 days."
    what = describe_entry(entry, tz, units)
    return f"Last {label}: {what} at {when_phrase(entry.time, tz, now)}, {time_ago(entry.time, now)}."


def build_summary(entries: list[Entry], now: datetime, tz: tzinfo, units: str) -> Summary:
    """Summarise entries as of ``now``. Entries after ``now`` are ignored."""
    past = sorted((e for e in entries if e.time <= now), key=lambda e: e.time)
    day_ago = now.astimezone(UTC) - timedelta(hours=24)  # elapsed time, not wall clock
    midnight = datetime.combine(now.astimezone(tz).date(), time(0, 0), tzinfo=tz)

    last_feed = next((e for e in reversed(past) if e.type in FEED_TYPES), None)
    last_diaper = next((e for e in reversed(past) if e.type == TYPE_DIAPER), None)

    in_24h = [e for e in past if e.time > day_ago]
    today = [e for e in past if e.time >= midnight.astimezone(UTC)]
    feeds_24h, bottle_ml_24h, wet_24h, dirty_24h, diapers_24h = _count(in_24h)
    feeds_today, _, wet_today, dirty_today, diapers_today = _count(today)

    sentences = [
        _last_sentence("feed", "feeds", last_feed, now, tz, units),
        _last_sentence("diaper", "diapers", last_diaper, now, tz, units),
    ]
    if feeds_24h == 0 and diapers_24h == 0:
        sentences.append("Nothing logged in the last 24 hours.")
    else:
        line = f"In the last 24 hours: {_plural(feeds_24h, 'feed')}, {_plural(diapers_24h, 'diaper')}"
        if diapers_24h:
            line += f", {wet_24h} wet and {dirty_24h} dirty"
        sentences.append(line + ".")

    return Summary(
        text=" ".join(sentences),
        last_feed=last_feed,
        last_diaper=last_diaper,
        feeds_24h=feeds_24h,
        bottle_ml_24h=bottle_ml_24h,
        wet_24h=wet_24h,
        dirty_24h=dirty_24h,
        diapers_24h=diapers_24h,
        feeds_today=feeds_today,
        wet_today=wet_today,
        dirty_today=dirty_today,
        diapers_today=diapers_today,
    )


async def get_summary(service, config: Config, now: datetime | None = None) -> Summary:
    """Fetch the last 7 days from ``service`` and summarise them."""
    now = now or datetime.now(UTC)  # the one place a default clock is allowed
    entries = await service.entries(now.astimezone(UTC) - LOOKBACK, now)
    return build_summary(entries, now, config.tz, config.units)
