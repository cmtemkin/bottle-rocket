"""Plain data shared by the API client, CLI, HTTP server and MCP server.

Every datetime in this package is timezone-aware. Entries read from Nanit are in UTC;
convert with ``.astimezone(config.tz)`` only when showing them.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Literal

# Nanit's own names for entry types, as GET /babies/{uid}/calendar returns them.
# Other types (sleep, auto_sleep, semi_auto_sleep, and whatever Nanit adds) pass through as-is.
TYPE_BOTTLE = "bottle_feed"
TYPE_NURSING = "nursing"
TYPE_DIAPER = "diaper_change"
TYPE_PUMPING = "pumping"
TYPE_SLEEP = "sleep"  # a nap or night sleep logged by hand (the camera's are auto_sleep)
TYPE_SOLIDS = "solids"
TYPE_MEDICATION = "medication"
FEED_TYPES = frozenset({TYPE_BOTTLE, TYPE_NURSING})

# Nanit's diaper values (the "change_type" field) and our spoken/CLI words for them.
# "dry" is a change with nothing in it (the app's Dry button).
DIAPER_TO_NANIT = {"wet": "pee", "dirty": "poo", "both": "mixed", "dry": "dry"}
NANIT_TO_DIAPER = {"pee": "wet", "poo": "dirty", "mixed": "both", "dry": "dry"}

TEST_NOTE = "TEST"


def note_for(note: str | None, test: bool) -> str | None:
    """The note to store. ``test`` marks the entry so it is easy to find and delete."""
    note = (note or "").strip()
    if test:
        return f"{TEST_NOTE}: {note}" if note else TEST_NOTE
    return note or None


@dataclass(frozen=True)
class Baby:
    uid: str
    name: str
    birth_date: date | None = None


@dataclass(frozen=True)
class Entry:
    """One row of a baby's Nanit calendar (care logs plus camera sleep sessions)."""

    uid: str
    type: str  # Nanit's type token, e.g. "bottle_feed"
    time: datetime  # start of the entry, UTC
    baby_uid: str
    change_type: str | None = None  # diaper_change: "pee", "poo", "mixed" or "dry"
    feed_amount_ml: float | None = None  # bottle_feed
    left_duration_s: float | None = None  # nursing
    right_duration_s: float | None = None  # nursing
    left_amount_ml: float | None = None  # pumping
    right_amount_ml: float | None = None  # pumping
    duration_s: float | None = None  # pumping, sleep
    end_time: datetime | None = None  # UTC, when the row gives one
    medication_name: str | None = None  # medication: the name Nanit shows, e.g. "Tylenol"
    dose_amount: float | None = None  # medication: how much was given, in dose_unit
    dose_unit: str | None = None  # medication: "ml", "drops", "tablet", ...
    reaction: str | None = None  # solids: "liked", "disliked" or "allergic"
    comment: str | None = None  # the entry's note
    logged_by: str | None = None  # name of the person who logged it
    # The row exactly as Nanit sent it, so nothing the API returns is lost in exports.
    raw: dict[str, Any] = field(default_factory=dict, compare=False, repr=False)


# --- What we ask Nanit to create -------------------------------------------------------


@dataclass(frozen=True)
class BottleFeed:
    at: datetime
    amount_ml: float
    unit: Literal["oz", "ml"] = "oz"  # the unit the person used, for the confirmation
    milk: Literal["breastmilk", "formula"] | None = None
    note: str | None = None


@dataclass(frozen=True)
class Nursing:
    at: datetime  # start of the session
    left_duration_s: float | None = None
    right_duration_s: float | None = None
    # "both" with no durations means both sides, lengths unknown.
    side: Literal["left", "right", "both"] = "both"
    note: str | None = None


@dataclass(frozen=True)
class DiaperChange:
    at: datetime
    kind: Literal["wet", "dirty", "both", "dry"] = "wet"
    note: str | None = None


@dataclass(frozen=True)
class Pumping:
    """Nanit wants at least one of the three: a duration or an amount from either side."""

    at: datetime  # start of the session
    duration_s: float | None = None
    left_amount_ml: float | None = None
    right_amount_ml: float | None = None
    unit: Literal["oz", "ml"] = "oz"  # the unit the person used, for the confirmation
    note: str | None = None


@dataclass(frozen=True)
class Sleep:
    """A nap or night sleep entered by hand."""

    at: datetime  # when the baby fell asleep
    duration_s: float
    note: str | None = None


@dataclass(frozen=True)
class Solids:
    """A solid-food meal. The food is free text and goes into the note (see diary_api)."""

    at: datetime
    food: str | None = None
    reaction: Literal["liked", "disliked", "allergic"] | None = None
    note: str | None = None


@dataclass(frozen=True)
class Medication:
    """One dose of a medication from Nanit's list (see MedicationInfo)."""

    at: datetime
    name: str  # the name Nanit shows, for the confirmation
    medication_id: str  # Nanit's id, e.g. "tylenol" or "cmed_..." for a custom one
    amount: float | None = None
    unit: str | None = None  # one of diary_api.MEDICATION_UNITS
    note: str | None = None


@dataclass(frozen=True)
class MedicationInfo:
    """One row of the baby's medication list: Nanit's own catalogue plus custom ones."""

    id: str
    name: str
    active_ingredient: str | None = None
    is_custom: bool = False


WriteRequest = BottleFeed | Nursing | DiaperChange | Pumping | Sleep | Solids | Medication


@dataclass(frozen=True)
class WireRequest:
    """The exact HTTP request a write sends (or, in a dry run, would send) to Nanit."""

    method: str  # "POST" or "DELETE"
    path: str  # relative to the API base, e.g. "/babies/<uid>/diary/logs"
    json: dict[str, Any] | None = None


@dataclass(frozen=True)
class WriteResult:
    """Outcome of a log or delete. Turn it into a sentence with ``phrases``."""

    dry_run: bool
    entry_uid: str | None = None  # the created or deleted entry, when known
    request: WriteRequest | None = None  # set for a log, None for a delete
    # For a log: the new entry as read back from Nanit afterwards (None when it could not
    # be read back, and in a dry run). For a delete: the entry as it was before, when found.
    entry: Entry | None = None
    wire: WireRequest | None = None  # what was (or would be) sent


@dataclass(frozen=True)
class Summary:
    """What GET /summary and the MCP get_summary tool report. ``text`` is plain English."""

    text: str
    last_feed: Entry | None
    last_diaper: Entry | None
    feeds_24h: int
    bottle_ml_24h: float
    wet_24h: int  # diapers with pee: wet or both
    dirty_24h: int  # diapers with poo: dirty or both
    diapers_24h: int
    feeds_today: int  # since local midnight
    wet_today: int
    dirty_today: int
    diapers_today: int
