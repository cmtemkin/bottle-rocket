"""What the assistant tools and the HTTP endpoint do, with no MCP or FastAPI in sight.

Plain async functions that take ``(config, service_factory, ...)`` and return JSON-friendly
dicts or strings. ``mcp_server.py`` registers them as MCP tools; ``server.py`` reuses
``write_entry``, ``get_summary`` and ``explain_error`` so both front ends say the same things.
"""

import logging
import math
import re
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any


from .config import Config
from .errors import (
    ApiError,
    AuthError,
    BabyNotFound,
    MfaRequired,
    NanitError,
    ParseError,
    UnknownMedication,
    WriteRejected,
    WriteUnconfirmed,
)
from .diary_api import MEDICATION_UNITS, SOLIDS_REACTIONS
from .export import entry_fields, to_csv, to_json
from .models import (
    DIAPER_TO_NANIT,
    FEED_TYPES,
    BottleFeed,
    DiaperChange,
    Entry,
    Medication,
    MedicationInfo,
    Nursing,
    Pumping,
    Sleep,
    Solids,
    WriteRequest,
    note_for,
)
from .parser import MAX_NURSING_SIDE_S
from .phrases import confirmation, deletion, describe_entry, time_ago, when_phrase
from .summary import get_summary as build_summary
from .timeparse import parse_date_bound, parse_when
from .units import MAX_BOTTLE_ML, MAX_BOTTLE_OZ, OZ_TO_ML

log = logging.getLogger("nanit_logger")

MAX_HOURS = 24 * 30  # the longest look-back get_recent_logs accepts
MAX_ENTRIES = 200  # get_recent_logs returns at most this many (newest first)
MAX_EXPORT_DAYS = 366
MIN_BOTTLE_ML = 1  # anything smaller is a slip, and would be written as 0
MAX_PUMPING_S = 2 * 3600
MAX_NOTE_CHARS = 200
MAX_SLEEP_S = 24 * 3600
MAX_FOOD_CHARS = 100
MAX_MEDICATION_CHARS = 40
MAX_DOSE = 1000
MAX_NAMES_SHOWN = 8
FUTURE_ALLOWANCE = timedelta(minutes=2)  # how far past "now" a nursing session may end
NOTHING_LOGGED = "Nothing was logged."
NOTHING_DELETED = "Nothing was deleted."

# What get_recent_logs(entry_type=...) accepts. "feed" means bottle and nursing.
ENTRY_TYPES = ("feed", "bottle", "nursing", "diaper", "pumping", "sleep", "solids", "medication")


class ToolInputError(ValueError):
    """The assistant passed a value we will not accept. The message says what to fix."""


# --- errors -------------------------------------------------------------------------------


def explain_error(exc: Exception, *, after: str = "") -> tuple[int, str]:
    """(HTTP status, one short sentence) for any exception. Logs the details, not the client.

    ``after`` is appended to failures where the write did not happen, for example
    "Nothing was logged." Use "" for reads. Nothing here ever implies something was logged.
    """
    tail = f" {after}" if after else ""
    if isinstance(exc, ParseError | ToolInputError):
        return 422, str(exc)
    if isinstance(exc, AuthError | MfaRequired):
        return 503, "The Nanit session has expired. Sign in again: on this server's home page, or with nanit login on the Mac."
    if isinstance(exc, UnknownMedication):
        log.warning("Nanit rejected a write: HTTP %s: %s", exc.status, exc.detail)
        return 422, f"Nanit does not know that medication.{tail} Trying again will not help."
    if isinstance(exc, WriteRejected):
        log.warning("Nanit rejected a write: HTTP %s: %s", exc.status, exc.detail)
        # Said plainly so an assistant does not keep retrying variations of the same entry.
        return 502, f"Nanit refused the entry.{tail} Trying again will not help."
    if isinstance(exc, BabyNotFound):
        return 500, str(exc)
    if isinstance(exc, WriteUnconfirmed):
        # The write went out and may have been stored: never say "nothing was logged" here.
        log.warning("Write outcome unknown: %s", exc)
        return 502, "I could not confirm that with Nanit. Check the Nanit app before trying again."
    if isinstance(exc, ApiError):
        log.warning("Nanit API error: %s", exc)
        return 502, f"Could not reach Nanit.{tail}"
    if isinstance(exc, NanitError):
        log.warning("Nanit error: %s", exc)
        return 500, f"{exc}{tail}".strip()
    log.error("Unexpected error", exc_info=exc)
    return 500, f"Something went wrong.{tail}"


# --- small helpers ------------------------------------------------------------------------


def _number(value: Any, name: str, maximum: float | None = None, unit: str = "") -> float:
    """A finite number above zero, and at most ``maximum`` when given."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise ToolInputError(f"{name} must be a number.")
    if value <= 0:
        raise ToolInputError(f"{name} must be more than zero.")
    if maximum is not None and value > maximum:
        raise ToolInputError(f"{name} of {value:g}{unit} is too large. Please check it.")
    return float(value)


def _when(at: str | None, now: datetime, config: Config) -> datetime | None:
    """The moment ``at`` names, or None when it is left out."""
    if at is None or not str(at).strip():
        return None
    try:
        return parse_when(str(at), now, config.tz)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from None


def entry_brief(entry: Entry, config: Config, now: datetime) -> dict[str, Any]:
    """The small object read tools return for one entry."""
    return {
        "id": entry.uid,
        "type": entry_fields(entry, config.tz)["type"],
        "description": describe_entry(entry, config.tz, config.units),
        "time": entry.time.astimezone(config.tz).isoformat(timespec="seconds"),
        "minutes_ago": max(0, int((now - entry.time).total_seconds() // 60)),
    }


def _matches_type(entry: Entry, wanted: str, config: Config) -> bool:
    if wanted == "feed":
        return entry.type in FEED_TYPES
    return entry_fields(entry, config.tz)["type"] == wanted


# --- reads --------------------------------------------------------------------------------


async def get_recent_logs(
    config: Config,
    service_factory: Callable,
    hours: float = 24,
    entry_type: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Entries from the last ``hours`` hours, newest first, with an id for each."""
    now = now or datetime.now(config.tz)
    hours = _number(hours, "hours", MAX_HOURS, " hours (the limit is 30 days)")
    wanted = None
    if entry_type is not None and str(entry_type).strip():
        wanted = str(entry_type).strip().lower()
        if wanted not in ENTRY_TYPES:
            raise ToolInputError(f"entry_type must be one of: {', '.join(ENTRY_TYPES)}.")
    async with service_factory(config) as svc:
        # Subtracted in UTC: local arithmetic would be an hour off across a clock change.
        entries = await svc.entries(now.astimezone(UTC) - timedelta(hours=hours), now)
    if wanted:
        entries = [e for e in entries if _matches_type(e, wanted, config)]
    newest_first = sorted(entries, key=lambda e: e.time, reverse=True)
    shown = newest_first[:MAX_ENTRIES]
    label = f"{hours:g} hours" if hours != 1 else "1 hour"
    kind = f" {wanted}" if wanted else ""
    if not shown:
        text = f"No{kind} entries in the last {label}."
    else:
        latest = shown[0]
        text = (
            f"{len(newest_first)}{kind} entries in the last {label}. Latest: "
            f"{describe_entry(latest, config.tz, config.units)} at "
            f"{when_phrase(latest.time, config.tz, now)}, {time_ago(latest.time, now)}."
        )
        if len(newest_first) > len(shown):
            text += f" Showing the newest {len(shown)}."
    return {
        "ok": True,
        "message": text,
        "count": len(shown),
        "entries": [entry_brief(e, config, now) for e in shown],
    }


async def get_summary(
    config: Config, service_factory: Callable, *, now: datetime | None = None
) -> dict[str, Any]:
    """The last feed and diaper plus 24-hour and since-midnight counts."""
    now = now or datetime.now(config.tz)
    async with service_factory(config) as svc:
        s = await build_summary(svc, config, now)

    def brief(entry: Entry | None) -> dict[str, Any] | None:
        return None if entry is None else entry_brief(entry, config, now)

    return {
        "ok": True,
        "message": s.text,
        "feeds_24h": s.feeds_24h,
        "diapers_24h": s.diapers_24h,
        "wet_24h": s.wet_24h,
        "dirty_24h": s.dirty_24h,
        "bottle_ml_24h": s.bottle_ml_24h,
        "feeds_today": s.feeds_today,
        "diapers_today": s.diapers_today,
        "wet_today": s.wet_today,
        "dirty_today": s.dirty_today,
        "last_feed": brief(s.last_feed),
        "last_diaper": brief(s.last_diaper),
    }


async def export_logs(
    config: Config,
    service_factory: Callable,
    from_date: str,
    to_date: str,
    format: str = "csv",
    *,
    now: datetime | None = None,
) -> str:
    """Every entry from the start of ``from_date`` to the end of ``to_date`` as CSV or JSON text."""
    now = now or datetime.now(config.tz)
    if format not in ("csv", "json"):
        raise ToolInputError('format must be "csv" or "json".')
    try:
        start = parse_date_bound(str(from_date), config.tz, now=now)
        end = parse_date_bound(str(to_date), config.tz, end=True, now=now)
    except ValueError as exc:
        raise ToolInputError(str(exc)) from None
    if end < start:
        raise ToolInputError("to_date is before from_date.")
    if end - start > timedelta(days=MAX_EXPORT_DAYS):
        raise ToolInputError(f"Export at most {MAX_EXPORT_DAYS} days at a time.")
    async with service_factory(config) as svc:
        entries = await svc.entries(start, end)
    return to_csv(entries, config.tz) if format == "csv" else to_json(entries, config.tz)


# --- writes -------------------------------------------------------------------------------


async def write_entry(
    config: Config,
    service_factory: Callable,
    request: WriteRequest,
    *,
    dry_run: bool = False,
    test: bool = False,
    note: str | None = None,
    now: datetime,
    svc: Any = None,
) -> dict[str, Any]:
    """Send one request to Nanit (unless dry_run) and return the confirmation payload.

    ``svc`` is an already open service, for a tool that had to ask Nanit something first.
    """
    if note is not None and not isinstance(note, str):
        raise ToolInputError("note must be text.")
    if note and len(note.strip()) > MAX_NOTE_CHARS:
        raise ToolInputError(f"note is too long: keep it under {MAX_NOTE_CHARS} characters.")
    if note or test:
        request = replace(request, note=note_for(note, test))
    # Built before the write so nothing can fail after Nanit has accepted the entry.
    message = confirmation(request, config.tz, dry_run=dry_run, now=now)
    if svc is not None:
        result = await svc.log(request, dry_run=dry_run)
    else:
        async with service_factory(config) as opened:
            result = await opened.log(request, dry_run=dry_run)
    return {"ok": True, "message": message, "entry_id": result.entry_uid, "dry_run": dry_run}


async def log_bottle(
    config: Config,
    service_factory: Callable,
    amount: float,
    unit: str = "oz",
    milk: str | None = None,
    at: str | None = None,
    dry_run: bool = False,
    test: bool = False,
    note: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(config.tz)
    if unit not in ("oz", "ml"):
        raise ToolInputError('unit must be "oz" or "ml".')
    if milk not in (None, "breastmilk", "formula"):
        raise ToolInputError('milk must be "breastmilk" or "formula" (or left out).')
    limit = MAX_BOTTLE_OZ if unit == "oz" else MAX_BOTTLE_ML
    amount = _number(amount, "amount", limit, f" {unit}, more than a bottle holds,")
    amount_ml = amount * OZ_TO_ML if unit == "oz" else amount
    if amount_ml < MIN_BOTTLE_ML:
        raise ToolInputError(f"amount of {amount:g} {unit} is too small. Please check it.")
    request = BottleFeed(
        at=_when(at, now, config) or now,
        amount_ml=amount_ml,
        unit=unit,
        milk=milk,
    )
    return await write_entry(
        config, service_factory, request, dry_run=dry_run, test=test, note=note, now=now
    )


def _nursing_durations(
    side: str, duration: float | None, left: float | None, right: float | None
) -> tuple[float | None, float | None]:
    """(left seconds, right seconds) from the three ways of giving durations."""
    minutes = {
        name: _number(value, name, MAX_NURSING_SIDE_S / 60, " minutes, over 2 hours,")
        for name, value in (
            ("duration_minutes", duration),
            ("left_minutes", left),
            ("right_minutes", right),
        )
        if value is not None
    }
    if "duration_minutes" in minutes:
        if len(minutes) > 1:
            raise ToolInputError(
                "Give either duration_minutes or left_minutes and right_minutes, not both."
            )
        seconds = minutes["duration_minutes"] * 60
        if side == "both":
            return seconds / 2, seconds / 2  # split evenly, like the spoken parser
        return (seconds, None) if side == "left" else (None, seconds)
    if side == "left" and "right_minutes" in minutes:
        raise ToolInputError("side is left but right_minutes was given.")
    if side == "right" and "left_minutes" in minutes:
        raise ToolInputError("side is right but left_minutes was given.")
    if side == "both" and len(minutes) == 1:
        raise ToolInputError(
            "For both sides give left_minutes and right_minutes together, "
            "or one duration_minutes to split evenly."
        )
    return (
        minutes["left_minutes"] * 60 if "left_minutes" in minutes else None,
        minutes["right_minutes"] * 60 if "right_minutes" in minutes else None,
    )


async def log_nursing(
    config: Config,
    service_factory: Callable,
    side: str,
    duration_minutes: float | None = None,
    left_minutes: float | None = None,
    right_minutes: float | None = None,
    at: str | None = None,
    dry_run: bool = False,
    test: bool = False,
    note: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(config.tz)
    if side not in ("left", "right", "both"):
        raise ToolInputError('side must be "left", "right" or "both".')
    left, right = _nursing_durations(side, duration_minutes, left_minutes, right_minutes)
    if any(seconds is not None and seconds < 1 for seconds in (left, right)):
        raise ToolInputError("A nursing duration under one second is too short. Please check it.")
    total = (left or 0) + (right or 0)
    start = _when(at, now, config)
    if start is None:  # told after the feed, so it began this long ago (as the spoken parser does)
        start = (now.astimezone(UTC) - timedelta(seconds=total)).astimezone(config.tz)
    elif start + timedelta(seconds=total) > now + FUTURE_ALLOWANCE:
        raise ToolInputError(
            "That session would end in the future. `at` is when it STARTED: check it."
        )
    request = Nursing(at=start, left_duration_s=left, right_duration_s=right, side=side)
    return await write_entry(
        config, service_factory, request, dry_run=dry_run, test=test, note=note, now=now
    )


async def log_diaper(
    config: Config,
    service_factory: Callable,
    kind: str,
    at: str | None = None,
    dry_run: bool = False,
    test: bool = False,
    note: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(config.tz)
    if kind not in DIAPER_TO_NANIT:
        raise ToolInputError('kind must be "wet", "dirty", "both" or "dry".')
    request = DiaperChange(at=_when(at, now, config) or now, kind=kind)
    return await write_entry(
        config, service_factory, request, dry_run=dry_run, test=test, note=note, now=now
    )


async def log_pumping(
    config: Config,
    service_factory: Callable,
    duration_minutes: float | None = None,
    left_amount: float | None = None,
    right_amount: float | None = None,
    total_amount: float | None = None,
    unit: str = "oz",
    at: str | None = None,
    dry_run: bool = False,
    test: bool = False,
    note: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(config.tz)
    if unit not in ("oz", "ml"):
        raise ToolInputError('unit must be "oz" or "ml".')
    limit = MAX_BOTTLE_OZ if unit == "oz" else MAX_BOTTLE_ML
    amounts = {
        name: _number(value, name, limit, f" {unit}, more than one session gives,")
        for name, value in (
            ("left_amount", left_amount),
            ("right_amount", right_amount),
            ("total_amount", total_amount),
        )
        if value is not None
    }
    if "total_amount" in amounts:
        if len(amounts) > 1:
            raise ToolInputError(
                "Give either total_amount or left_amount and right_amount, not both."
            )
        # A total with no sides is split evenly, as the Nanit app stores it.
        amounts = {"left_amount": amounts["total_amount"] / 2, "right_amount": amounts["total_amount"] / 2}
    to_ml = OZ_TO_ML if unit == "oz" else 1
    left = amounts["left_amount"] * to_ml if "left_amount" in amounts else None
    right = amounts["right_amount"] * to_ml if "right_amount" in amounts else None
    if any(ml is not None and ml < 0.1 for ml in (left, right)):
        raise ToolInputError("That amount is too small to store. Please check it.")
    seconds = None
    if duration_minutes is not None:
        seconds = _number(duration_minutes, "duration_minutes", MAX_PUMPING_S / 60, " minutes, over 2 hours,") * 60
        if seconds < 1:
            raise ToolInputError("A duration under one second is too short. Please check it.")
    if seconds is None and left is None and right is None:
        raise ToolInputError("Give a duration, an amount, or both: Nanit needs at least one.")
    start = _when(at, now, config)
    if start is None:  # told afterwards, so it began this long ago (same rule as nursing)
        start = (now.astimezone(UTC) - timedelta(seconds=seconds or 0)).astimezone(config.tz)
    elif start + timedelta(seconds=seconds or 0) > now + FUTURE_ALLOWANCE:
        raise ToolInputError(
            "That session would end in the future. `at` is when it STARTED: check it."
        )
    request = Pumping(
        at=start, duration_s=seconds, left_amount_ml=left, right_amount_ml=right, unit=unit
    )
    return await write_entry(
        config, service_factory, request, dry_run=dry_run, test=test, note=note, now=now
    )


def _text(value: Any, name: str, limit: int, *, required: bool = False) -> str | None:
    """A short piece of free text, stripped; None when left out."""
    if value is None or (isinstance(value, str) and not value.strip()):
        if required:
            raise ToolInputError(f"{name} is required.")
        return None
    if not isinstance(value, str):
        raise ToolInputError(f"{name} must be text.")
    value = " ".join(value.split())
    if len(value) > limit:
        raise ToolInputError(f"{name} is too long: keep it under {limit} characters.")
    return value


async def log_sleep(
    config: Config,
    service_factory: Callable,
    duration_minutes: float,
    at: str | None = None,
    dry_run: bool = False,
    test: bool = False,
    note: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(config.tz)
    seconds = _number(duration_minutes, "duration_minutes", MAX_SLEEP_S / 60, " minutes, over a day,") * 60
    if seconds < 60:
        raise ToolInputError("A sleep under one minute is too short. Please check it.")
    start = _when(at, now, config)
    if start is None:  # told after the baby woke, so it began this long ago
        start = (now.astimezone(UTC) - timedelta(seconds=seconds)).astimezone(config.tz)
    elif start + timedelta(seconds=seconds) > now + FUTURE_ALLOWANCE:
        raise ToolInputError(
            "That sleep would end in the future. `at` is when the baby FELL ASLEEP: check it."
        )
    return await write_entry(
        config, service_factory, Sleep(at=start, duration_s=seconds),
        dry_run=dry_run, test=test, note=note, now=now,
    )  # fmt: skip


async def log_solids(
    config: Config,
    service_factory: Callable,
    food: str | None = None,
    at: str | None = None,
    dry_run: bool = False,
    test: bool = False,
    note: str | None = None,
    reaction: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(config.tz)
    if reaction is not None and reaction not in SOLIDS_REACTIONS:
        raise ToolInputError('reaction must be "liked", "disliked" or "allergic" (or left out).')
    request = Solids(
        at=_when(at, now, config) or now,
        food=_text(food, "food", MAX_FOOD_CHARS),
        reaction=reaction,
    )
    return await write_entry(
        config, service_factory, request, dry_run=dry_run, test=test, note=note, now=now
    )


def _words(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).split()


def match_medications(said: str, listed: list[MedicationInfo]) -> list[MedicationInfo]:
    """The medications ``said`` could mean. One exact name (or id) wins outright; otherwise
    every medication whose name or active ingredient has a word starting with each word said,
    so "vitamin d" finds the vitamin D drops and "ibuprofen" finds Advil and Motrin."""
    wanted = _words(said)
    if not wanted:
        return []
    exact = [m for m in listed if wanted in (_words(m.name), _words(m.id))]
    if exact:
        return exact[:1]
    return [
        m
        for m in listed
        if all(
            any(have.startswith(word) for have in _words(f"{m.name} {m.active_ingredient or ''}"))
            for word in wanted
        )
    ]


def _names(medications: list[MedicationInfo]) -> str:
    shown = ", ".join(m.name for m in medications[:MAX_NAMES_SHOWN])
    more = len(medications) - MAX_NAMES_SHOWN
    return f"{shown} and {more} more" if more > 0 else shown


async def log_medication(
    config: Config,
    service_factory: Callable,
    name: str,
    amount: float | None = None,
    unit: str | None = None,
    create_custom: bool = False,
    at: str | None = None,
    dry_run: bool = False,
    test: bool = False,
    note: str | None = None,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(config.tz)
    name = _text(name, "name", MAX_MEDICATION_CHARS, required=True)
    if not _words(name):
        raise ToolInputError("name must be the medication's name, for example Tylenol.")
    if unit is not None and unit not in MEDICATION_UNITS:
        raise ToolInputError(
            f"unit must be one of: {', '.join(MEDICATION_UNITS)}. Nanit takes no other unit "
            "(not mg): leave amount and unit out and put the dose in the note instead."
        )
    if amount is not None:
        amount = _number(amount, "amount", MAX_DOSE, f" {unit or ''}".rstrip())
        if unit is None:
            raise ToolInputError(f"Give the unit of the amount: {', '.join(MEDICATION_UNITS)}.")
    elif unit is not None:
        raise ToolInputError("unit was given without an amount.")
    when = _when(at, now, config) or now
    async with service_factory(config) as svc:
        matches = match_medications(name, await svc.medications())
        added = ""
        if len(matches) == 1:
            chosen = matches[0]
        elif not create_custom:
            if matches:
                raise ToolInputError(
                    f"Nanit lists several medications for {name!r}: {_names(matches)}. Ask the "
                    f"person which one. {NOTHING_LOGGED}"
                )
            raise ToolInputError(
                f"Nanit has no medication called {name!r}. {NOTHING_LOGGED} Ask the person "
                "whether to add it to Nanit as a custom medication; if they say yes, call "
                "again with create_custom=true."
            )
        elif dry_run:
            chosen = MedicationInfo(id="(new)", name=name, is_custom=True)
            added = f" It would first add {name} to Nanit as a custom medication."
        else:
            chosen = await svc.create_medication(name)
            added = f" Added {chosen.name} to Nanit as a custom medication."
        request = Medication(
            at=when, name=chosen.name, medication_id=chosen.id, amount=amount, unit=unit
        )
        result = await write_entry(
            config, service_factory, request,
            dry_run=dry_run, test=test, note=note, now=now, svc=svc,
        )  # fmt: skip
    result["message"] += added
    result["medication"] = chosen.name
    return result


async def delete_log(
    config: Config,
    service_factory: Callable,
    entry_id: str,
    dry_run: bool = False,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(config.tz)
    entry_id = entry_id.strip() if isinstance(entry_id, str) else ""
    if not entry_id:
        raise ToolInputError("entry_id is required. Get it from get_recent_logs.")
    async with service_factory(config) as svc:
        result = await svc.delete(entry_id, dry_run=dry_run)
    message = deletion(result, config.tz, config.units, now=now)
    return {"ok": True, "message": message, "entry_id": entry_id, "dry_run": dry_run}
