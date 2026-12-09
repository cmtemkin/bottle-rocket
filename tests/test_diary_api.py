"""The write requests in diary_api.py: exact wire bodies and status handling.

These tests pin down what we send and how we react to each status. What real Nanit accepted
is recorded in the docstring of diary_api.py; the fake server and the stub API here only
prove our code path.
"""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import pytest

from nanit_logger import diary_api
from nanit_logger.errors import ApiError, AuthError, WriteRejected, WriteUnconfirmed
from nanit_logger.models import BottleFeed, DiaperChange, Nursing, Pumping, WireRequest

AT = datetime(2026, 12, 5, 14, 30, 15, 900_000, tzinfo=UTC)
T = int(AT.timestamp())
PATH = "/babies/b1/diary/logs"


def body(request):
    wire = diary_api.build_create("b1", request)
    assert (wire.method, wire.path) == ("POST", PATH)
    return wire.json


def test_bottle_from_ounces_is_rounded_to_a_tenth():
    assert body(BottleFeed(at=AT, amount_ml=4 * 29.5735)) == {
        "type": "bottle_feed",
        "time": T,
        "feed_amount": 118.3,
        "comment": "",
    }


def test_bottle_whole_ml_is_still_a_float():
    # Real Nanit refused "feed_amount": 35 (HTTP 422, its spec wants a float) on 2026-12-08.
    wire = diary_api.build_create("b1", BottleFeed(at=AT, amount_ml=35, unit="ml"))
    assert isinstance(wire.json["feed_amount"], float)
    assert '"feed_amount": 35.0' in json.dumps(wire.json)


def test_bottle_milk_goes_into_the_comment():
    assert body(BottleFeed(at=AT, amount_ml=90, milk="formula"))["comment"] == "formula"
    with_note = body(BottleFeed(at=AT, amount_ml=90, milk="formula", note="TEST"))
    assert with_note["comment"] == "formula; TEST"
    assert body(BottleFeed(at=AT, amount_ml=90, milk="breastmilk"))["comment"] == "breast milk"
    assert "milk" not in with_note and len(with_note) == 4


@pytest.mark.parametrize(
    "request_",
    [
        BottleFeed(at=AT, amount_ml=60),
        DiaperChange(at=AT, kind="dry"),
        Nursing(at=AT, left_duration_s=330, right_duration_s=330),
    ],
)
def test_every_entry_carries_a_comment_even_without_a_note(request_):
    # Real Nanit refused a nursing entry with no "comment" key (HTTP 422, 2026-12-08).
    assert body(request_)["comment"] == ""


def test_bottle_with_test_note():
    assert body(BottleFeed(at=AT, amount_ml=60, note="TEST")) == {
        "type": "bottle_feed",
        "time": T,
        "feed_amount": 60,
        "comment": "TEST",
    }


@pytest.mark.parametrize(
    ("kind", "nanit"), [("wet", "pee"), ("dirty", "poo"), ("both", "mixed"), ("dry", "dry")]
)
def test_diaper_kinds(kind, nanit):
    assert body(DiaperChange(at=AT, kind=kind)) == {
        "type": "diaper_change",
        "time": T,
        "change_type": nanit,
        "comment": "",
    }


def test_nursing_left_only():
    assert body(Nursing(at=AT, left_duration_s=600.4, side="left")) == {
        "type": "nursing",
        "time": T,
        "left_duration": 600,
        "right_duration": 0,
        "comment": "",
    }


def test_nursing_both_sides_with_note():
    assert body(Nursing(at=AT, left_duration_s=300, right_duration_s=420, note="TEST")) == {
        "type": "nursing",
        "time": T,
        "left_duration": 300,
        "right_duration": 420,
        "comment": "TEST",
    }


def test_nursing_without_durations():
    assert body(Nursing(at=AT)) == {
        "type": "nursing",
        "time": T,
        "left_duration": 0,
        "right_duration": 0,
        "comment": "",
    }


@pytest.mark.parametrize(
    ("request_", "fields"),
    [
        (Pumping(at=AT, duration_s=900.2), {"duration": 900}),
        (
            Pumping(at=AT, duration_s=900, left_amount_ml=2, right_amount_ml=3.04),
            {"duration": 900, "left_amount": 2, "right_amount": 3},
        ),
        (Pumping(at=AT, left_amount_ml=14.78675), {"left_amount": 14.8}),
        (Pumping(at=AT, right_amount_ml=30, duration_s=600), {"right_amount": 30, "duration": 600}),
    ],
)
def test_pumping_sends_only_the_parts_that_are_known(request_, fields):
    assert body(request_) == {"type": "pumping", "time": T, "comment": "", **fields}


def test_pumping_with_a_note_and_with_nothing():
    assert body(Pumping(at=AT, duration_s=60, note="Colostrum"))["comment"] == "Colostrum"
    with pytest.raises(ValueError, match="needs a duration or an amount"):
        diary_api.build_create("b1", Pumping(at=AT))


def test_build_delete():
    assert diary_api.build_delete("b1", "Ab-9_x") == WireRequest("DELETE", f"{PATH}/Ab-9_x")


@pytest.mark.parametrize("uid", ["", "a/b", "../x", "a b", "a?b=1", "x" * 101, "é"])
def test_build_delete_rejects_unsafe_uids(uid):
    with pytest.raises(ValueError):
        diary_api.build_delete("b1", uid)


class StubApi:
    """Answers request() with a fixed status and text; records what was sent."""

    def __init__(self, status: int, text: str = "") -> None:
        self.status, self.text, self.sent = status, text, []

    async def request(self, method, path, access_token, json=None):
        self.sent.append((method, path, access_token, json))
        if self.status == 401:
            raise AuthError("Access token invalid")
        if self.status == 0:  # the request went out and no answer came back
            raise ApiError("Could not reach Nanit (request: TimeoutError)")
        return self.status, self.text


def create(status, text=""):
    api = StubApi(status, text)
    uid = asyncio.run(diary_api.create_entry(api, "tok", "b1", BottleFeed(at=AT, amount_ml=60)))
    return uid, api


@pytest.mark.parametrize(
    ("status", "text", "uid"),
    [
        (201, '{"uid": "top"}', "top"),
        (201, '{"log": {"uid": "nested"}}', "nested"),
        (200, '{"diary_log": {"uid": "n2"}, "ok": true}', "n2"),
        (201, '{"a": {"uid": "x"}, "b": {"uid": "y"}}', None),  # ambiguous: not guessed
        (201, '{"log": {"inner": {"uid": "deep"}}}', None),  # not searched deeper
        (201, "", None),
        (201, "[1]", None),
    ],
)
def test_create_success_and_uid(status, text, uid):
    got, api = create(status, text)
    assert got == uid
    sent = {"type": "bottle_feed", "time": T, "feed_amount": 60, "comment": ""}
    assert api.sent == [("POST", PATH, "tok", sent)]


@pytest.mark.parametrize("status", [400, 422])
def test_create_validation_rejection_keeps_detail(status):
    with pytest.raises(WriteRejected, match="build_create") as info:
        create(status, "spec says no")
    assert info.value.status == status and info.value.detail == "spec says no"


def test_create_403_mentions_owner_and_admin():
    with pytest.raises(WriteRejected, match="Owner and Admin"):
        create(403)


@pytest.mark.parametrize("status", [404, 405])
def test_create_endpoint_not_found(status):
    with pytest.raises(WriteRejected, match="create endpoint"):
        create(status)


@pytest.mark.parametrize("status", [302, 429])
def test_create_other_statuses_are_api_errors(status):
    with pytest.raises(ApiError) as info:
        create(status)
    assert not isinstance(info.value, WriteUnconfirmed)


@pytest.mark.parametrize("status", [0, 500, 502, 504])
def test_create_without_a_clear_answer_is_unconfirmed_not_nothing_logged(status):
    # A timeout or a 5xx can come back after Nanit stored the entry: a retry would duplicate it.
    with pytest.raises(WriteUnconfirmed, match="may or may not.*Check the Nanit app"):
        create(status)


def test_create_401_passes_auth_error_through_for_the_retry():
    with pytest.raises(AuthError):
        create(401)


def delete(status, text=""):
    api = StubApi(status, text)
    asyncio.run(diary_api.delete_entry(api, "tok", "b1", "e1"))
    return api


@pytest.mark.parametrize("status", [200, 202, 204])
def test_delete_success(status):
    assert delete(status).sent == [("DELETE", f"{PATH}/e1", "tok", None)]


@pytest.mark.parametrize("status", [404, 405])
def test_delete_not_found_says_to_check_the_app(status):
    with pytest.raises(WriteRejected, match="already be gone.*Nanit app"):
        delete(status, "Not Found")


@pytest.mark.parametrize(
    ("status", "words"), [(422, "build_delete"), (400, "build_delete"), (403, "Owner")]
)
def test_delete_shared_rejections(status, words):
    with pytest.raises(WriteRejected, match=words):
        delete(status)


def test_delete_other_status_is_api_error():
    with pytest.raises(ApiError) as info:
        delete(302)
    assert not isinstance(info.value, WriteUnconfirmed)


@pytest.mark.parametrize("status", [0, 500, 503])
def test_delete_without_a_clear_answer_is_unconfirmed(status):
    with pytest.raises(WriteUnconfirmed, match="Check the Nanit app"):
        delete(status)


# --- sleep, solids, medication (shapes confirmed against Nanit on 2026-12-08) ------------


def test_sleep_solids_and_medication_bodies():
    from nanit_logger.models import Medication, Sleep, Solids

    assert body(Sleep(at=AT, duration_s=5400.4)) == {
        "type": "sleep", "time": T, "duration": 5400, "comment": "",
    }  # fmt: skip
    assert body(Solids(at=AT)) == {"type": "solids", "time": T, "comment": ""}
    assert body(Solids(at=AT, food="half a banana", note="TEST"))["comment"] == "half a banana; TEST"
    assert body(Solids(at=AT, reaction="liked"))["reaction"] == "liked"
    plain = Medication(at=AT, name="Gripe Water", medication_id="gripe_water")
    assert body(plain) == {
        "type": "medication", "time": T, "medication_id": "gripe_water", "comment": "",
    }  # fmt: skip
    dosed = Medication(at=AT, name="Tylenol", medication_id="tylenol", amount=2.5, unit="ml", note="TEST")
    assert body(dosed) == {
        "type": "medication", "time": T, "medication_id": "tylenol",
        "amount": 2.5, "unit": "ml", "comment": "TEST",
    }  # fmt: skip


def test_medication_needs_an_id_and_a_unit_nanit_takes():
    from nanit_logger.models import Medication

    with pytest.raises(ValueError):
        diary_api.build_create("b1", Medication(at=AT, name="?", medication_id=""))
    with pytest.raises(ValueError, match="mg"):
        diary_api.build_create(
            "b1", Medication(at=AT, name="Tylenol", medication_id="tylenol", amount=80, unit="mg")
        )


def test_custom_medication_request():
    wire = diary_api.build_create_medication("b1", "  Iron   syrup ")
    assert (wire.method, wire.path) == ("POST", "/babies/b1/diary/medications")
    assert wire.json == {"name": "Iron syrup"}
    with pytest.raises(ValueError):
        diary_api.build_create_medication("b1", "   ")
