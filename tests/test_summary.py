import asyncio
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from fakes import ROBIN, FakeService

from nanit_logger.config import load_config
from nanit_logger.models import Entry
from nanit_logger.summary import build_summary, get_summary
from nanit_logger.units import OZ_TO_ML

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 5, 18, 2, tzinfo=TZ)


def ago(**kw):
    return (NOW - timedelta(**kw)).astimezone(UTC)


def make(uid, type_, when, **kw):
    return Entry(uid=uid, type=type_, time=when, baby_uid=ROBIN.uid, **kw)


def bottle(uid, when, oz=3.0, **kw):
    return make(uid, "bottle_feed", when, feed_amount_ml=oz * OZ_TO_ML, **kw)


def diaper(uid, when, kind):
    return make(uid, "diaper_change", when, change_type=kind)


def test_brief_example_text_and_counts():
    entries = [
        bottle("f1", ago(hours=1, minutes=10)),
        make("n1", "nursing", ago(hours=5), left_duration_s=600),
        bottle("f2", ago(hours=9)),
        make("n2", "nursing", ago(hours=12), right_duration_s=300),
        bottle("f3", ago(hours=14)),
        bottle("f4", ago(hours=16)),
        bottle("f5", ago(hours=18)),
        bottle("f6", ago(hours=20)),
        diaper("d1", ago(hours=2, minutes=32), "pee"),
        diaper("d2", ago(hours=6), "pee"),
        diaper("d3", ago(hours=8), "poo"),
        diaper("d4", ago(hours=10), "mixed"),
        diaper("d5", ago(hours=15), "pee"),
        diaper("d6", ago(hours=19), "poo"),
    ]
    s = build_summary(entries, NOW, TZ, "oz")
    assert s.text == (
        "Last feed: 3 oz bottle at 4:52 PM, 1 hour 10 minutes ago. "
        "Last diaper: wet diaper at 3:30 PM, 2 hours 32 minutes ago. "
        "In the last 24 hours: 8 feeds, 6 diapers, 4 wet and 3 dirty."
    )
    assert (s.feeds_24h, s.diapers_24h, s.wet_24h, s.dirty_24h) == (8, 6, 4, 3)
    assert s.bottle_ml_24h == 6 * 3 * OZ_TO_ML
    assert s.last_feed.uid == "f1"
    assert s.last_diaper.uid == "d1"


def test_mixed_diaper_counts_as_both_wet_and_dirty():
    s = build_summary([diaper("d", ago(minutes=5), "mixed")], NOW, TZ, "oz")
    assert (s.wet_24h, s.dirty_24h, s.diapers_24h) == (1, 1, 1)


def test_dry_diaper_counts_as_a_diaper_only():
    s = build_summary([diaper("d", ago(minutes=5), "dry")], NOW, TZ, "oz")
    assert (s.wet_24h, s.dirty_24h, s.diapers_24h) == (0, 0, 1)


def test_nursing_is_a_feed_but_adds_no_bottle_volume():
    s = build_summary([make("n", "nursing", ago(minutes=30), left_duration_s=600)], NOW, TZ, "oz")
    assert (s.feeds_24h, s.bottle_ml_24h) == (1, 0)
    assert s.last_feed.uid == "n"
    assert s.text.startswith("Last feed: nursing, left 10 min at 5:32 PM, 30 minutes ago.")


def test_24h_window_ends_at_now_and_today_starts_at_local_midnight():
    entries = [
        bottle("old", ago(hours=24, minutes=1)),  # outside 24h
        bottle("yesterday", NOW.replace(hour=23, minute=0).astimezone(UTC) - timedelta(days=1)),
        bottle("midnight", NOW.replace(hour=0, minute=0).astimezone(UTC)),
        bottle("today", NOW.replace(hour=7, minute=0).astimezone(UTC)),
    ]
    s = build_summary(entries, NOW, TZ, "oz")
    assert s.feeds_24h == 3  # yesterday 11 PM, midnight, today
    assert s.feeds_today == 2  # midnight, today


def test_today_uses_local_midnight_not_utc_midnight():
    # 9 PM local on Dec 4 is 02:00 UTC on Dec 5: after UTC midnight but not "today" locally.
    entries = [bottle("late", datetime(2026, 12, 4, 21, 0, tzinfo=TZ).astimezone(UTC))]
    s = build_summary(entries, NOW, TZ, "oz")
    assert (s.feeds_today, s.feeds_24h) == (0, 1)


def test_entries_after_now_are_ignored():
    entries = [bottle("future", NOW.astimezone(UTC) + timedelta(minutes=5)), bottle("past", ago(hours=1))]
    s = build_summary(entries, NOW, TZ, "oz")
    assert s.feeds_24h == 1
    assert s.last_feed.uid == "past"


def test_today_counts_for_diapers():
    entries = [
        diaper("a", NOW.replace(hour=1).astimezone(UTC), "pee"),
        diaper("b", NOW.replace(hour=2).astimezone(UTC), "poo"),
        diaper("c", NOW.replace(hour=3).astimezone(UTC), "mixed"),
        diaper("d", ago(hours=30), "pee"),
    ]
    s = build_summary(entries, NOW, TZ, "oz")
    assert (s.diapers_today, s.wet_today, s.dirty_today) == (3, 2, 2)


def test_empty():
    s = build_summary([], NOW, TZ, "oz")
    assert s.last_feed is None and s.last_diaper is None
    assert s.text == (
        "No feeds logged in the last 7 days. No diapers logged in the last 7 days. "
        "Nothing logged in the last 24 hours."
    )
    assert (s.feeds_24h, s.diapers_24h, s.feeds_today) == (0, 0, 0)


def test_old_last_feed_is_named_with_its_day():
    s = build_summary([bottle("f", ago(days=3, hours=2))], NOW, TZ, "oz")
    assert s.text.startswith("Last feed: 3 oz bottle at 4:02 PM on Wednesday, 3 days ago.")
    assert "No diapers logged in the last 7 days." in s.text
    assert "Nothing logged in the last 24 hours." in s.text


def test_singular_wording():
    entries = [bottle("f", ago(minutes=5)), diaper("d", ago(minutes=3), "pee")]
    s = build_summary(entries, NOW, TZ, "oz")
    assert s.text.endswith("In the last 24 hours: 1 feed, 1 diaper, 1 wet and 0 dirty.")


def test_units_setting_changes_the_amounts_read_aloud():
    s = build_summary([bottle("f", ago(minutes=5))], NOW, TZ, "ml")
    assert s.text.startswith("Last feed: 89 ml bottle")


def test_unsorted_input_is_fine():
    entries = [bottle("older", ago(hours=3)), bottle("newest", ago(minutes=5)), bottle("mid", ago(hours=1))]
    assert build_summary(entries, NOW, TZ, "oz").last_feed.uid == "newest"


# --- get_summary ------------------------------------------------------------------------


def config(units="oz"):
    return load_config({"NANIT_ENV_FILE": "/nonexistent", "NANIT_UNITS": units})


def test_get_summary_reads_the_last_seven_days_from_the_service():
    entries = [
        bottle("recent", ago(hours=1)),
        bottle("week_old", ago(days=6, hours=23)),
        bottle("too_old", ago(days=8)),
    ]
    service = FakeService(entries=entries)
    s = asyncio.run(get_summary(service, config(), NOW))
    assert s.last_feed.uid == "recent"
    assert s.feeds_24h == 1


def test_get_summary_uses_config_units_and_tz():
    service = FakeService(entries=[bottle("f", ago(minutes=5))])
    s = asyncio.run(get_summary(service, config("ml"), NOW))
    assert "89 ml bottle" in s.text
    assert "5:57 PM" in s.text  # America/New_York is the default zone


def test_get_summary_defaults_now_to_the_current_time():
    just_now = datetime.now(UTC) - timedelta(minutes=2)
    service = FakeService(entries=[bottle("f", just_now)])
    s = asyncio.run(get_summary(service, config()))
    assert s.last_feed.uid == "f"
    assert "1 feed, 0 diapers." in s.text


def test_24h_window_is_elapsed_time_on_dst_days():
    # 2026-11-01 (25 hours long): now is 10:00 EST, 24 elapsed hours back is 09:00 EDT the day
    # before... wall-clock arithmetic would have said 10:00 on Oct 31 (25 elapsed hours).
    now = datetime(2026, 11, 1, 10, 0, tzinfo=TZ)
    just_in = (now.astimezone(UTC) - timedelta(hours=23, minutes=59))
    just_out = (now.astimezone(UTC) - timedelta(hours=24, minutes=1))
    s = build_summary([bottle("in", just_in), bottle("out", just_out)], now, TZ, "oz")
    assert s.feeds_24h == 1
    # 2026-03-08 (23 hours long): wall-clock arithmetic would reach back 23 elapsed hours only.
    now = datetime(2026, 3, 8, 10, 0, tzinfo=TZ)
    entry = bottle("x", now.astimezone(UTC) - timedelta(hours=23, minutes=30))
    assert build_summary([entry], now, TZ, "oz").feeds_24h == 1
