from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nanit_logger.models import BottleFeed, DiaperChange, Entry, Nursing, WriteResult
from nanit_logger.phrases import (
    confirmation,
    deletion,
    describe_entry,
    entry_line,
    time_ago,
)
from nanit_logger.units import OZ_TO_ML

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 5, 16, 52, tzinfo=TZ)


def entry(type_, **kw):
    return Entry(uid=kw.pop("uid", "abc123"), type=type_, time=kw.pop("time", NOW.astimezone(UTC)),
                 baby_uid="b1", **kw)  # fmt: skip


def oz(n):
    return n * OZ_TO_ML


@pytest.mark.parametrize(
    "request_, expected",
    [
        (BottleFeed(NOW, oz(3)), "Logged a 3 oz bottle at 4:52 PM."),
        (BottleFeed(NOW, oz(3), milk="formula"), "Logged a 3 oz bottle of formula at 4:52 PM."),
        (BottleFeed(NOW, oz(3), milk="breastmilk"), "Logged a 3 oz bottle of breast milk at 4:52 PM."),
        (BottleFeed(NOW, oz(3.5)), "Logged a 3.5 oz bottle at 4:52 PM."),
        (BottleFeed(NOW, oz(8)), "Logged an 8 oz bottle at 4:52 PM."),
        (BottleFeed(NOW, 90, unit="ml"), "Logged a 90 ml bottle at 4:52 PM."),
        (BottleFeed(NOW, 80, unit="ml"), "Logged an 80 ml bottle at 4:52 PM."),
        (BottleFeed(NOW, 88.72), "Logged a 3 oz bottle at 4:52 PM."),
        (
            Nursing(NOW.replace(minute=37), left_duration_s=900, side="left"),
            "Logged nursing, left side, 15 min, starting at 4:37 PM.",
        ),
        (
            Nursing(NOW.replace(minute=37), right_duration_s=900, side="right"),
            "Logged nursing, right side, 15 min, starting at 4:37 PM.",
        ),
        (Nursing(NOW, side="both"), "Logged nursing, both sides, at 4:52 PM."),
        (
            Nursing(NOW.replace(minute=37), 600, 300, side="both"),
            "Logged nursing, both sides, left 10 min, right 5 min, starting at 4:37 PM.",
        ),
        (DiaperChange(NOW, "wet"), "Logged a wet diaper at 4:52 PM."),
        (DiaperChange(NOW, "dirty"), "Logged a dirty diaper at 4:52 PM."),
        (DiaperChange(NOW, "both"), "Logged a wet and dirty diaper at 4:52 PM."),
        (DiaperChange(NOW.replace(hour=0, minute=5), "wet"), "Logged a wet diaper at 12:05 AM."),
    ],
)
def test_confirmation(request_, expected):
    assert confirmation(request_, TZ) == expected


def test_confirmation_dry_run_never_says_logged():
    text = confirmation(BottleFeed(NOW, oz(3)), TZ, dry_run=True)
    assert text == "Dry run: would log a 3 oz bottle at 4:52 PM."
    assert "Logged" not in text
    assert confirmation(DiaperChange(NOW, "both"), TZ, dry_run=True) == (
        "Dry run: would log a wet and dirty diaper at 4:52 PM."
    )
    assert confirmation(Nursing(NOW, side="both"), TZ, dry_run=True).startswith("Dry run: would log")


def test_confirmation_shows_local_time_for_any_input_zone():
    utc_time = datetime(2026, 12, 5, 21, 52, tzinfo=UTC)
    assert confirmation(DiaperChange(utc_time, "wet"), TZ) == "Logged a wet diaper at 4:52 PM."


@pytest.mark.parametrize(
    "then, suffix",
    [
        (NOW - timedelta(hours=1), ""),
        (NOW.replace(hour=0, minute=30), ""),
        (NOW - timedelta(days=1), " yesterday"),
        (NOW - timedelta(days=3), " on Wednesday"),
        (NOW - timedelta(days=6), " on Sunday"),
        (NOW - timedelta(days=9), " on Nov 26"),
    ],
)
def test_confirmation_names_the_day_only_when_not_today(then, suffix):
    text = confirmation(DiaperChange(then, "wet"), TZ, now=NOW)
    clock = then.astimezone(TZ).strftime("%I:%M %p").lstrip("0")
    assert text == f"Logged a wet diaper at {clock}{suffix}."


def test_confirmation_without_now_does_not_guess_the_day():
    text = confirmation(DiaperChange(NOW - timedelta(days=3), "wet"), TZ)
    assert "Wednesday" not in text


@pytest.mark.parametrize(
    "e, expected",
    [
        (entry("bottle_feed", feed_amount_ml=oz(3)), "3 oz bottle"),
        (entry("bottle_feed", feed_amount_ml=oz(3), comment="TEST"), '3 oz bottle "TEST"'),
        (entry("bottle_feed"), "bottle"),
        (
            entry("nursing", left_duration_s=600, right_duration_s=300),
            "nursing, left 10 min, right 5 min",
        ),
        (entry("nursing", left_duration_s=600), "nursing, left 10 min"),
        (entry("nursing"), "nursing"),
        (entry("diaper_change", change_type="pee"), "wet diaper"),
        (entry("diaper_change", change_type="poo"), "dirty diaper"),
        (entry("diaper_change", change_type="mixed"), "wet and dirty diaper"),
        (entry("diaper_change", change_type="dry"), "dry diaper"),
        (entry("diaper_change"), "diaper"),
        (entry("pumping", left_amount_ml=60, right_amount_ml=60), "pumping, 4 oz"),
        (entry("sleep", duration_s=3900), "sleep, 1 hr 5 min"),
        (
            entry("auto_sleep", end_time=NOW.astimezone(UTC) + timedelta(minutes=65)),
            "sleep, 1 hr 5 min",
        ),
        (entry("sleep"), "sleep"),
        (entry("tummy_time"), "tummy time"),
    ],
)
def test_describe_entry_in_oz(e, expected):
    assert describe_entry(e, TZ, "oz") == expected


def test_describe_entry_in_ml():
    assert describe_entry(entry("bottle_feed", feed_amount_ml=oz(3)), TZ, "ml") == "89 ml bottle"
    pumped = entry("pumping", left_amount_ml=60, right_amount_ml=60)
    assert describe_entry(pumped, TZ, "ml") == "pumping, 120 ml"


def test_entry_line_has_time_description_who_and_uid_last():
    e = entry("bottle_feed", feed_amount_ml=oz(3), comment="TEST", logged_by="Mom", uid="u-42")
    line = entry_line(e, TZ, "oz")
    assert line == 'Sat Dec 5, 4:52 PM  3 oz bottle "TEST"  (Mom)  u-42'
    assert line.endswith("u-42")


def test_entry_line_without_logger():
    e = entry("diaper_change", change_type="pee", uid="zzz")
    assert entry_line(e, TZ, "oz") == "Sat Dec 5, 4:52 PM  wet diaper  zzz"


def test_deletion_sentences():
    found = entry("bottle_feed", feed_amount_ml=oz(3))
    assert deletion(WriteResult(False, "abc123", entry=found), TZ, "oz") == (
        "Deleted entry abc123 (3 oz bottle at 4:52 PM)."
    )
    assert deletion(WriteResult(True, "abc123", entry=found), TZ, "oz") == (
        "Dry run: would delete entry abc123 (3 oz bottle at 4:52 PM)."
    )
    assert deletion(WriteResult(True, "abc123"), TZ, "oz") == (
        "Dry run: no entry abc123 found in the last 30 days."
    )
    assert deletion(WriteResult(False, "abc123"), TZ, "oz") == "Deleted entry abc123."


def test_deletion_names_an_older_day_when_given_now():
    old = entry("diaper_change", change_type="pee", time=(NOW - timedelta(days=1)).astimezone(UTC))
    text = deletion(WriteResult(False, "abc123", entry=old), TZ, "oz", now=NOW)
    assert text == "Deleted entry abc123 (wet diaper at 4:52 PM yesterday)."


@pytest.mark.parametrize(
    "delta, expected",
    [
        (timedelta(seconds=0), "just now"),
        (timedelta(seconds=59), "just now"),
        (timedelta(minutes=1), "1 minute ago"),
        (timedelta(minutes=5), "5 minutes ago"),
        (timedelta(minutes=59, seconds=59), "59 minutes ago"),
        (timedelta(hours=1), "1 hour ago"),
        (timedelta(hours=1, minutes=10), "1 hour 10 minutes ago"),
        (timedelta(hours=2, minutes=32), "2 hours 32 minutes ago"),
        (timedelta(hours=2, minutes=1), "2 hours 1 minute ago"),
        (timedelta(hours=23, minutes=59), "23 hours 59 minutes ago"),
        (timedelta(days=1), "1 day ago"),
        (timedelta(days=2, hours=5), "2 days ago"),
        (timedelta(seconds=-30), "just now"),
    ],
)
def test_time_ago(delta, expected):
    assert time_ago(NOW - delta, NOW) == expected


def test_describe_solids_and_medication():
    assert describe_entry(entry("solids", comment="oatmeal"), TZ, "oz") == 'solids "oatmeal"'
    assert describe_entry(entry("medication", medication_name="Tylenol"), TZ, "oz") == "Tylenol"
    dosed = entry("medication", medication_name="Tylenol", dose_amount=2.5, dose_unit="ml")
    assert describe_entry(dosed, TZ, "oz") == "Tylenol, 2.5 ml"
    assert describe_entry(entry("solids", reaction="liked"), TZ, "oz") == "solids (liked)"
    assert describe_entry(entry("medication"), TZ, "oz") == "medication"
    assert describe_entry(entry("sleep", duration_s=1800), TZ, "oz") == "sleep, 30 min"
