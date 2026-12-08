from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nanit_logger.timeparse import _check_range, parse_date_bound, parse_since, parse_when

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 5, 16, 52, tzinfo=TZ)


def at(hour, minute, day=5):
    return datetime(2026, 12, day, hour, minute, tzinfo=TZ)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("now", NOW),
        ("10 min ago", NOW - timedelta(minutes=10)),
        ("10 minutes ago", NOW - timedelta(minutes=10)),
        ("2h ago", NOW - timedelta(hours=2)),
        ("2 hours ago", NOW - timedelta(hours=2)),
        ("an hour ago", NOW - timedelta(hours=1)),
        ("half an hour ago", NOW - timedelta(minutes=30)),
        ("1h30m ago", NOW - timedelta(minutes=90)),
        ("an hour and a half ago", NOW - timedelta(minutes=90)),
        ("two hours ago", NOW - timedelta(hours=2)),
        ("4:52pm", at(16, 52)),
        ("4:52 PM", at(16, 52)),
        ("at 4:30 pm", at(16, 30)),
        ("16:52", at(16, 52)),
        ("4pm", at(16, 0)),
        ("12am", at(0, 0)),
        ("12:15 am", at(0, 15)),
        ("12 pm", at(12, 0)),
        ("2026-12-05T15:00:00", at(15, 0)),
        ("2026-12-05 15:00", at(15, 0)),
        ("2026-12-05T20:00:00+00:00", at(15, 0)),
        ("2026-12-05T21:51:00Z", datetime(2026, 12, 5, 21, 51, tzinfo=UTC)),
    ],
)
def test_parse_when(text, expected):
    got = parse_when(text, NOW, TZ)
    assert got == expected
    assert got.tzinfo is not None


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("5:30 pm", "future"),
        ("17:00", "future"),
        ("2026-12-05T18:00:00", "future"),
        ("4:55 pm", "future"),
        ("8 days ago", "7 days"),
        ("2026-11-20T10:00:00", "7 days"),
        ("sometime", "Try: '10 minutes ago' or '4:52 pm'"),
        ("", "Try:"),
        ("25:00", "not a real time"),
        ("13pm", "not a real time"),
        ("4:75 pm", "not a real time"),
        ("2026-12-05", "Try:"),
        ("4", "Try:"),
    ],
)
def test_parse_when_rejects(text, fragment):
    with pytest.raises(ValueError, match=fragment):
        parse_when(text, NOW, TZ)


def test_clock_time_within_two_minutes_of_future_is_clamped_to_now():
    assert parse_when("4:53 pm", NOW, TZ) == NOW


def test_exactly_seven_days_is_allowed():
    assert parse_when("7 days ago", NOW, TZ) == NOW - timedelta(days=7)


# --- daylight saving: clocks went forward on 2026-03-08 and back on 2026-11-01 -----------


def test_relative_time_across_spring_forward_is_elapsed_time():
    now = datetime(2026, 3, 8, 3, 30, tzinfo=TZ)  # 07:30 UTC, 30 minutes after the jump
    got = parse_when("1 hour ago", now, TZ)
    assert got.astimezone(UTC) == datetime(2026, 3, 8, 6, 30, tzinfo=UTC)
    assert got.hour == 1 and got.minute == 30  # 1:30 AM EST, not 2:30 AM which never existed


def test_clock_time_that_does_not_exist_is_rejected():
    now = datetime(2026, 3, 8, 3, 30, tzinfo=TZ)
    with pytest.raises(ValueError, match="does not exist"):
        parse_when("2:30 am", now, TZ)


def test_clock_time_after_spring_forward_uses_new_offset():
    now = datetime(2026, 3, 8, 10, 0, tzinfo=TZ)
    got = parse_when("9:00 am", now, TZ)
    assert got.utcoffset() == timedelta(hours=-4)


def test_relative_time_across_fall_back_is_elapsed_time():
    now = datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=TZ)  # second 1:30, EST
    got = parse_when("1 hour ago", now, TZ)
    assert got.astimezone(UTC) == now.astimezone(UTC) - timedelta(hours=1)
    assert got.utcoffset() == timedelta(hours=-4)  # the earlier, EDT 1:30


def test_clock_time_in_the_repeated_hour_is_refused():
    now = datetime(2026, 11, 1, 1, 45, fold=1, tzinfo=TZ)  # second pass, EST
    with pytest.raises(ValueError, match="happens twice tonight.*15 minutes ago"):
        parse_when("1:30 am", now, TZ)
    with pytest.raises(ValueError, match="happens twice"):
        parse_when("2026-11-01T01:30:00", now, TZ)


def test_clock_time_outside_the_repeated_hour_is_fine_on_fall_back_day():
    now = datetime(2026, 11, 1, 1, 45, fold=1, tzinfo=TZ)
    got = parse_when("12:30 am", now, TZ)
    assert got.astimezone(UTC) == datetime(2026, 11, 1, 4, 30, tzinfo=UTC)  # EDT


def test_range_check_uses_real_instants_not_wall_clocks():
    # Same tzinfo on both sides used to compare wall clocks and ignore the offset.
    now = datetime(2026, 11, 1, 1, 45, fold=1, tzinfo=TZ)  # 06:45 UTC
    earlier = datetime(2026, 11, 1, 1, 50, fold=0, tzinfo=TZ)  # 05:50 UTC, 55 minutes ago
    assert _check_range(earlier, now, TZ) == earlier
    # Wall clock says 6 days 23 h 40 m apart; real elapsed time is 7 days and 40 minutes.
    now = datetime(2026, 11, 8, 0, 10, tzinfo=TZ)
    with pytest.raises(ValueError, match="7 days"):
        parse_when("2026-11-01T00:30:00", now, TZ)


def test_yesterday_with_a_clock_time():
    assert parse_when("yesterday at 4:30 pm", NOW, TZ) == at(16, 30, day=4)
    assert parse_when("4:30 pm yesterday", NOW, TZ) == at(16, 30, day=4)
    assert parse_when("last night at 11:45 pm", NOW, TZ) == at(23, 45, day=4)
    assert parse_when("yesterday 16:30", NOW, TZ) == at(16, 30, day=4)


@pytest.mark.parametrize("text", ["yesterday", "last night", "last night at 1 am", "yesterday 10 min ago"])
def test_yesterday_needs_a_clock_time(text):
    with pytest.raises(ValueError):
        parse_when(text, NOW, TZ)


def test_future_clock_time_suggests_yesterday():
    now = datetime(2026, 12, 5, 0, 30, tzinfo=TZ)
    with pytest.raises(ValueError, match=r"\(11:45 PM\) is in the future.*say yesterday at 11:45 pm"):
        parse_when("11:45 pm", now, TZ)


def test_yesterday_across_fall_back_day_uses_that_days_offset():
    now = datetime(2026, 11, 2, 0, 30, tzinfo=TZ)
    got = parse_when("yesterday at 11 pm", now, TZ)
    assert got.astimezone(UTC) == datetime(2026, 11, 2, 4, 0, tzinfo=UTC)  # 11 PM EST = 04:00 UTC


# --- parse_since / parse_date_bound -----------------------------------------------------


@pytest.mark.parametrize(
    "text, expected",
    [
        ("24h", NOW - timedelta(hours=24)),
        ("90m", NOW - timedelta(minutes=90)),
        ("7d", NOW - timedelta(days=7)),
        ("2w", NOW - timedelta(days=14)),
        ("24 hours", NOW - timedelta(hours=24)),
        ("2026-12-01", at(0, 0, day=1)),
        ("today", at(0, 0)),
        ("yesterday", at(0, 0, day=4)),
        ("2026-12-01T08:30:00", at(8, 30, day=1)),
    ],
)
def test_parse_since(text, expected):
    assert parse_since(text, NOW, TZ) == expected


@pytest.mark.parametrize("text", ["", "soon", "5", "last week"])
def test_parse_since_rejects(text):
    with pytest.raises(ValueError, match="Try: 24h, 7d"):
        parse_since(text, NOW, TZ)


def test_since_across_dst_uses_elapsed_time():
    now = datetime(2026, 3, 9, 12, 0, tzinfo=TZ)
    assert parse_since("24h", now, TZ).astimezone(UTC) == now.astimezone(UTC) - timedelta(hours=24)


@pytest.mark.parametrize(
    "text, end, expected",
    [
        ("2026-12-05", False, datetime(2026, 12, 5, 0, 0, tzinfo=TZ)),
        ("2026-12-05", True, datetime(2026, 12, 5, 23, 59, 59, tzinfo=TZ)),
        ("2026-12-05T10:15:00", True, datetime(2026, 12, 5, 10, 15, tzinfo=TZ)),
        ("2026-12-05T10:15:00+00:00", False, datetime(2026, 12, 5, 10, 15, tzinfo=UTC)),
        ("today", False, datetime(2026, 12, 5, 0, 0, tzinfo=TZ)),
        ("today", True, datetime(2026, 12, 5, 23, 59, 59, tzinfo=TZ)),
        ("yesterday", False, datetime(2026, 12, 4, 0, 0, tzinfo=TZ)),
        ("Yesterday", True, datetime(2026, 12, 4, 23, 59, 59, tzinfo=TZ)),
    ],
)
def test_parse_date_bound(text, end, expected):
    got = parse_date_bound(text, TZ, end=end, now=NOW)
    assert got == expected
    assert got.tzinfo is not None


def test_date_bound_on_dst_day_is_local_midnight():
    got = parse_date_bound("2026-03-08", TZ)
    assert got.astimezone(UTC) == datetime(2026, 3, 8, 5, 0, tzinfo=UTC)  # EST at midnight
    end = parse_date_bound("2026-03-08", TZ, end=True)
    assert end.astimezone(UTC) == datetime(2026, 3, 9, 3, 59, 59, tzinfo=UTC)  # already EDT


def test_today_needs_now():
    with pytest.raises(ValueError, match="current time"):
        parse_date_bound("today", TZ)


@pytest.mark.parametrize("text", ["2026-13-40", "next tuesday", ""])
def test_date_bound_rejects(text):
    with pytest.raises(ValueError):
        parse_date_bound(text, TZ, now=NOW)
