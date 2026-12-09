"""NanitService against a local fake Nanit: tokens, babies, entries, dry runs and writes.

The fake's write endpoints accept the CANDIDATE bodies from diary_api.py. These tests prove
our code path (wire requests, retries, read-back, error surfacing), not Nanit's real
behaviour, which is unconfirmed for writes.
"""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta

import pytest
from nanit_server import FakeNanit, make_config, make_jwt, serve

from nanit_logger import diary_api, tokens
from nanit_logger.errors import ApiError, AuthError, BabyNotFound, WriteRejected
from nanit_logger.models import BottleFeed, DiaperChange, WireRequest
from nanit_logger.service import NanitService

NOW = int(time.time())


def store_session(config, fake: FakeNanit, *, access_left: float = 3600) -> tokens.Session:
    """Put a session the fake accepts into the session file."""
    fake.access_lifetime = access_left
    pair = fake.issue()
    fake.access_lifetime = 3600
    s = tokens.Session(
        email="parent@example.com",
        access_token=pair["access_token"],
        refresh_token=pair["refresh_token"],
        logged_in_at=datetime.now(UTC) - timedelta(hours=3),
    )
    tokens.save(config.token_file, s)
    return s


def run(tmp_path, fake, body, *, baby=None, access_left=3600, logged_in=True):
    async def main():
        async with serve(fake) as base:
            config = make_config(tmp_path, base, baby=baby)
            if logged_in:
                store_session(config, fake, access_left=access_left)
            async with NanitService(config) as svc:
                return await body(svc)

    return asyncio.run(main())


# --- Tokens ---------------------------------------------------------------------------


def test_no_session_file_is_auth_error(tmp_path):
    with pytest.raises(AuthError, match="nanit login"):
        run(tmp_path, FakeNanit(), lambda svc: svc.babies(), logged_in=False)


def test_fresh_token_is_used_without_refresh(tmp_path):
    fake = FakeNanit()
    babies = run(tmp_path, fake, lambda svc: svc.babies())
    assert [b.name for b in babies] == ["Robin"]
    assert fake.refresh_calls == 0


def test_proactive_refresh_when_token_expires_within_five_minutes(tmp_path):
    fake = FakeNanit()
    run(tmp_path, fake, lambda svc: svc.babies(), access_left=120)
    assert fake.refresh_calls == 1
    saved = tokens.load(tmp_path / "cfg" / "session.json")
    assert saved.refresh_token in fake.valid_refresh and saved.refreshed_at is not None


def test_401_refreshes_once_and_retries(tmp_path):
    fake = FakeNanit()

    async def body(svc):
        fake.valid_access.clear()  # Nanit revoked the access token mid-life
        return await svc.babies()

    assert [b.uid for b in run(tmp_path, fake, body)] == ["baby-1"]
    assert fake.refresh_calls == 1
    assert len(fake.calls("/babies")) == 2


def test_401_after_refresh_gives_up(tmp_path):
    fake = FakeNanit()

    async def body(svc):
        fake.valid_access.clear()
        fake.issue = lambda: {"access_token": "never-valid", "refresh_token": "r-new"}
        return await svc.babies()

    with pytest.raises(AuthError, match="Session expired. Run: nanit login"):
        run(tmp_path, fake, body)
    assert len(fake.calls("/babies")) == 2  # one retry, no loop


def test_dead_refresh_token_raises_session_expired(tmp_path):
    fake = FakeNanit()

    async def body(svc):
        fake.valid_refresh.clear()  # refresh token expired: Nanit answers 404
        return await svc.babies()

    with pytest.raises(AuthError, match="Session expired. Run: nanit login"):
        run(tmp_path, fake, body, access_left=60)


def test_rate_limited_refresh_is_not_auth_error(tmp_path):
    fake = FakeNanit(refresh_status=429)
    with pytest.raises(ApiError):
        run(tmp_path, fake, lambda svc: svc.babies(), access_left=60)


def test_stale_process_uses_tokens_another_process_refreshed(tmp_path):
    """This service read the file; then another process refreshed (rotating both tokens)."""
    fake = FakeNanit()

    async def body(svc):
        await svc.babies()  # loads the session into memory
        svc._babies = None
        path = svc.config.token_file
        old = tokens.load(path)
        # The other process: rotates with Nanit (old tokens now dead) and saves.
        new = await svc.api.refresh(old.access_token, old.refresh_token)
        tokens.save(
            path,
            tokens.Session(old.email, new.access_token, new.refresh_token, old.logged_in_at),
        )
        before = fake.refresh_calls
        babies = await svc.babies()  # stale in-memory token -> 401 -> newer file, no rotation
        return before, babies

    before, babies = run(tmp_path, fake, body)
    assert fake.refresh_calls == before
    assert [b.uid for b in babies] == ["baby-1"]


def test_two_services_racing_a_proactive_refresh_rotate_once(tmp_path):
    fake = FakeNanit()

    async def main():
        async with serve(fake) as base:
            config = make_config(tmp_path, base)
            store_session(config, fake, access_left=60)
            async with NanitService(config) as a, NanitService(config) as b:
                return await asyncio.gather(a.babies(), b.babies())

    first, second = asyncio.run(main())
    assert first == second
    assert fake.refresh_calls == 1


# --- Babies ---------------------------------------------------------------------------

TWO = [{"uid": "b-1", "name": "Robin"}, {"uid": "b-2", "name": "Hobbes"}]


def test_baby_only_one(tmp_path):
    assert run(tmp_path, FakeNanit(), lambda svc: svc.baby()).uid == "baby-1"


def test_baby_by_name_case_insensitive_and_by_uid(tmp_path):
    async def body(svc):
        return (await svc.baby("hOBBES")).uid, (await svc.baby("b-1")).name

    assert run(tmp_path, FakeNanit(babies=TWO), body) == ("b-2", "Robin")


def test_baby_from_config(tmp_path):
    assert run(tmp_path, FakeNanit(babies=TWO), lambda svc: svc.baby(), baby="hobbes").uid == "b-2"


def test_baby_several_without_choice(tmp_path):
    with pytest.raises(BabyNotFound, match="NANIT_BABY"):
        run(tmp_path, FakeNanit(babies=TWO), lambda svc: svc.baby())


def test_baby_none_on_account(tmp_path):
    with pytest.raises(BabyNotFound):
        run(tmp_path, FakeNanit(babies=[]), lambda svc: svc.baby())


def test_baby_unknown_name(tmp_path):
    with pytest.raises(BabyNotFound, match="Susie"):
        run(tmp_path, FakeNanit(babies=TWO), lambda svc: svc.baby("Susie"))


# --- Entries --------------------------------------------------------------------------

DAY = 86400


def row(uid, t, kind="bottle_feed", **kw):
    return {"uid": uid, "type": kind, "time": t, **kw}


def test_entries_chunk_long_ranges_merge_filter_and_sort(tmp_path):
    start = datetime.fromtimestamp(NOW - 200 * DAY, UTC)
    end = datetime.fromtimestamp(NOW, UTC)
    first, last = int(start.timestamp()), int(end.timestamp())
    rows = [
        row("late", last),
        row("early", first),
        row("middle", first + 100 * DAY, "diaper_change", change_type="pee"),
        row("edge", first + 90 * DAY),  # first second of the second piece
        row("before", first - 1),
        row("after", last + 1),
        row("sleep", first + 5 * DAY, "sleep", duration=3600),
    ]
    fake = FakeNanit(calendar={"baby-1": rows})
    entries = run(tmp_path, fake, lambda svc: svc.entries(start, end))
    assert [e.uid for e in entries] == ["early", "sleep", "edge", "middle", "late"]

    pieces = [(c["start"], c["end"]) for c in fake.calls("/babies/baby-1/calendar")]
    assert len(pieces) == 3
    assert pieces[0][0] == first and pieces[-1][1] == last
    for (_s, e), (next_s, _) in zip(pieces, pieces[1:], strict=False):
        assert next_s == e + 1  # contiguous, no overlap
    assert all(e - s + 1 <= 90 * DAY for s, e in pieces)


def test_entries_dedupe_by_uid(tmp_path, monkeypatch):
    from nanit_logger.api import NanitApi, parse_entry

    async def overlapping(self, token, baby_uid, s, e):
        return [parse_entry(row("dup", NOW - DAY), baby_uid)]

    monkeypatch.setattr(NanitApi, "get_calendar", overlapping)
    start = datetime.fromtimestamp(NOW - 200 * DAY, UTC)
    entries = run(tmp_path, FakeNanit(), lambda svc: svc.entries(start, datetime.now(UTC)))
    assert [e.uid for e in entries] == ["dup"]


def test_entries_need_aware_datetimes(tmp_path):
    with pytest.raises(ValueError):
        run(tmp_path, FakeNanit(), lambda svc: svc.entries(datetime(2025, 1, 1), datetime.now(UTC)))


def test_find_entry(tmp_path):
    fake = FakeNanit(calendar={"baby-1": [row("e1", NOW - DAY), row("old", NOW - 40 * DAY)]})

    async def body(svc):
        return await svc.find_entry("e1"), await svc.find_entry("old")

    found, old = run(tmp_path, fake, body)
    assert found.uid == "e1" and old is None


# --- Writes ---------------------------------------------------------------------------

AT = datetime.fromtimestamp(NOW - 600, UTC)
FEED = BottleFeed(at=AT, amount_ml=120.0, note="TEST")


@pytest.fixture
def write_spy(monkeypatch):
    calls = []

    async def create_entry(api, access_token, baby_uid, request):
        calls.append(("create", access_token, baby_uid, request))
        return "new-uid"

    async def delete_entry(api, access_token, baby_uid, entry_uid):
        calls.append(("delete", access_token, baby_uid, entry_uid))

    monkeypatch.setattr(diary_api, "create_entry", create_entry)
    monkeypatch.setattr(diary_api, "delete_entry", delete_entry)
    return calls


def test_dry_run_log_returns_wire_and_sends_nothing(tmp_path):
    fake = FakeNanit()
    result = run(tmp_path, fake, lambda svc: svc.log(FEED, dry_run=True))
    assert result.dry_run and result.request == FEED and result.entry_uid is None
    assert result.wire == WireRequest(
        "POST",
        "/babies/baby-1/diary/logs",
        {"type": "bottle_feed", "time": NOW - 600, "feed_amount": 120, "comment": "TEST"},
    )
    assert fake.calls("/babies/baby-1/diary") == []
    assert fake.calls("/babies")  # the session was exercised


def test_dry_run_delete_looks_entry_up_and_sends_nothing(tmp_path):
    fake = FakeNanit(calendar={"baby-1": [row("e1", NOW - DAY)]})
    result = run(tmp_path, fake, lambda svc: svc.delete("e1", dry_run=True))
    assert result.dry_run and result.entry_uid == "e1" and result.entry.uid == "e1"
    assert result.wire == WireRequest("DELETE", "/babies/baby-1/diary/logs/e1")
    assert fake.calls("/babies/baby-1/diary") == []


def test_unsafe_entry_uid_is_rejected_before_anything_is_sent(tmp_path):
    fake = FakeNanit()
    with pytest.raises(ValueError):
        run(tmp_path, fake, lambda svc: svc.delete("../../babies", dry_run=True))
    assert fake.calls("/babies/baby-1") == []


def test_real_log_returns_uid_and_read_back_entry(tmp_path):
    fake = FakeNanit()
    result = run(tmp_path, fake, lambda svc: svc.log(FEED))
    assert not result.dry_run and result.entry_uid == "log-2"  # log-1 was the login pair
    assert result.entry.uid == "log-2" and result.entry.feed_amount_ml == 120
    assert result.entry.comment == "TEST" and result.wire.method == "POST"
    assert fake.calls("/babies/baby-1/diary/logs") == [result.wire.json]


def test_uid_recovered_by_read_back_when_201_has_none(tmp_path):
    fake = FakeNanit(create_returns_uid=False)
    fake.calendar = {
        "baby-1": [
            # same type and second, created earlier: not the one
            row("older", NOW - 600, feed_amount=60, created_at=NOW - 3600),
            row("other-kind", NOW - 600, "diaper_change", change_type="pee"),
        ]
    }
    result = run(tmp_path, fake, lambda svc: svc.log(FEED))
    assert result.entry_uid == "log-2" and result.entry.feed_amount_ml == 120


def test_log_survives_a_failed_read_back(tmp_path):
    fake = FakeNanit()

    async def body(svc):
        async def broken(*args):
            raise ApiError("Nanit calendar fetch failed with HTTP 503")

        svc.entries = broken
        return await svc.log(FEED)

    result = run(tmp_path, fake, body)
    assert result.entry_uid == "log-2" and result.entry is None


def test_422_surfaces_as_write_rejected_with_detail_verbatim(tmp_path):
    text = '{"message": "val: 120 fails spec: :feed/amount predicate: pos-int?"}'
    fake = FakeNanit(create_status=422, create_text=text)
    with pytest.raises(WriteRejected, match="build_create") as info:
        run(tmp_path, fake, lambda svc: svc.log(FEED))
    assert info.value.status == 422 and info.value.detail == text


def test_unknown_type_gets_the_fakes_422(tmp_path, monkeypatch):
    def odd_body(baby_uid, request):
        return WireRequest("POST", f"/babies/{baby_uid}/diary/logs", {"type": "moon"})

    monkeypatch.setattr(diary_api, "build_create", odd_body)
    with pytest.raises(WriteRejected) as info:
        run(tmp_path, FakeNanit(), lambda svc: svc.log(FEED))
    assert "unsupported-type" in info.value.detail


def test_real_delete_removes_and_verifies(tmp_path):
    fake = FakeNanit(calendar={"baby-1": [row("e1", NOW - DAY)]})
    result = run(tmp_path, fake, lambda svc: svc.delete("e1"))
    assert not result.dry_run and result.entry.uid == "e1"
    assert fake.calendar["baby-1"] == []
    assert len(fake.calls("/babies/baby-1/diary/logs/e1")) == 1


def test_delete_404_surfaces_as_write_rejected_mentioning_the_app(tmp_path):
    fake = FakeNanit(calendar={"baby-1": [row("e1", NOW - DAY)]}, delete_status=404)
    with pytest.raises(WriteRejected, match="Nanit app") as info:
        run(tmp_path, fake, lambda svc: svc.delete("e1"))
    assert info.value.status == 404


def test_delete_of_an_unknown_id_says_no_such_entry(tmp_path):
    fake = FakeNanit(calendar={"baby-1": [row("e1", NOW - DAY)]})
    with pytest.raises(WriteRejected, match="No entry nope-1 found") as info:
        run(tmp_path, fake, lambda svc: svc.delete("nope-1"))
    assert info.value.status == 404
    assert len(fake.calendar["baby-1"]) == 1


def test_delete_accepted_but_entry_still_there(tmp_path):
    fake = FakeNanit(calendar={"baby-1": [row("e1", NOW - DAY)]}, delete_removes=False)
    with pytest.raises(ApiError, match="still there"):
        run(tmp_path, fake, lambda svc: svc.delete("e1"))


def test_real_log_passes_the_right_arguments_to_diary_api(tmp_path, write_spy):
    fake = FakeNanit(babies=TWO)
    result = run(tmp_path, fake, lambda svc: svc.log(FEED, baby="Hobbes"))
    assert result.entry_uid == "new-uid" and result.entry is None  # nothing to read back
    ((kind, token, baby_uid, request),) = write_spy
    assert (kind, baby_uid, request) == ("create", "b-2", FEED)
    assert token in fake.valid_access


def test_real_delete_passes_the_right_arguments_to_diary_api(tmp_path, write_spy):
    fake = FakeNanit(calendar={"baby-1": [row("e1", NOW - DAY)]})
    # The spy deletes nothing, so the verification re-read still finds the entry.
    with pytest.raises(ApiError, match="still there"):
        run(tmp_path, fake, lambda svc: svc.delete("e1"))
    ((kind, token, baby_uid, uid),) = write_spy
    assert (kind, baby_uid, uid) == ("delete", "baby-1", "e1")
    assert token in fake.valid_access


def test_write_retries_once_after_401(tmp_path, monkeypatch):
    fake = FakeNanit()
    tokens_seen = []

    async def create_entry(api, access_token, baby_uid, request):
        tokens_seen.append(access_token)
        if len(tokens_seen) == 1:
            raise AuthError("Access token invalid")
        return "uid-2"

    monkeypatch.setattr(diary_api, "create_entry", create_entry)
    result = run(tmp_path, fake, lambda svc: svc.log(FEED))
    assert result.entry_uid == "uid-2"
    assert len(tokens_seen) == 2 and tokens_seen[0] != tokens_seen[1]
    assert fake.refresh_calls == 1


def test_diaper_dry_run_wire(tmp_path):
    result = run(tmp_path, FakeNanit(), lambda svc: svc.log(DiaperChange(at=AT), dry_run=True))
    assert result.wire.json == {
        "type": "diaper_change",
        "time": NOW - 600,
        "change_type": "pee",
        "comment": "",
    }


# --- raw_request ----------------------------------------------------------------------


def test_raw_request_substitutes_baby_and_returns_status_and_text(tmp_path):
    fake = FakeNanit()
    status, text = run(
        tmp_path, fake, lambda svc: svc.raw_request("post", "/babies/{baby}/probe", {"a": 1})
    )
    assert status == 418 and text == 'POST /babies/baby-1/probe {"a": 1}'


def test_raw_request_retries_after_401(tmp_path):
    fake = FakeNanit()

    async def body(svc):
        await svc.babies()
        fake.valid_access.clear()
        return await svc.raw_request("GET", "/babies/{baby}/probe")

    assert run(tmp_path, fake, body)[0] == 418
    assert fake.refresh_calls == 1


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("HEAD", "/babies"),
        ("TRACE", "/babies"),
        ("GET", "https://evil.example/babies"),
        ("GET", "//evil.example/babies"),
        ("GET", "babies"),
    ],
)
def test_raw_request_rejects_other_methods_and_full_urls(tmp_path, method, path):
    fake = FakeNanit()
    with pytest.raises(ValueError):
        run(tmp_path, fake, lambda svc: svc.raw_request(method, path))
    assert [r for r in fake.requests if r[1] not in ("/login", "/babies")] == []


def test_make_jwt_helper_is_decodable():
    assert tokens.jwt_expiry(make_jwt(NOW + 5)) == datetime.fromtimestamp(NOW + 5, UTC)


def test_sleep_solids_and_medication_reach_nanit_and_read_back(tmp_path):
    from nanit_logger.models import Medication, Sleep, Solids

    fake = FakeNanit()

    async def body(svc):
        listed = await svc.medications()
        tylenol = next(m for m in listed if m.name == "Tylenol")
        dose = Medication(
            at=AT, name=tylenol.name, medication_id=tylenol.id, amount=2.5, unit="ml", note="TEST"
        )
        return listed, [
            await svc.log(Sleep(at=AT, duration_s=1800, note="TEST")),
            await svc.log(Solids(at=AT, food="oatmeal", reaction="liked", note="TEST")),
            await svc.log(dose),
        ]

    listed, (sleep, solids, medication) = run(tmp_path, fake, body)
    assert {m.id for m in listed} == {"tylenol", "motrin", "gripe_water"}
    assert listed[0].active_ingredient and not listed[0].is_custom
    assert (sleep.entry.type, sleep.entry.duration_s) == ("sleep", 1800)
    assert (solids.entry.comment, solids.entry.reaction) == ("oatmeal; TEST", "liked")
    assert medication.entry.medication_name == "Tylenol"
    assert (medication.entry.dose_amount, medication.entry.dose_unit) == (2.5, "ml")


def test_a_custom_medication_is_created_then_usable(tmp_path):
    from nanit_logger.models import Medication

    fake = FakeNanit()

    async def body(svc):
        made = await svc.create_medication("Iron syrup")
        logged = await svc.log(Medication(at=AT, name=made.name, medication_id=made.id))
        return made, logged, await svc.medications()

    made, logged, listed = run(tmp_path, fake, body)
    assert made.id.startswith("cmed_") and made.is_custom and made.name == "Iron syrup"
    assert logged.entry.medication_name == "Iron syrup"
    assert any(m.id == made.id and m.is_custom for m in listed)
    assert fake.calls("/babies/baby-1/diary/medications") == [{"name": "Iron syrup"}]


def test_a_medication_nanit_does_not_know_is_its_own_error(tmp_path):
    from nanit_logger.errors import UnknownMedication
    from nanit_logger.models import Medication

    fake = FakeNanit()
    request = Medication(at=AT, name="Vitamin D", medication_id="vitamin_d")
    with pytest.raises(UnknownMedication) as info:
        run(tmp_path, fake, lambda svc: svc.log(request))
    assert "unknown medication_id [vitamin_d]" in info.value.detail
