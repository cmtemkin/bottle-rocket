"""NanitApi against a local fake Nanit (no real network)."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime

import aiohttp
import pytest
from nanit_server import EMAIL, MFA_CODE, MFA_TOKEN, PASSWORD, FakeNanit, serve

from nanit_logger.api import NANIT_API_HEADERS, NanitApi, parse_baby, parse_entry
from nanit_logger.errors import ApiError, AuthError, MfaRequired

T0 = 1_700_000_000


def run_with_api(fake: FakeNanit, body):
    async def main():
        async with serve(fake) as base, aiohttp.ClientSession() as http:
            return await body(NanitApi(http, base))

    return asyncio.run(main())


def test_login_without_mfa_returns_tokens():
    fake = FakeNanit()
    pair = run_with_api(fake, lambda api: api.login(EMAIL, PASSWORD))
    assert pair.access_token in fake.valid_access
    assert pair.refresh_token in fake.valid_refresh


def test_login_with_mfa_raises_then_second_step_carries_token_and_code():
    fake = FakeNanit(mfa=True)

    async def body(api):
        with pytest.raises(MfaRequired) as info:
            await api.login(EMAIL, PASSWORD)
        assert info.value.mfa_token == MFA_TOKEN
        return await api.login_mfa(EMAIL, PASSWORD, info.value.mfa_token, MFA_CODE)

    pair = run_with_api(fake, body)
    assert pair.access_token in fake.valid_access
    second = fake.calls("/login")[1]
    assert second["mfa_token"] == MFA_TOKEN and second["mfa_code"] == MFA_CODE


def test_wrong_password_is_auth_error_without_the_password():
    with pytest.raises(AuthError) as info:
        run_with_api(FakeNanit(), lambda api: api.login(EMAIL, "nope"))
    assert "nope" not in str(info.value)


def test_unreachable_nanit_is_api_error_without_url():
    async def main():
        async with aiohttp.ClientSession() as http:
            api = NanitApi(http, "http://127.0.0.1:9")
            await api.get_calendar("tok", "secret-baby-uid", 1, 2)

    with pytest.raises(ApiError) as info:
        asyncio.run(main())
    assert "secret-baby-uid" not in str(info.value)
    assert "tok" not in str(info.value)
    assert info.value.__cause__ is None and info.value.__context__ is None


@pytest.mark.parametrize(
    ("status", "error"), [(404, AuthError), (401, AuthError), (429, ApiError), (503, ApiError)]
)
def test_refresh_status_handling(status, error):
    fake = FakeNanit(refresh_status=status)
    with pytest.raises(error):
        run_with_api(fake, lambda api: api.refresh("a", "r"))


def test_refresh_sends_bare_access_token_and_rotates():
    fake = FakeNanit()

    async def body(api):
        first = await api.login(EMAIL, PASSWORD)
        second = await api.refresh(first.access_token, first.refresh_token)
        return first, second

    first, second = run_with_api(fake, body)
    assert second.refresh_token != first.refresh_token
    assert fake.calls("/tokens/refresh") == [{"refresh_token": first.refresh_token}]


def test_get_babies_skips_malformed_rows():
    fake = FakeNanit(
        babies=[
            {"uid": "b1", "name": "<b>Robin</b>", "birthdate": "2025-03-01"},
            {"uid": "", "name": "empty uid"},
            {"name": "no uid"},
            {"uid": 7, "name": "number uid"},
            "not an object",
            {"uid": "b2", "name": None},
        ]
    )

    async def body(api):
        pair = await api.login(EMAIL, PASSWORD)
        return await api.get_babies(pair.access_token)

    babies = run_with_api(fake, body)
    assert [(b.uid, b.name, b.birth_date) for b in babies] == [
        ("b1", "Robin", date(2025, 3, 1)),
        ("b2", "", None),
    ]


def test_get_babies_401_is_auth_error():
    with pytest.raises(AuthError):
        run_with_api(FakeNanit(), lambda api: api.get_babies("bad-token"))


CALENDAR_ROWS = [
    {
        "uid": "e1",
        "type": "bottle_feed",
        "time": T0,
        "feed_amount": 120,
        "comment": "  sleepy​\n feed ",
        "user": {"name": "Mom", "relation": "mother"},
    },
    {"uid": "e2", "type": "nursing", "time": T0 + 10, "left_duration": 300, "right_duration": 420},
    {"uid": "e3", "type": "diaper_change", "time": T0 + 20, "change_type": "mixed"},
    {
        "uid": "e4",
        "type": "pumping",
        "time": T0 + 30,
        "left_amount": 60,
        "right_amount": 55.5,
        "duration": 900,
    },
    {"uid": "e5", "type": "sleep", "time": T0 + 40, "end_ts": T0 + 3640, "duration": 3600},
    {"uid": "e6", "type": "moon_landing", "time": T0 + 50, "mystery": [1, 2]},
    # malformed: skipped
    {"type": "bottle_feed", "time": T0},
    {"uid": "x2", "time": T0},
    {"uid": "x3", "type": "bottle_feed"},
    {"uid": "x4", "type": "Bottle Feed!", "time": T0},
    {"uid": "x5", "type": "bottle_feed", "time": T0 * 1000},
    {"uid": "x6", "type": "bottle_feed", "time": "yesterday"},
    "junk",
    # bad measurements read as not logged, the entry is kept
    {"uid": "e7", "type": "bottle_feed", "time": T0 + 60, "feed_amount": -5},
    {"uid": "e8", "type": "nursing", "time": T0 + 70, "left_duration": 10**9},
    {"uid": "e9", "type": "bottle_feed", "time": T0 + 80, "feed_amount": True},
]


def test_get_calendar_parses_every_kind_and_skips_malformed_rows():
    fake = FakeNanit(calendar={"baby-1": CALENDAR_ROWS})

    async def body(api):
        pair = await api.login(EMAIL, PASSWORD)
        return await api.get_calendar(pair.access_token, "baby-1", T0 - 100, T0 + 100)

    entries = {e.uid: e for e in run_with_api(fake, body)}
    assert set(entries) == {"e1", "e2", "e3", "e4", "e5", "e6", "e7", "e8", "e9"}
    assert fake.calls("/babies/baby-1/calendar") == [{"start": T0 - 100, "end": T0 + 100}]

    bottle = entries["e1"]
    assert bottle.type == "bottle_feed" and bottle.feed_amount_ml == 120
    assert bottle.time == datetime.fromtimestamp(T0, UTC)
    assert bottle.comment == "sleepy feed"
    assert bottle.logged_by == "Mom"
    assert bottle.raw == CALENDAR_ROWS[0]
    assert bottle.baby_uid == "baby-1"

    assert (entries["e2"].left_duration_s, entries["e2"].right_duration_s) == (300, 420)
    assert entries["e3"].change_type == "mixed"
    pump = entries["e4"]
    assert (pump.left_amount_ml, pump.right_amount_ml, pump.duration_s) == (60, 55.5, 900)
    sleep = entries["e5"]
    assert sleep.end_time == datetime.fromtimestamp(T0 + 3640, UTC) and sleep.duration_s == 3600
    future = entries["e6"]
    assert future.type == "moon_landing" and future.raw["mystery"] == [1, 2]
    assert entries["e7"].feed_amount_ml is None
    assert entries["e8"].left_duration_s is None
    assert entries["e9"].feed_amount_ml is None


def test_parse_entry_end_before_start_is_dropped_and_end_ts_wins():
    row = {"uid": "s", "type": "sleep", "time": T0, "end_ts": T0 - 1, "end_time": T0 + 5}
    assert parse_entry(row, "b").end_time is None
    row = {"uid": "s", "type": "sleep", "time": T0, "end_time": T0 + 5}
    assert parse_entry(row, "b").end_time == datetime.fromtimestamp(T0 + 5, UTC)


def test_parse_baby_rejects_non_objects():
    assert parse_baby(None) is None
    assert parse_baby({"uid": "u"}).name == ""


def test_calendar_without_list_is_api_error():
    fake = FakeNanit()

    async def body(api):
        pair = await api.login(EMAIL, PASSWORD)
        fake.calendar_body = {"unexpected": True}
        return await api.get_calendar(pair.access_token, "baby-1", 1, 2)

    with pytest.raises(ApiError):
        run_with_api(fake, body)


def test_headers_are_upstreams():
    assert NANIT_API_HEADERS["nanit-api-version"] == "1"
    assert NANIT_API_HEADERS["User-Agent"].startswith("Nanit/")


def test_request_returns_status_and_capped_text_and_raises_on_401():
    fake = FakeNanit()

    async def body(api):
        pair = await api.login(EMAIL, PASSWORD)
        status, text = await api.request("post", "/anything", pair.access_token, {"x": "y" * 5000})
        with pytest.raises(AuthError):
            await api.request("GET", "/anything", "bad-token")
        return status, text

    status, text = run_with_api(fake, body)
    assert status == 418 and text.startswith("POST /anything") and len(text) == 4000


@pytest.mark.parametrize("path", ["https://evil.example/x", "//evil.example/x", "x", "/a b"])
def test_request_refuses_anything_but_a_relative_path(path):
    with pytest.raises(ValueError):
        run_with_api(FakeNanit(), lambda api: api.request("GET", path, "tok"))
