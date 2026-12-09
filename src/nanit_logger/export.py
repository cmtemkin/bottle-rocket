"""CSV and JSON exports of care-log entries, for a pediatrician or a spreadsheet."""

from __future__ import annotations

import csv
import io
import json
from datetime import UTC, tzinfo
from typing import Any

from .models import (
    NANIT_TO_DIAPER,
    TYPE_BOTTLE,
    TYPE_DIAPER,
    TYPE_NURSING,
    TYPE_PUMPING,
    Entry,
)
from .phrases import SLEEP_TYPES, format_dose
from .units import OZ_TO_ML

COLUMNS = [
    "date", "time", "type", "diaper", "bottle_oz", "bottle_ml", "nursing_left_min",
    "nursing_right_min", "nursing_total_min", "pumped_left_ml", "pumped_right_ml",
    "duration_min", "end_time", "medication", "dose", "note", "logged_by", "time_utc", "uid",
]  # fmt: skip

_FRIENDLY = {
    TYPE_BOTTLE: "bottle",
    TYPE_NURSING: "nursing",
    TYPE_DIAPER: "diaper",
    TYPE_PUMPING: "pumping",
}


def _num(value: float | None, digits: int = 1) -> float | int | None:
    if value is None:
        return None
    rounded = round(value, digits)
    return int(rounded) if rounded == int(rounded) else rounded


def _minutes(seconds: float | None) -> float | int | None:
    return None if seconds is None else _num(seconds / 60)


def entry_fields(entry: Entry, tz: tzinfo) -> dict[str, Any]:
    """The readable columns for one entry. None where a value does not apply."""
    local = entry.time.astimezone(tz)
    left, right = entry.left_duration_s, entry.right_duration_s
    nursing = entry.type == TYPE_NURSING
    duration = None
    if entry.type == TYPE_PUMPING or entry.type in SLEEP_TYPES:
        duration = entry.duration_s
        if duration is None and entry.end_time is not None:
            duration = (entry.end_time - entry.time).total_seconds()
    bottle_ml = entry.feed_amount_ml if entry.type == TYPE_BOTTLE else None
    return {
        "date": f"{local:%Y-%m-%d}",
        "time": f"{local:%H:%M}",
        "type": "sleep" if entry.type in SLEEP_TYPES else _FRIENDLY.get(entry.type, entry.type),
        "diaper": (
            NANIT_TO_DIAPER.get(entry.change_type, entry.change_type)
            if entry.type == TYPE_DIAPER and entry.change_type
            else None
        ),
        "bottle_oz": None if bottle_ml is None else _num(bottle_ml / OZ_TO_ML, 2),
        "bottle_ml": _num(bottle_ml),
        "nursing_left_min": _minutes(left) if nursing else None,
        "nursing_right_min": _minutes(right) if nursing else None,
        "nursing_total_min": (
            _minutes((left or 0) + (right or 0))
            if nursing and (left is not None or right is not None)
            else None
        ),
        "pumped_left_ml": _num(entry.left_amount_ml),
        "pumped_right_ml": _num(entry.right_amount_ml),
        "duration_min": _minutes(duration),
        "end_time": (
            entry.end_time.astimezone(tz).isoformat(timespec="seconds") if entry.end_time else None
        ),
        "medication": entry.medication_name,
        "dose": format_dose(entry.dose_amount, entry.dose_unit) or None,
        "note": entry.comment,
        "logged_by": entry.logged_by,
        "time_utc": entry.time.astimezone(UTC).isoformat(timespec="seconds"),
        "uid": entry.uid,
    }


def _oldest_first(entries: list[Entry]) -> list[Entry]:
    return sorted(entries, key=lambda e: e.time)


def to_csv(entries: list[Entry], tz: tzinfo) -> str:
    """Header row plus one row per entry, oldest first."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for entry in _oldest_first(entries):
        fields = entry_fields(entry, tz)
        writer.writerow(["" if fields[c] is None else fields[c] for c in COLUMNS])
    return out.getvalue()


def to_json(entries: list[Entry], tz: tzinfo) -> str:
    """Pretty JSON list, oldest first. Each item has the readable fields plus ``raw``."""
    items = [{**entry_fields(e, tz), "raw": e.raw} for e in _oldest_first(entries)]
    return json.dumps(items, indent=2, ensure_ascii=False, default=str)
