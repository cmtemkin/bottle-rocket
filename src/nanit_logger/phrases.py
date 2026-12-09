"""Sentences for people and text-to-speech. Times are shown in the baby's local time zone."""

from __future__ import annotations

from datetime import datetime, tzinfo

from .models import (
    TYPE_BOTTLE,
    TYPE_DIAPER,
    TYPE_NURSING,
    TYPE_MEDICATION,
    TYPE_PUMPING,
    TYPE_SOLIDS,
    BottleFeed,
    DiaperChange,
    Entry,
    Medication,
    Nursing,
    Pumping,
    Sleep,
    Solids,
    WriteRequest,
    WriteResult,
)
from .units import format_amount, format_duration

SLEEP_TYPES = frozenset({"sleep", "auto_sleep", "semi_auto_sleep"})
_DIAPER_WORDS = {
    "pee": "wet diaper",
    "poo": "dirty diaper",
    "mixed": "wet and dirty diaper",
    "dry": "dry diaper",
}
_KIND_WORDS = {
    "wet": "wet diaper",
    "dirty": "dirty diaper",
    "both": "wet and dirty diaper",
    "dry": "dry diaper",
}
_SIDE_WORDS = {"left": "left side", "right": "right side", "both": "both sides"}


def clock_time(dt: datetime, tz: tzinfo) -> str:
    """"4:52 PM" in tz."""
    local = dt.astimezone(tz)
    return f"{local.hour % 12 or 12}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


def when_phrase(dt: datetime, tz: tzinfo, now: datetime | None = None) -> str:
    """"4:52 PM" for today; "4:52 PM yesterday", "4:52 PM on Friday" or "... on Nov 28" else.

    Without ``now`` the day is not mentioned, so callers that can be showing an older time
    should pass it.
    """
    local = dt.astimezone(tz)
    text = clock_time(local, tz)
    if now is None:
        return text
    days_back = (now.astimezone(tz).date() - local.date()).days
    if days_back == 0:
        return text
    if days_back == 1:
        return f"{text} yesterday"
    if 2 <= days_back <= 6:
        return f"{text} on {local:%A}"
    return f"{text} on {local:%b} {local.day}"


def _article(phrase: str) -> str:
    """"a" or "an" for a phrase that starts with a number, as it would be read aloud."""
    digits = ""
    for char in phrase:
        if not char.isdigit():
            break
        digits += char
    if not digits:
        return "a"
    n = int(digits)
    return "an" if n in (11, 18) or digits[0] == "8" else "a"


def _minutes(seconds: float | None) -> str:
    return format_duration(seconds) if seconds else ""


def _nursing_parts(request: Nursing) -> tuple[list[str], bool]:
    parts = [_SIDE_WORDS[request.side]]
    left, right = request.left_duration_s, request.right_duration_s
    if left and right:
        parts += [f"left {_minutes(left)}", f"right {_minutes(right)}"]
    elif left or right:
        parts.append(_minutes(left or right))
    return parts, bool(left or right)


_DOSE_ONE = {"drops": "drop"}
_DOSE_MANY = {"tablet": "tablets", "application": "applications", "spray": "sprays"}


def format_dose(amount: float | None, unit: str | None) -> str:
    """"2.5 ml", "1 drop", "2 tablets"; "" when no amount was given."""
    if amount is None:
        return ""
    if not unit:
        return f"{amount:g}"
    word = _DOSE_ONE.get(unit, unit) if amount == 1 else _DOSE_MANY.get(unit, unit)
    return f"{amount:g} {word}"


def confirmation(
    request: WriteRequest, tz: tzinfo, *, dry_run: bool = False, now: datetime | None = None
) -> str:
    """"Logged a 3 oz bottle at 4:52 PM." or, with dry_run, "Dry run: would log ..."."""
    head = "Dry run: would log" if dry_run else "Logged"
    when = when_phrase(request.at, tz, now)
    if isinstance(request, BottleFeed):
        amount = format_amount(request.amount_ml, request.unit)
        milk = {"formula": " of formula", "breastmilk": " of breast milk"}.get(request.milk, "")
        return f"{head} {_article(amount)} {amount} bottle{milk} at {when}."
    if isinstance(request, Nursing):
        parts, has_duration = _nursing_parts(request)
        start = "starting at" if has_duration else "at"
        return f"{head} nursing, {', '.join(parts)}, {start} {when}."
    if isinstance(request, DiaperChange):
        return f"{head} a {_KIND_WORDS[request.kind]} at {when}."
    if isinstance(request, Pumping):
        parts = ["pumping"]
        if request.duration_s:
            parts.append(format_duration(request.duration_s))
        for side, ml in (("left", request.left_amount_ml), ("right", request.right_amount_ml)):
            if ml:
                parts.append(f"{side} {format_amount(ml, request.unit)}")
        start = "starting at" if request.duration_s else "at"
        return f"{head} {', '.join(parts)}, {start} {when}."
    if isinstance(request, Sleep):
        return f"{head} sleep, {format_duration(request.duration_s)}, starting at {when}."
    if isinstance(request, Solids):
        food = f": {request.food}" if request.food else ""
        reaction = f" ({request.reaction})" if request.reaction else ""
        return f"{head} solids{food}{reaction} at {when}."
    if isinstance(request, Medication):
        dose = format_dose(request.amount, request.unit)
        return f"{head} {request.name}{f', {dose},' if dose else ''} at {when}."
    raise TypeError(f"not a write request: {request!r}")


def describe_entry(entry: Entry, tz: tzinfo, units: str) -> str:
    """What an entry is, without when: "3 oz bottle", "nursing, left 10 min, right 5 min"."""
    kind = entry.type
    if kind == TYPE_BOTTLE:
        text = (
            f"{format_amount(entry.feed_amount_ml, units)} bottle"
            if entry.feed_amount_ml
            else "bottle"
        )
    elif kind == TYPE_NURSING:
        parts = ["nursing"]
        if entry.left_duration_s:
            parts.append(f"left {format_duration(entry.left_duration_s)}")
        if entry.right_duration_s:
            parts.append(f"right {format_duration(entry.right_duration_s)}")
        text = ", ".join(parts)
    elif kind == TYPE_DIAPER:
        text = _DIAPER_WORDS.get(entry.change_type or "", "diaper")
    elif kind == TYPE_PUMPING:
        total = (entry.left_amount_ml or 0) + (entry.right_amount_ml or 0)
        text = f"pumping, {format_amount(total, units)}" if total else "pumping"
    elif kind in SLEEP_TYPES:
        seconds = entry.duration_s
        if not seconds and entry.end_time:
            seconds = (entry.end_time - entry.time).total_seconds()
        text = f"sleep, {format_duration(seconds)}" if seconds and seconds > 0 else "sleep"
    elif kind == TYPE_SOLIDS:
        text = f"solids ({entry.reaction})" if entry.reaction else "solids"
    elif kind == TYPE_MEDICATION:
        text = entry.medication_name or "medication"
        dose = format_dose(entry.dose_amount, entry.dose_unit)
        if dose:
            text += f", {dose}"
    else:
        text = kind.replace("_", " ")
    if entry.comment:
        text += f' "{entry.comment}"'
    return text


def entry_line(entry: Entry, tz: tzinfo, units: str) -> str:
    """One line for `nanit logs`: when, what, who, and the uid that `nanit delete` takes."""
    local = entry.time.astimezone(tz)
    parts = [
        f"{local:%a %b} {local.day}, {clock_time(local, tz)}",
        describe_entry(entry, tz, units),
    ]
    if entry.logged_by:
        parts.append(f"({entry.logged_by})")
    parts.append(entry.uid)
    return "  ".join(parts)


def deletion(
    result: WriteResult, tz: tzinfo, units: str, *, now: datetime | None = None
) -> str:
    """"Deleted entry abc123 (3 oz bottle at 4:52 PM)." and its dry-run and not-found forms."""
    entry = result.entry
    uid = result.entry_uid or (entry.uid if entry else "")
    if entry is None:
        if result.dry_run:
            return f"Dry run: no entry {uid} found in the last 30 days."
        return f"Deleted entry {uid}."
    detail = f"{describe_entry(entry, tz, units)} at {when_phrase(entry.time, tz, now)}"
    verb = "Dry run: would delete" if result.dry_run else "Deleted"
    return f"{verb} entry {uid} ({detail})."


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def time_ago(then: datetime, now: datetime) -> str:
    """"just now", "5 minutes ago", "1 hour 10 minutes ago", "2 days ago"."""
    seconds = (now - then).total_seconds()
    if seconds < 60:
        return "just now"
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{_plural(minutes, 'minute')} ago"
    hours, minutes = divmod(minutes, 60)
    if hours < 24:
        if minutes == 0:
            return f"{_plural(hours, 'hour')} ago"
        return f"{_plural(hours, 'hour')} {_plural(minutes, 'minute')} ago"
    return f"{_plural(hours // 24, 'day')} ago"
