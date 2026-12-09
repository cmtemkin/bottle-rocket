"""The MCP tool functions, called directly against FakeService, plus one in-process server test."""

import asyncio
import csv
import io
import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fakes import ROBIN, FakeService

from nanit_logger import mcp_server, tools
from nanit_logger.config import load_config
from nanit_logger.errors import ApiError, AuthError, WriteRejected, WriteUnconfirmed
from nanit_logger.tools import ToolInputError
from nanit_logger.models import BottleFeed, DiaperChange, Entry, Nursing, Pumping
from nanit_logger.units import OZ_TO_ML

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 5, 18, 2, 30, tzinfo=TZ)
CONFIG = load_config({"NANIT_ENV_FILE": "/nonexistent", "NANIT_TZ": "America/New_York"})


def run(coro):
    return asyncio.run(coro)


def ago(**kw):
    return (NOW - timedelta(**kw)).astimezone(UTC)


def entry(uid, type_, when, **kw):
    return Entry(uid=uid, type=type_, time=when, baby_uid=ROBIN.uid, **kw)


def make(*entries, **kw):
    fake = FakeService(CONFIG, entries=list(entries), **kw)
    return fake, (lambda config: fake)


# --- log_bottle -------------------------------------------------------------------------------


def test_log_bottle_defaults_to_ounces_and_now():
    fake, factory = make()
    result = run(tools.log_bottle(CONFIG, factory, 3, now=NOW))
    assert result == {
        "ok": True,
        "message": "Logged a 3 oz bottle at 6:02 PM.",
        "entry_id": "fake-1",
        "dry_run": False,
    }
    [request] = fake.logged
    assert isinstance(request, BottleFeed)
    assert request.at == NOW
    assert request.amount_ml == pytest.approx(3 * OZ_TO_ML)
    assert request.unit == "oz" and request.milk is None and request.note is None


def test_log_bottle_ml_milk_and_at():
    fake, factory = make()
    result = run(
        tools.log_bottle(CONFIG, factory, 90, "ml", "formula", "10 minutes ago", now=NOW)
    )
    assert result["message"] == "Logged a 90 ml bottle of formula at 5:52 PM."
    [request] = fake.logged
    assert request.amount_ml == 90 and request.unit == "ml" and request.milk == "formula"
    assert request.at == NOW - timedelta(minutes=10)


def test_log_bottle_dry_run_and_test():
    fake, factory = make()
    dry = run(tools.log_bottle(CONFIG, factory, 3, dry_run=True, now=NOW))
    assert dry["dry_run"] is True and dry["entry_id"] is None
    assert dry["message"] == "Dry run: would log a 3 oz bottle at 6:02 PM."
    assert fake.logged == []
    run(tools.log_bottle(CONFIG, factory, 3, test=True, now=NOW))
    assert fake.logged[0].note == "TEST"


@pytest.mark.parametrize(
    ("kwargs", "text"),
    [
        ({"amount": 0}, "more than zero"),
        ({"amount": -2}, "more than zero"),
        ({"amount": float("nan")}, "must be a number"),
        ({"amount": float("inf")}, "must be a number"),
        ({"amount": True}, "must be a number"),
        ({"amount": "3"}, "must be a number"),
        ({"amount": 17}, "too large"),
        ({"amount": 501, "unit": "ml"}, "too large"),
        ({"amount": 3, "unit": "cups"}, "unit"),
        ({"amount": 3, "milk": "soda"}, "milk"),
        ({"amount": 3, "at": "tomorrow-ish"}, "couldn't read the time"),
        ({"amount": 3, "at": "11:59 pm"}, "future"),
        ({"amount": 3, "at": "9 days ago"}, "7 days"),
    ],
)
def test_log_bottle_rejects_bad_values(kwargs, text):
    fake, factory = make()
    with pytest.raises(ToolInputError, match=text):
        run(tools.log_bottle(CONFIG, factory, now=NOW, **kwargs))
    assert fake.logged == []


def test_bottle_limits_match_the_spoken_parser():
    fake, factory = make()
    run(tools.log_bottle(CONFIG, factory, 16, now=NOW))
    run(tools.log_bottle(CONFIG, factory, 500, "ml", now=NOW))
    assert len(fake.logged) == 2


@pytest.mark.parametrize(("amount", "unit"), [(0.001, "oz"), (0.4, "ml"), (0.01, "ml")])
def test_log_bottle_rejects_amounts_that_would_be_written_as_zero(amount, unit):
    fake, factory = make()
    with pytest.raises(ToolInputError, match="too small"):
        run(tools.log_bottle(CONFIG, factory, amount, unit, now=NOW))
    assert fake.logged == []


# --- log_nursing ------------------------------------------------------------------------------


def test_log_nursing_rejects_a_session_that_would_end_in_the_future():
    fake, factory = make()
    with pytest.raises(ToolInputError, match="end in the future"):
        run(tools.log_nursing(CONFIG, factory, "left", 15, at="10 minutes ago", now=NOW))
    assert fake.logged == []
    # ending exactly now (or within the small allowance) is fine
    run(tools.log_nursing(CONFIG, factory, "left", 10, at="10 minutes ago", now=NOW))
    assert len(fake.logged) == 1


def test_log_nursing_rejects_a_duration_under_a_second():
    fake, factory = make()
    with pytest.raises(ToolInputError, match="too short"):
        run(tools.log_nursing(CONFIG, factory, "left", 0.001, now=NOW))
    assert fake.logged == []



def test_nursing_single_side_duration_starts_that_long_ago():
    fake, factory = make()
    result = run(tools.log_nursing(CONFIG, factory, "left", 10, now=NOW))
    assert result["message"] == "Logged nursing, left side, 10 min, starting at 5:52 PM."
    [request] = fake.logged
    assert isinstance(request, Nursing)
    assert request.left_duration_s == 600 and request.right_duration_s is None
    assert request.side == "left"
    assert request.at == NOW - timedelta(minutes=10)


def test_nursing_both_with_one_duration_splits_evenly():
    fake, factory = make()
    run(tools.log_nursing(CONFIG, factory, "both", 20, now=NOW))
    [request] = fake.logged
    assert request.left_duration_s == 600 and request.right_duration_s == 600
    assert request.at == NOW - timedelta(minutes=20)


def test_nursing_separate_sides_start_is_now_minus_total():
    fake, factory = make()
    run(tools.log_nursing(CONFIG, factory, "both", left_minutes=10, right_minutes=5, now=NOW))
    [request] = fake.logged
    assert (request.left_duration_s, request.right_duration_s) == (600, 300)
    assert request.at == NOW - timedelta(minutes=15)


def test_nursing_with_at_that_is_the_start():
    fake, factory = make()
    run(tools.log_nursing(CONFIG, factory, "right", 10, at="4:30pm", now=NOW))
    [request] = fake.logged
    assert request.at == datetime(2026, 12, 5, 16, 30, tzinfo=TZ)
    assert request.right_duration_s == 600


def test_nursing_without_duration_is_logged_now():
    fake, factory = make()
    run(tools.log_nursing(CONFIG, factory, "both", now=NOW))
    [request] = fake.logged
    assert request.at == NOW
    assert request.left_duration_s is None and request.right_duration_s is None
    assert request.side == "both"


def test_nursing_side_specific_minutes():
    fake, factory = make()
    run(tools.log_nursing(CONFIG, factory, "left", left_minutes=7, now=NOW))
    assert fake.logged[0].left_duration_s == 420


def test_nursing_dry_run_and_test():
    fake, factory = make()
    dry = run(tools.log_nursing(CONFIG, factory, "left", 5, dry_run=True, now=NOW))
    assert dry["message"].startswith("Dry run: would log nursing")
    assert fake.logged == []
    run(tools.log_nursing(CONFIG, factory, "left", 5, test=True, now=NOW))
    assert fake.logged[0].note == "TEST"


@pytest.mark.parametrize(
    ("kwargs", "text"),
    [
        ({"side": "middle"}, "side must be"),
        ({"side": "left", "duration_minutes": 0}, "more than zero"),
        ({"side": "left", "duration_minutes": -5}, "more than zero"),
        ({"side": "left", "duration_minutes": 121}, "too large"),
        ({"side": "left", "left_minutes": 500}, "too large"),
        ({"side": "left", "duration_minutes": 5, "left_minutes": 5}, "not both"),
        ({"side": "both", "duration_minutes": 5, "right_minutes": 5}, "not both"),
        ({"side": "left", "right_minutes": 5}, "right_minutes was given"),
        ({"side": "right", "left_minutes": 5}, "left_minutes was given"),
        ({"side": "both", "left_minutes": 5}, "left_minutes and right_minutes together"),
        ({"side": "left", "duration_minutes": 5, "at": "in a bit"}, "couldn't read the time"),
    ],
)
def test_nursing_rejects_bad_values(kwargs, text):
    fake, factory = make()
    with pytest.raises(ToolInputError, match=text):
        run(tools.log_nursing(CONFIG, factory, now=NOW, **kwargs))
    assert fake.logged == []


# --- log_diaper -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kind", "sentence"),
    [
        ("wet", "a wet diaper"),
        ("dirty", "a dirty diaper"),
        ("both", "a wet and dirty diaper"),
    ],
)
def test_log_diaper(kind, sentence):
    fake, factory = make()
    result = run(tools.log_diaper(CONFIG, factory, kind, now=NOW))
    assert result["message"] == f"Logged {sentence} at 6:02 PM."
    [request] = fake.logged
    assert isinstance(request, DiaperChange) and request.kind == kind and request.at == NOW


def test_log_diaper_at_dry_run_test():
    fake, factory = make()
    result = run(tools.log_diaper(CONFIG, factory, "wet", "2 hours ago", True, now=NOW))
    assert result["message"] == "Dry run: would log a wet diaper at 4:02 PM."
    assert fake.logged == []
    run(tools.log_diaper(CONFIG, factory, "wet", test=True, now=NOW))
    assert fake.logged[0].note == "TEST"


def test_log_diaper_dry():
    fake, factory = make()
    result = run(tools.log_diaper(CONFIG, factory, "dry", now=NOW))
    assert fake.logged[0].kind == "dry"
    assert "dry diaper" in result["message"]


# --- notes --------------------------------------------------------------------------------


def test_a_note_goes_on_the_entry_and_test_still_tags_it():
    fake, factory = make()
    run(tools.log_diaper(CONFIG, factory, "wet", note=" blowout ", now=NOW))
    run(tools.log_bottle(CONFIG, factory, 2, note="spit up after", test=True, now=NOW))
    run(tools.log_nursing(CONFIG, factory, "left", 10, note="", now=NOW))
    assert [r.note for r in fake.logged] == ["blowout", "TEST: spit up after", None]
    with pytest.raises(ToolInputError, match="too long"):
        run(tools.log_diaper(CONFIG, factory, "wet", note="x" * 201, now=NOW))
    assert len(fake.logged) == 3


# --- log_pumping --------------------------------------------------------------------------


def test_log_pumping_with_duration_and_both_sides():
    fake, factory = make()
    result = run(tools.log_pumping(CONFIG, factory, 15, 2, 3, unit="ml", note="Colostrum", now=NOW))
    assert result["message"] == "Logged pumping, 15 min, left 2 ml, right 3 ml, starting at 5:47 PM."
    [request] = fake.logged
    assert isinstance(request, Pumping)
    assert (request.duration_s, request.left_amount_ml, request.right_amount_ml) == (900, 2, 3)
    assert request.at == NOW - timedelta(minutes=15) and request.note == "Colostrum"


def test_log_pumping_a_total_is_split_evenly():
    fake, factory = make()
    run(tools.log_pumping(CONFIG, factory, total_amount=1, now=NOW))
    [request] = fake.logged
    assert request.left_amount_ml == request.right_amount_ml == pytest.approx(OZ_TO_ML / 2)
    assert request.duration_s is None and request.at == NOW


@pytest.mark.parametrize(
    ("arguments", "message"),
    [
        ({"duration_minutes": 17}, "Logged pumping, 17 min, starting at 5:45 PM."),
        ({"left_amount": 1.5}, "Logged pumping, left 1.5 oz, at 6:02 PM."),
        ({"right_amount": 20, "unit": "ml", "at": "5:30pm"}, "Logged pumping, right 20 ml, at 5:30 PM."),
    ],
)
def test_log_pumping_one_part_is_enough(arguments, message):
    fake, factory = make()
    assert run(tools.log_pumping(CONFIG, factory, **arguments, now=NOW))["message"] == message
    assert len(fake.logged) == 1


@pytest.mark.parametrize(
    ("arguments", "match"),
    [
        ({}, "at least one"),
        ({"total_amount": 2, "left_amount": 1}, "either total_amount"),
        ({"left_amount": 0}, "more than zero"),
        ({"left_amount": 40}, "too large"),
        ({"duration_minutes": 500}, "too large"),
        ({"left_amount": 1, "unit": "cups"}, "unit must be"),
        ({"duration_minutes": 30, "at": "5 minutes ago"}, "end in the future"),
    ],
)
def test_log_pumping_rejects(arguments, match):
    fake, factory = make()
    with pytest.raises(ToolInputError, match=match):
        run(tools.log_pumping(CONFIG, factory, **arguments, now=NOW))
    assert fake.logged == []


def test_log_pumping_dry_run_writes_nothing():
    fake, factory = make()
    result = run(tools.log_pumping(CONFIG, factory, 15, dry_run=True, test=True, now=NOW))
    assert result["message"].startswith("Dry run: would log pumping, 15 min")
    assert fake.logged == []


def test_log_diaper_rejects_bad_kind_and_time():
    fake, factory = make()
    for kind in ("damp", "", None):
        with pytest.raises(ToolInputError, match="kind must be"):
            run(tools.log_diaper(CONFIG, factory, kind, now=NOW))
    with pytest.raises(ToolInputError):
        run(tools.log_diaper(CONFIG, factory, "wet", "next week", now=NOW))
    assert fake.logged == []


# --- reads ------------------------------------------------------------------------------------


def seeded():
    return make(
        entry("b1", "bottle_feed", ago(hours=1, minutes=10), feed_amount_ml=3 * OZ_TO_ML),
        entry("n1", "nursing", ago(hours=5), left_duration_s=600),
        entry("d1", "diaper_change", ago(minutes=25), change_type="mixed"),
        entry("old", "diaper_change", ago(hours=30), change_type="pee"),
        entry("s1", "sleep", ago(hours=3), duration_s=3600),
    )


def test_recent_logs_newest_first_with_fields():
    _, factory = seeded()
    result = run(tools.get_recent_logs(CONFIG, factory, now=NOW))
    assert result["ok"] is True and result["count"] == 4
    ids = [e["id"] for e in result["entries"]]
    assert ids == ["d1", "b1", "s1", "n1"]  # "old" is outside 24 hours
    first, second = result["entries"][:2]
    assert first == {
        "id": "d1",
        "type": "diaper",
        "description": "wet and dirty diaper",
        "time": "2026-12-05T17:37:30-05:00",
        "minutes_ago": 25,
    }
    assert second["type"] == "bottle" and second["description"] == "3 oz bottle"
    assert result["message"].startswith("4 entries in the last 24 hours. Latest: wet and dirty")
    json.dumps(result)  # plain, serialisable data


def test_recent_logs_hours_and_type_filters():
    _, factory = seeded()
    result = run(tools.get_recent_logs(CONFIG, factory, 2, now=NOW))
    assert [e["id"] for e in result["entries"]] == ["d1", "b1"]
    feeds = run(tools.get_recent_logs(CONFIG, factory, 48, "feed", now=NOW))
    assert [e["id"] for e in feeds["entries"]] == ["b1", "n1"]
    diapers = run(tools.get_recent_logs(CONFIG, factory, 48, "Diaper", now=NOW))
    assert [e["id"] for e in diapers["entries"]] == ["d1", "old"]
    sleep = run(tools.get_recent_logs(CONFIG, factory, 48, "sleep", now=NOW))
    assert [e["id"] for e in sleep["entries"]] == ["s1"]


def test_recent_logs_empty():
    _, factory = make()
    result = run(tools.get_recent_logs(CONFIG, factory, 6, "bottle", now=NOW))
    assert result["entries"] == [] and result["count"] == 0
    assert result["message"] == "No bottle entries in the last 6 hours."


def test_recent_logs_caps_the_list():
    many = [
        entry(f"e{i}", "diaper_change", ago(minutes=i + 1), change_type="pee") for i in range(250)
    ]
    _, factory = make(*many)
    result = run(tools.get_recent_logs(CONFIG, factory, 24, now=NOW))
    assert result["count"] == tools.MAX_ENTRIES == len(result["entries"])
    assert "Showing the newest 200" in result["message"]


@pytest.mark.parametrize("hours", [0, -1, float("nan"), 721, "24", None])
def test_recent_logs_rejects_bad_hours(hours):
    _, factory = make()
    with pytest.raises(ToolInputError):
        run(tools.get_recent_logs(CONFIG, factory, hours, now=NOW))


def test_recent_logs_rejects_unknown_type():
    _, factory = make()
    with pytest.raises(ToolInputError, match="entry_type must be one of"):
        run(tools.get_recent_logs(CONFIG, factory, 24, "nap", now=NOW))


def test_summary():
    _, factory = seeded()
    result = run(tools.get_summary(CONFIG, factory, now=NOW))
    assert result["ok"] is True
    assert result["message"].startswith("Last feed: 3 oz bottle at 4:52 PM, 1 hour 10 minutes ago.")
    assert (result["feeds_24h"], result["diapers_24h"]) == (2, 1)
    assert (result["wet_24h"], result["dirty_24h"]) == (1, 1)
    assert result["last_feed"]["id"] == "b1" and result["last_feed"]["minutes_ago"] == 70
    assert result["last_diaper"]["description"] == "wet and dirty diaper"
    json.dumps(result)


def test_summary_empty():
    _, factory = make()
    result = run(tools.get_summary(CONFIG, factory, now=NOW))
    assert result["last_feed"] is None and result["last_diaper"] is None


# --- export -----------------------------------------------------------------------------------


def export_service():
    return make(
        entry("b1", "bottle_feed", datetime(2026, 12, 3, 15, 0, tzinfo=UTC), feed_amount_ml=90.0),
        entry("d1", "diaper_change", datetime(2026, 12, 4, 12, 0, tzinfo=UTC), change_type="poo"),
        entry("late", "diaper_change", datetime(2026, 12, 5, 12, 0, tzinfo=UTC), change_type="pee"),
    )


def test_export_csv_is_the_default():
    _, factory = export_service()
    text = run(tools.export_logs(CONFIG, factory, "2026-12-03", "2026-12-04", now=NOW))
    rows = list(csv.DictReader(io.StringIO(text)))
    assert [r["uid"] for r in rows] == ["b1", "d1"]
    assert rows[0]["type"] == "bottle" and rows[1]["diaper"] == "dirty"


def test_export_json():
    _, factory = export_service()
    text = run(tools.export_logs(CONFIG, factory, "2026-12-03", "today", "json", now=NOW))
    items = json.loads(text)
    assert [i["uid"] for i in items] == ["b1", "d1", "late"]


def test_export_end_date_is_inclusive_to_the_last_second():
    _, factory = make(
        entry("x", "diaper_change", datetime(2026, 12, 5, 4, 59, tzinfo=UTC), change_type="pee")
    )  # 23:59 on Dec 4, New York time
    text = run(tools.export_logs(CONFIG, factory, "2026-12-04", "2026-12-04", now=NOW))
    assert "x" in text.splitlines()[1]


@pytest.mark.parametrize(
    ("args", "text"),
    [
        (("2026-12-04", "2026-12-03"), "before from_date"),
        (("2024-01-01", "2026-12-03"), "at a time"),
        (("soon", "2026-12-03"), "couldn't read the date"),
        (("2026-13-45", "2026-12-03"), "not a real date"),
        (("2026-12-01", "2026-12-03", "xml"), "format must be"),
    ],
)
def test_export_rejects_bad_input(args, text):
    _, factory = make()
    with pytest.raises(ToolInputError, match=text):
        run(tools.export_logs(CONFIG, factory, *args, now=NOW))


# --- delete -----------------------------------------------------------------------------------


def test_delete_and_delete_dry_run():
    fake, factory = seeded()
    dry = run(tools.delete_log(CONFIG, factory, "b1", True, now=NOW))
    assert dry["dry_run"] is True and dry["entry_id"] == "b1"
    assert dry["message"] == "Dry run: would delete entry b1 (3 oz bottle at 4:52 PM)."
    assert fake.deleted == []
    result = run(tools.delete_log(CONFIG, factory, " b1 ", now=NOW))
    assert result["message"] == "Deleted entry b1 (3 oz bottle at 4:52 PM)."
    assert fake.deleted == ["b1"]


def test_delete_dry_run_of_unknown_entry_says_so():
    fake, factory = make()
    result = run(tools.delete_log(CONFIG, factory, "nope", True, now=NOW))
    assert "no entry nope found" in result["message"]
    assert fake.deleted == []


@pytest.mark.parametrize("entry_id", ["", "   ", None])
def test_delete_needs_an_id(entry_id):
    fake, factory = make()
    with pytest.raises(ToolInputError, match="get_recent_logs"):
        run(tools.delete_log(CONFIG, factory, entry_id, now=NOW))
    assert fake.deleted == []


# --- error messages ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("error", "after", "expected"),
    [
        (AuthError("x"), "", "The Nanit session has expired. Sign in again: on this server's home page, or with nanit login on the Mac."),
        (ApiError("x"), tools.NOTHING_LOGGED, "Could not reach Nanit. Nothing was logged."),
        (ApiError("x"), "", "Could not reach Nanit."),
        (WriteUnconfirmed("x"), tools.NOTHING_LOGGED, "I could not confirm that with Nanit. Check the Nanit app before trying again."),
        (WriteUnconfirmed("x"), tools.NOTHING_DELETED, "I could not confirm that with Nanit. Check the Nanit app before trying again."),
        (
            WriteRejected("x", 422, "detail"),
            tools.NOTHING_LOGGED,
            "Nanit refused the entry. Nothing was logged. Trying again will not help.",
        ),
        (RuntimeError("x"), tools.NOTHING_LOGGED, "Something went wrong. Nothing was logged."),
        (RuntimeError("x"), tools.NOTHING_DELETED, "Something went wrong. Nothing was deleted."),
    ],
)
def test_explain_error(error, after, expected):
    assert tools.explain_error(error, after=after)[1] == expected


# --- the server object ------------------------------------------------------------------------

TOOL_NAMES = {
    "get_recent_logs",
    "get_summary",
    "export_logs",
    "log_bottle",
    "log_nursing",
    "log_diaper",
    "log_pumping",
    "log_sleep",
    "log_solids",
    "log_medication",
    "delete_log",
}


def test_server_lists_the_eleven_tools_with_descriptions():
    from mcp import Client

    fake, factory = make()
    server = mcp_server.build_server(CONFIG, factory)

    async def go():
        async with Client(server) as client:
            return (await client.list_tools()).tools

    listed = run(go())
    assert {t.name for t in listed} == TOOL_NAMES
    by_name = {t.name: t for t in listed}
    for tool in listed:
        assert tool.description and len(tool.description) > 40, tool.name
    for name in (
        "log_bottle", "log_nursing", "log_diaper", "log_pumping",
        "log_sleep", "log_solids", "log_medication",
    ):  # fmt: skip
        assert "real" in by_name[name].description and "dry_run" in by_name[name].description
        assert "Do not guess" in by_name[name].description
        assert "note" in by_name[name].input_schema["properties"], name
    assert "get_recent_logs" in by_name["delete_log"].description
    schema = by_name["log_bottle"].input_schema
    assert schema["required"] == ["amount"]
    assert schema["properties"]["unit"]["enum"] == ["oz", "ml"]
    assert by_name["log_nursing"].input_schema["required"] == ["side"]


def test_server_call_writes_and_reports_errors_as_tool_errors():
    from mcp import Client

    fake, factory = make()
    server = mcp_server.build_server(CONFIG, factory)

    async def go():
        async with Client(server) as client:
            ok = await client.call_tool("log_diaper", {"kind": "wet", "test": True})
            bad = await client.call_tool("log_bottle", {"amount": 0})
            fake.fail_with = ApiError("down")
            down = await client.call_tool("log_bottle", {"amount": 3})
            return ok, bad, down

    ok, bad, down = run(go())
    assert not ok.is_error
    assert len(fake.logged) == 1 and fake.logged[0].note == "TEST"
    assert bad.is_error and "more than zero" in bad.content[0].text
    assert down.is_error and down.content[0].text.endswith("Could not reach Nanit. Nothing was logged.")
    assert "Traceback" not in down.content[0].text


# --- log_sleep, log_solids, log_medication ------------------------------------------------


def test_log_sleep_starts_that_long_ago_or_at_the_given_time():
    from nanit_logger.models import Sleep

    fake, factory = make()
    result = run(tools.log_sleep(CONFIG, factory, 90, now=NOW))
    assert result["message"] == "Logged sleep, 1 hr 30 min, starting at 4:32 PM."
    run(tools.log_sleep(CONFIG, factory, 45, at="1:15pm", note="in the car", now=NOW))
    first, second = fake.logged
    assert isinstance(first, Sleep) and first.duration_s == 5400
    assert first.at == NOW - timedelta(minutes=90)
    assert (second.at.hour, second.at.minute, second.note) == (13, 15, "in the car")


@pytest.mark.parametrize(
    ("arguments", "match"),
    [
        ({"duration_minutes": 0}, "more than zero"),
        ({"duration_minutes": 0.5}, "too short"),
        ({"duration_minutes": 1500}, "too large"),
        ({"duration_minutes": 60, "at": "10 minutes ago"}, "FELL ASLEEP"),
    ],
)
def test_log_sleep_rejects(arguments, match):
    fake, factory = make()
    with pytest.raises(tools.ToolInputError, match=match):
        run(tools.log_sleep(CONFIG, factory, **arguments, now=NOW))
    assert fake.logged == []


def test_log_solids_with_and_without_a_food():
    from nanit_logger.models import Solids

    fake, factory = make()
    plain = run(tools.log_solids(CONFIG, factory, now=NOW))
    named = run(tools.log_solids(CONFIG, factory, "  half a   banana ", at="5:30pm", now=NOW))
    liked = run(tools.log_solids(CONFIG, factory, "peas", reaction="liked", now=NOW))
    assert plain["message"] == "Logged solids at 6:02 PM."
    assert named["message"] == "Logged solids: half a banana at 5:30 PM."
    assert liked["message"] == "Logged solids: peas (liked) at 6:02 PM."
    assert [type(r) for r in fake.logged] == [Solids, Solids, Solids]
    assert fake.logged[1].food == "half a banana" and fake.logged[2].reaction == "liked"
    with pytest.raises(tools.ToolInputError, match="too long"):
        run(tools.log_solids(CONFIG, factory, "x" * 101, now=NOW))
    with pytest.raises(tools.ToolInputError, match="reaction"):
        run(tools.log_solids(CONFIG, factory, "peas", reaction="meh", now=NOW))


def test_log_medication_by_name_with_a_dose():
    from nanit_logger.models import Medication

    fake, factory = make()
    result = run(tools.log_medication(CONFIG, factory, "tylenol", 2.5, "ml", now=NOW))
    assert result["message"] == "Logged Tylenol, 2.5 ml, at 6:02 PM."
    assert result["medication"] == "Tylenol"
    dry = run(tools.log_medication(CONFIG, factory, "Motrin", dry_run=True, test=True, now=NOW))
    assert dry["message"] == "Dry run: would log Motrin at 6:02 PM."
    [request] = fake.logged  # the dry run sent nothing
    assert isinstance(request, Medication)
    assert (request.medication_id, request.amount, request.unit) == ("tylenol", 2.5, "ml")


@pytest.mark.parametrize(
    ("said", "message"),
    [
        ("simethicone", "Logged Mylicon at 6:02 PM."),  # one match by active ingredient
        ("Vitamin D drops", "Logged Vitamin D drops at 6:02 PM."),  # exact beats the other D
        ("gripe  water", "Logged Gripe Water at 6:02 PM."),
        ("d-vi-sol", "Logged D-Vi-Sol at 6:02 PM."),
    ],
)
def test_log_medication_finds_the_one_it_means(said, message):
    fake, factory = make()
    assert run(tools.log_medication(CONFIG, factory, said, now=NOW))["message"] == message


@pytest.mark.parametrize(
    ("said", "names"),
    [
        ("ibuprofen", "Advil, Motrin"),
        ("acetaminophen", "Tylenol, Calpol"),
        ("vitamin d", "D-Vi-Sol, Vitamin D drops"),
    ],
)
def test_log_medication_asks_when_several_match(said, names):
    fake, factory = make()
    with pytest.raises(tools.ToolInputError, match=names) as info:
        run(tools.log_medication(CONFIG, factory, said, now=NOW))
    assert "Nothing was logged" in str(info.value) and "which one" in str(info.value)
    assert fake.logged == [] and fake.created_medications == []


def test_log_medication_unknown_name_needs_a_yes_before_a_custom_one():
    fake, factory = make()
    with pytest.raises(tools.ToolInputError, match="create_custom=true"):
        run(tools.log_medication(CONFIG, factory, "Iron syrup", now=NOW))
    assert fake.logged == [] and fake.created_medications == []

    dry = run(tools.log_medication(CONFIG, factory, "Iron syrup", create_custom=True, dry_run=True, now=NOW))
    assert dry["message"] == (
        "Dry run: would log Iron syrup at 6:02 PM. "
        "It would first add Iron syrup to Nanit as a custom medication."
    )
    assert fake.created_medications == []

    real = run(tools.log_medication(CONFIG, factory, "Iron syrup", 1, "ml", create_custom=True, now=NOW))
    assert real["message"] == (
        "Logged Iron syrup, 1 ml, at 6:02 PM. Added Iron syrup to Nanit as a custom medication."
    )
    assert fake.created_medications == ["Iron syrup"]
    again = run(tools.log_medication(CONFIG, factory, "iron syrup", create_custom=True, now=NOW))
    assert again["message"] == "Logged Iron syrup at 6:02 PM."  # found, not added twice
    assert fake.created_medications == ["Iron syrup"] and len(fake.logged) == 2


def test_create_custom_does_not_duplicate_a_listed_medication():
    fake, factory = make()
    run(tools.log_medication(CONFIG, factory, "Tylenol", create_custom=True, now=NOW))
    assert fake.created_medications == [] and fake.logged[0].medication_id == "tylenol"


@pytest.mark.parametrize(
    ("arguments", "match"),
    [
        ({"name": None}, "required"),
        ({"name": "   "}, "required"),
        ({"name": "?!"}, "name must be"),
        ({"name": 5}, "must be text"),
        ({"name": "x" * 41}, "too long"),
        ({"name": "Tylenol", "amount": 80, "unit": "mg"}, "not mg"),
        ({"name": "Tylenol", "amount": 2.5}, "unit of the amount"),
        ({"name": "Tylenol", "unit": "ml"}, "without an amount"),
        ({"name": "Tylenol", "amount": 0, "unit": "ml"}, "more than zero"),
        ({"name": "Tylenol", "amount": 5000, "unit": "ml"}, "too large"),
    ],
)
def test_log_medication_rejects(arguments, match):
    fake, factory = make()
    with pytest.raises(tools.ToolInputError, match=match):
        run(tools.log_medication(CONFIG, factory, **arguments, now=NOW))
    assert fake.logged == [] and fake.created_medications == []


@pytest.mark.parametrize(
    ("amount", "unit", "text"),
    [(1, "drops", "1 drop"), (2, "drops", "2 drops"), (1, "tablet", "1 tablet"),
     (2, "tablet", "2 tablets"), (0.5, "tsp", "0.5 tsp"), (2, "spray", "2 sprays")],
)  # fmt: skip
def test_doses_read_naturally(amount, unit, text):
    fake, factory = make()
    result = run(tools.log_medication(CONFIG, factory, "Tylenol", amount, unit, now=NOW))
    assert result["message"] == f"Logged Tylenol, {text}, at 6:02 PM."


def test_an_unknown_medication_id_is_explained():
    from nanit_logger.errors import UnknownMedication

    error = UnknownMedication("no", 422, '{"message":{"error":"unknown medication_id [x]"}}')
    status, text = tools.explain_error(error, after=tools.NOTHING_LOGGED)
    assert (status, text) == (
        422, "Nanit does not know that medication. Nothing was logged. Trying again will not help."
    )  # fmt: skip
