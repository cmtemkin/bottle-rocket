"""The shortcut builder (shortcuts/make_shortcuts.py): what each shortcut would send."""

import importlib.util
import plistlib
from pathlib import Path

import pytest

from nanit_logger.parser import parse_command

spec = importlib.util.spec_from_file_location(
    "make_shortcuts", Path(__file__).parent.parent / "shortcuts" / "make_shortcuts.py"
)
make_shortcuts = importlib.util.module_from_spec(spec)
spec.loader.exec_module(make_shortcuts)

BASE = "https://example.test"
TOKEN = "correct-horse-battery-staple"
OBJECT = make_shortcuts.OBJECT


def build(name, dry_run=False):
    colour, builder = make_shortcuts.SHORTCUTS[name]
    data = make_shortcuts.shortcut_file(colour, builder(BASE, TOKEN, dry_run))
    return plistlib.loads(data)["WFWorkflowActions"]


def by_kind(actions, kind):
    wanted = f"is.workflow.actions.{kind}"
    return [a["WFWorkflowActionParameters"] for a in actions if a["WFWorkflowActionIdentifier"] == wanted]


def items(field):
    return {
        item["WFKey"]["Value"]["string"]: item["WFValue"]
        for item in field["Value"]["WFDictionaryFieldValueItems"]
    }


@pytest.mark.parametrize("name", list(make_shortcuts.SHORTCUTS))
def test_every_shortcut_calls_the_server_once_with_the_token_and_shows_the_message(name):
    actions = build(name)
    (call,) = by_kind(actions, "downloadurl")
    assert call["WFURL"].startswith(BASE + "/")
    headers = items(call["WFHTTPHeaders"])
    assert headers["Authorization"]["Value"]["string"] == f"Bearer {TOKEN}"
    assert str(actions).count(TOKEN) == 1

    (picked,) = by_kind(actions, "getvalueforkey")
    assert picked["WFDictionaryKey"] == "message"
    assert picked["WFInput"]["Value"]["OutputUUID"] == call["UUID"]
    (shown,) = by_kind(actions, "showresult")
    (reference,) = shown["Text"]["Value"]["attachmentsByRange"].values()
    assert reference["OutputUUID"] == picked["UUID"]


@pytest.mark.parametrize(
    "name, words",
    [
        ("Wet Diaper", "wet diaper"),
        ("Dirty Diaper", "dirty diaper"),
        ("Wet and Dirty Diaper", "wet and dirty diaper"),
        ("Dry Diaper", "dry diaper"),
    ],
)
def test_one_tap_shortcuts_send_fixed_words(name, words):
    (call,) = by_kind(build(name), "downloadurl")
    assert call["WFURL"] == BASE + "/log"
    assert call["WFHTTPMethod"] == "POST" and call["WFHTTPBodyType"] == "JSON"
    body = items(call["WFJSONValues"])
    assert list(body) == ["text"]
    assert body["text"]["Value"] == {"string": words}


def test_bottle_asks_for_the_amount_and_sends_it_after_the_word_bottle():
    actions = build("Log Bottle")
    (asked,) = by_kind(actions, "ask")
    (call,) = by_kind(actions, "downloadurl")
    said = items(call["WFJSONValues"])["text"]["Value"]
    assert said["string"] == f"bottle {OBJECT}"
    assert said["attachmentsByRange"]["{7, 1}"]["OutputUUID"] == asked["UUID"]


def test_nursing_asks_side_then_minutes():
    actions = build("Log Nursing")
    (sides,) = by_kind(actions, "list")
    assert sides["WFItems"] == ["Left", "Right", "Both"]
    (chosen,) = by_kind(actions, "choosefromlist")
    assert chosen["WFInput"]["Value"]["OutputUUID"] == sides["UUID"]
    (minutes,) = by_kind(actions, "ask")
    assert minutes["WFInputType"] == "Number"
    (call,) = by_kind(actions, "downloadurl")
    said = items(call["WFJSONValues"])["text"]["Value"]
    assert said["string"] == f"nursed {OBJECT} {OBJECT} minutes"
    references = said["attachmentsByRange"]
    assert references["{7, 1}"]["OutputUUID"] == chosen["UUID"]
    assert references["{9, 1}"]["OutputUUID"] == minutes["UUID"]


def test_dictation_shortcut_sends_what_was_heard():
    actions = build("Log Robin")
    (heard,) = by_kind(actions, "dictatetext")
    (call,) = by_kind(actions, "downloadurl")
    said = items(call["WFJSONValues"])["text"]["Value"]
    assert said["string"] == OBJECT
    assert said["attachmentsByRange"]["{0, 1}"]["OutputUUID"] == heard["UUID"]


def test_summary_is_a_plain_get():
    (call,) = by_kind(build("Robin Summary"), "downloadurl")
    assert call["WFURL"] == BASE + "/summary"
    assert "WFHTTPMethod" not in call and "WFJSONValues" not in call


def test_dry_run_copies_add_the_flag():
    (call,) = by_kind(build("Wet Diaper", dry_run=True), "downloadurl")
    body = items(call["WFJSONValues"])
    assert body["dry_run"]["Value"] is True
    (real,) = by_kind(build("Wet Diaper"), "downloadurl")
    assert "dry_run" not in items(real["WFJSONValues"])


@pytest.mark.parametrize(
    "said",
    [
        "wet diaper", "dirty diaper", "wet and dirty diaper", "dry diaper",
        "bottle 30 ml", "bottle 1 ounce", "bottle 2.5 oz",
        "nursed Left 10 minutes", "nursed Right 7 minutes", "nursed Both 20 minutes",
    ],
)  # fmt: skip
def test_the_server_understands_what_the_shortcuts_send(said):
    from datetime import datetime
    from zoneinfo import ZoneInfo

    tz = ZoneInfo("America/New_York")
    parse_command(said, datetime(2026, 12, 7, 12, 0, tzinfo=tz), tz)


# --- the shortcuts anyone can add (no address, no token inside) ---------------------------


@pytest.mark.parametrize("name", list(make_shortcuts.SHAREABLE))
def test_shareable_shortcuts_ask_for_the_address_and_token_and_hold_neither(name):
    colour, builder = make_shortcuts.SHAREABLE[name]
    plist = plistlib.loads(make_shortcuts.shareable_file(colour, builder))
    actions = plist["WFWorkflowActions"]

    # the two answers live in the first two actions, and the questions point at them
    first, second = actions[0], actions[1]
    assert first["WFWorkflowActionIdentifier"] == "is.workflow.actions.gettext"
    assert second["WFWorkflowActionIdentifier"] == "is.workflow.actions.gettext"
    questions = plist["WFWorkflowImportQuestions"]
    assert [q["ActionIndex"] for q in questions] == [0, 1]
    assert all(q["ParameterKey"] == "WFTextActionText" and q["Category"] == "Parameter" for q in questions)
    assert "address" in questions[0]["Text"] and "token" in questions[1]["Text"]

    # the call is built from those two actions, with no address or token written in
    (call,) = by_kind(actions, "downloadurl")
    url = call["WFURL"]["Value"]
    assert url["string"] in (OBJECT + "/log", OBJECT + "/summary")
    (base_ref,) = url["attachmentsByRange"].values()
    assert base_ref["OutputUUID"] == first["WFWorkflowActionParameters"]["UUID"]
    header = items(call["WFHTTPHeaders"])["Authorization"]["Value"]
    assert header["string"] == "Bearer " + OBJECT
    (token_ref,) = header["attachmentsByRange"].values()
    assert token_ref["OutputUUID"] == second["WFWorkflowActionParameters"]["UUID"]
    assert "vercel.app" not in str(plist) and TOKEN not in str(plist)


def test_shareable_log_shortcut_sends_what_was_dictated():
    colour, builder = make_shortcuts.SHAREABLE["Log Baby"]
    actions = plistlib.loads(make_shortcuts.shareable_file(colour, builder))["WFWorkflowActions"]
    (heard,) = by_kind(actions, "dictatetext")
    (call,) = by_kind(actions, "downloadurl")
    said = items(call["WFJSONValues"])["text"]["Value"]
    (reference,) = said["attachmentsByRange"].values()
    assert reference["OutputUUID"] == heard["UUID"]
    assert "dry_run" not in items(call["WFJSONValues"])
