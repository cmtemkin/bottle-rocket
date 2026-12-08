"""The `nanit` command line, run through main() against the in-memory FakeService."""

from __future__ import annotations

import json
import logging
import sys
import types
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fakes import ROBIN, FakeService, entry_from_request

from nanit_logger import auth, cli, tokens
from nanit_logger.errors import (
    ApiError,
    AuthError,
    BabyNotFound,
    WriteRejected,
)
from nanit_logger.models import (
    TYPE_BOTTLE,
    TYPE_DIAPER,
    Baby,
    BottleFeed,
    DiaperChange,
    Entry,
    Nursing,
    WireRequest,
    WriteResult,
)

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 5, 17, 0, tzinfo=TZ)
OZ = 29.5735295625


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    for name in ("NANIT_EMAIL", "NANIT_BABY", "NANIT_UNITS", "NANIT_API_BASE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NANIT_ENV_FILE", str(tmp_path / "no-such.env"))
    monkeypatch.setenv("NANIT_TOKEN_FILE", str(tmp_path / "session.json"))
    monkeypatch.setenv("NANIT_TZ", "America/New_York")
    monkeypatch.setattr(cli, "_now", lambda tz: NOW.astimezone(tz))


@pytest.fixture
def fake(monkeypatch):
    service = FakeService()
    monkeypatch.setattr("nanit_logger.cli.NanitService", lambda config: service)
    return service


def use(monkeypatch, service):
    monkeypatch.setattr("nanit_logger.cli.NanitService", lambda config: service)
    return service


def run(capsys, *argv):
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


def entry(uid, kind, minutes_ago, **fields):
    return Entry(
        uid=uid,
        type=kind,
        time=(NOW - timedelta(minutes=minutes_ago)).astimezone(UTC),
        baby_uid=ROBIN.uid,
        raw={"uid": uid, "type": kind},
        **fields,
    )


class WireFake(FakeService):
    """Returns the wire request, as the real service does."""

    async def log(self, request, *, dry_run=False, baby=None):
        result = await super().log(request, dry_run=dry_run, baby=baby)
        wire = WireRequest("POST", "/babies/baby-robin/diary/logs", {"type": "x", "time": 1})
        return replace(result, wire=wire)

    async def delete(self, entry_uid, *, dry_run=False, baby=None):
        result = await super().delete(entry_uid, dry_run=dry_run, baby=baby)
        wire = WireRequest("DELETE", f"/babies/baby-robin/diary/logs/{entry_uid}")
        return replace(result, wire=wire)


# --- login / status / logout ----------------------------------------------------------------


def test_login_prompts_and_prints_expiry(monkeypatch, capsys, tmp_path):
    inputs = iter(["a@example.com", "123456"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(inputs))
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "secret-pw")
    seen = {}

    async def fake_login(config, email, password, get_mfa_code):
        seen.update(email=email, password=password, code=get_mfa_code())
        return auth.SessionInfo(
            email=email,
            location=str(config.token_file),
            logged_in_at=NOW,
            refreshed_at=None,
            access_expires_at=datetime(2026, 12, 5, 22, 0, tzinfo=UTC),
            refresh_expires_at=None,
        )

    monkeypatch.setattr("nanit_logger.cli.auth.login", fake_login)
    code, out, err = run(capsys, "login")
    assert code == 0
    assert seen == {"email": "a@example.com", "password": "secret-pw", "code": "123456"}
    assert "a@example.com" in out
    assert str(tmp_path / "session.json") in out
    assert "5:00 PM EST" in out  # 22:00 UTC in local time
    assert "expiry unknown" in out
    assert "secret-pw" not in out + err


def test_login_uses_configured_email_and_skips_mfa_prompt(monkeypatch, capsys):
    monkeypatch.setenv("NANIT_EMAIL", "cfg@example.com")

    def no_input(prompt=""):
        raise AssertionError("should not prompt")

    monkeypatch.setattr("builtins.input", no_input)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "pw")

    async def fake_login(config, email, password, get_mfa_code):
        return auth.SessionInfo(email, "f", NOW, None, None, None)

    monkeypatch.setattr("nanit_logger.cli.auth.login", fake_login)
    code, out, _ = run(capsys, "login")
    assert code == 0 and "cfg@example.com" in out


def test_login_rejects_password_option(capsys):
    code, out, err = run(capsys, "login", "--password", "x")
    assert code == 2
    assert "unrecognized arguments" in err


def test_login_wrong_password_is_error_without_login_hint(monkeypatch, capsys):
    monkeypatch.setenv("NANIT_EMAIL", "a@b.c")
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "pw")

    async def fake_login(*a):
        raise AuthError("Wrong email or password")

    monkeypatch.setattr("nanit_logger.cli.auth.login", fake_login)
    code, out, err = run(capsys, "login")
    assert code == 1
    assert err.strip() == "error: Wrong email or password"


def write_session(tmp_path):
    tokens.save(
        tmp_path / "session.json",
        tokens.Session(
            email="a@example.com",
            access_token="acc",
            refresh_token="ref",
            logged_in_at=NOW.astimezone(UTC) - timedelta(hours=2),
        ),
    )


def test_status_with_session(capsys, tmp_path):
    write_session(tmp_path)
    code, out, err = run(capsys, "status")
    assert code == 0
    assert "a@example.com" in out
    assert str(tmp_path / "session.json") in out
    assert "2 hours ago" in out
    assert "never" in out  # not refreshed yet
    assert out.count("expiry unknown") == 2


def test_status_without_session(capsys):
    code, out, err = run(capsys, "status")
    assert code == 1
    assert "nanit login" in err


def test_logout_deletes_session_file(capsys, tmp_path):
    write_session(tmp_path)
    code, out, _ = run(capsys, "logout")
    assert code == 0 and "Deleted" in out
    assert not (tmp_path / "session.json").exists()
    code, out, _ = run(capsys, "logout")
    assert code == 0 and "nothing to delete" in out


# --- babies ----------------------------------------------------------------------------------


def test_babies(monkeypatch, capsys):
    from datetime import date

    use(monkeypatch, FakeService(babies=[Baby("b1", "Robin", date(2026, 10, 1)), Baby("b2", "Ada")]))
    code, out, _ = run(capsys, "babies")
    assert code == 0
    assert "Robin  uid: b1  born: 2026-10-01" in out
    assert "Ada  uid: b2  born: unknown" in out


# --- logs ------------------------------------------------------------------------------------


@pytest.fixture
def day(monkeypatch):
    return use(
        monkeypatch,
        FakeService(
            entries=[
                entry("old", TYPE_BOTTLE, 25 * 60, feed_amount_ml=60),
                entry("b1", TYPE_BOTTLE, 120, feed_amount_ml=3 * OZ),
                entry("d1", TYPE_DIAPER, 60, change_type="pee"),
                entry("s1", "sleep", 30, duration_s=1800),
            ]
        ),
    )


def test_logs_default_window_is_24h_oldest_first(day, capsys):
    code, out, _ = run(capsys, "logs")
    assert code == 0
    lines = out.strip().splitlines()
    assert "b1" in lines[0] and "3 oz bottle" in lines[0]
    assert "d1" in lines[1] and "wet diaper" in lines[1]
    assert "s1" in lines[2]
    assert lines[-1] == "3 entries"
    assert "old" not in out


def test_logs_since_and_until(day, capsys):
    code, out, _ = run(capsys, "logs", "--since", "3h", "--until", "90 min ago")
    assert code == 0
    assert out.strip().splitlines() == [out.splitlines()[0], "1 entry"]
    assert "b1" in out


def test_logs_type_filter(day, capsys):
    code, out, _ = run(capsys, "logs", "--type", "diaper")
    assert code == 0 and "d1" in out and "b1" not in out and out.strip().endswith("1 entry")
    code, out, _ = run(capsys, "logs", "--type", "sleep")
    assert "s1" in out and "d1" not in out


def test_logs_json(day, capsys):
    code, out, _ = run(capsys, "logs", "--json")
    items = json.loads(out)
    assert [i["raw"]["uid"] for i in items] == ["b1", "d1", "s1"]


def test_logs_raw_prints_untouched_rows(day, capsys):
    code, out, _ = run(capsys, "logs", "--raw", "--type", "bottle")
    assert json.loads(out) == [{"uid": "b1", "type": "bottle_feed"}]


def test_logs_bad_since_exits_2(day, capsys):
    code, out, err = run(capsys, "logs", "--since", "banana")
    assert code == 2 and "banana" in err


def test_logs_json_and_raw_are_exclusive(capsys):
    code, _, err = run(capsys, "logs", "--json", "--raw")
    assert code == 2 and "not allowed" in err


# --- summary / export ------------------------------------------------------------------------


def test_summary(day, capsys):
    code, out, _ = run(capsys, "summary")
    assert code == 0
    assert "bottle" in out.lower()


def test_export_csv_to_stdout(day, capsys):
    code, out, _ = run(capsys, "export", "--from", "2026-12-04", "--to", "2026-12-05")
    assert code == 0
    assert out.splitlines()[0].startswith("date,time,type")
    assert "b1" in out and "d1" in out


def test_export_json_to_stdout(day, capsys):
    code, out, _ = run(
        capsys, "export", "--from", "2026-12-05", "--to", "2026-12-05", "--format", "json"
    )
    assert code == 0
    assert {i["raw"]["uid"] for i in json.loads(out)} == {"b1", "d1", "s1"}


def test_export_to_file_counts_on_stderr(day, capsys, tmp_path):
    target = tmp_path / "out.csv"
    code, out, err = run(
        capsys, "export", "--from", "2026-12-05", "--to", "2026-12-05", "--out", str(target)
    )
    assert code == 0 and out == ""
    assert "Wrote 3 entries" in err
    assert "b1" in target.read_text()


def test_export_range_is_whole_local_days(monkeypatch, capsys):
    late = entry("late", TYPE_DIAPER, 0, change_type="pee")
    late = replace(late, time=datetime(2026, 12, 5, 23, 30, tzinfo=TZ).astimezone(UTC))
    next_day = replace(late, uid="next", time=datetime(2026, 12, 6, 0, 30, tzinfo=TZ).astimezone(UTC))
    use(monkeypatch, FakeService(entries=[late, next_day]))
    code, out, _ = run(
        capsys, "export", "--from", "2026-12-05", "--to", "2026-12-05", "--format", "json"
    )
    assert [i["raw"]["uid"] for i in json.loads(out)] == ["late"]


def test_export_bad_date_and_reversed_range(day, capsys):
    code, _, err = run(capsys, "export", "--from", "nope", "--to", "2026-12-05")
    assert code == 2 and "nope" in err
    code, _, err = run(capsys, "export", "--from", "2026-12-05", "--to", "2026-12-01")
    assert code == 2


# --- log bottle ------------------------------------------------------------------------------


def test_log_bottle_builds_request(fake, capsys):
    code, out, err = run(
        capsys, "log", "bottle", "--amount", "3oz", "--type", "formula", "--note", "fussy"
    )
    assert code == 0 and err == ""
    (req,) = fake.logged
    assert isinstance(req, BottleFeed)
    assert req.amount_ml == pytest.approx(3 * OZ)
    assert req.unit == "oz" and req.milk == "formula" and req.note == "fussy"
    assert req.at == NOW  # default time is the pinned now, in config.tz
    assert req.at.tzinfo is not None
    lines = out.strip().splitlines()
    assert lines[0] == "Logged a 3 oz bottle of formula at 5:00 PM."
    assert lines[1] == "id: fake-1"


def test_log_bottle_ml_and_at(fake, capsys):
    code, out, _ = run(capsys, "log", "bottle", "--amount", "90ml", "--at", "10 min ago")
    assert code == 0
    (req,) = fake.logged
    assert req.amount_ml == 90 and req.unit == "ml" and req.milk is None
    assert req.at == NOW - timedelta(minutes=10)


def test_log_bottle_bad_amount_exits_2(fake, capsys):
    code, out, err = run(capsys, "log", "bottle", "--amount", "lots")
    assert code == 2 and "lots" in err
    code, out, err = run(capsys, "log", "bottle", "--amount", "3")
    assert code == 2 and "unit" in err
    assert fake.logged == []


def test_log_bad_at_exits_2(fake, capsys):
    code, out, err = run(capsys, "log", "diaper", "--kind", "wet", "--at", "whenever")
    assert code == 2 and "whenever" in err
    code, out, err = run(capsys, "log", "diaper", "--kind", "wet", "--at", "in 5 minutes")
    assert code == 2
    assert fake.logged == []


def test_log_bottle_requires_amount(fake, capsys):
    code, _, err = run(capsys, "log", "bottle")
    assert code == 2 and "--amount" in err


# --- log nurse -------------------------------------------------------------------------------


def test_log_nurse_left_duration_starts_now_minus_duration(fake, capsys):
    code, out, _ = run(capsys, "log", "nurse", "--side", "left", "--duration", "15m")
    assert code == 0
    (req,) = fake.logged
    assert isinstance(req, Nursing)
    assert (req.side, req.left_duration_s, req.right_duration_s) == ("left", 900, None)
    assert req.at == NOW - timedelta(minutes=15)


def test_log_nurse_both_splits_duration_evenly(fake, capsys):
    code, _, _ = run(capsys, "log", "nurse", "--side", "both", "--duration", "20m")
    assert code == 0
    (req,) = fake.logged
    assert (req.left_duration_s, req.right_duration_s) == (600, 600)
    assert req.at == NOW - timedelta(minutes=20)


def test_log_nurse_at_is_the_start(fake, capsys):
    code, _, _ = run(
        capsys, "log", "nurse", "--side", "right", "--duration", "10m", "--at", "30 min ago"
    )
    assert code == 0
    (req,) = fake.logged
    assert req.right_duration_s == 600 and req.left_duration_s is None
    assert req.at == NOW - timedelta(minutes=30)


def test_log_nurse_without_duration_is_now(fake, capsys):
    code, _, _ = run(capsys, "log", "nurse", "--side", "both")
    assert code == 0
    (req,) = fake.logged
    assert req.left_duration_s is None and req.right_duration_s is None and req.at == NOW


def test_log_nurse_duration_is_capped_like_the_parser(fake, capsys):
    code, _, err = run(capsys, "log", "nurse", "--side", "left", "--duration", "15h")
    assert code == 2 and "over 2 hours" in err and fake.logged == []
    # 4 hours over both sides is 2 hours a side: allowed
    assert run(capsys, "log", "nurse", "--side", "both", "--duration", "4h")[0] == 0


def test_log_nurse_that_would_end_in_the_future_is_refused(fake, capsys):
    code, _, err = run(
        capsys, "log", "nurse", "--side", "left", "--duration", "15m", "--at", "10 min ago"
    )
    assert code == 2 and "end in the future" in err and fake.logged == []


@pytest.mark.parametrize(
    ("now", "start_utc"),
    [
        # spring forward: 03:10 EDT minus 20 minutes is 01:50 EST, not 02:50
        (datetime(2026, 3, 8, 3, 10, tzinfo=TZ), datetime(2026, 3, 8, 6, 50, tzinfo=UTC)),
        # fall back: 02:10 EST minus 20 minutes is 01:50 EST (the second 1:50)
        (datetime(2026, 11, 1, 2, 10, tzinfo=TZ), datetime(2026, 11, 1, 6, 50, tzinfo=UTC)),
    ],
)
def test_log_nurse_start_is_real_elapsed_time_across_a_clock_change(
    fake, capsys, monkeypatch, now, start_utc
):
    monkeypatch.setattr(cli, "_now", lambda tz: now)
    code, _, _ = run(capsys, "log", "nurse", "--side", "left", "--duration", "20m")
    assert code == 0
    (req,) = fake.logged
    assert req.at.astimezone(UTC) == start_utc


def test_log_nurse_bad_duration(fake, capsys):
    code, _, err = run(capsys, "log", "nurse", "--side", "left", "--duration", "15")
    assert code == 2 and "unit" in err


# --- log diaper ------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["wet", "dirty", "both"])
def test_log_diaper_kinds(fake, capsys, kind):
    code, out, _ = run(capsys, "log", "diaper", "--kind", kind)
    assert code == 0
    (req,) = fake.logged
    assert isinstance(req, DiaperChange) and req.kind == kind and req.at == NOW
    assert "diaper" in out.splitlines()[0]


def test_log_pump(fake, capsys):
    code, out, _ = run(capsys, "log", "pump", "--duration", "15m", "--left", "2ml", "--right", "3ml")
    assert code == 0 and out.splitlines()[0].startswith("Logged pumping, 15 min, left 2 ml, right 3 ml")
    (req,) = fake.logged
    assert (req.duration_s, req.left_amount_ml, req.right_amount_ml) == (900, 2, 3)
    code, _, err = run(capsys, "log", "pump")
    assert code != 0 and "at least one" in err and len(fake.logged) == 1


def test_log_diaper_rejects_unknown_kind(fake, capsys):
    code, _, err = run(capsys, "log", "diaper", "--kind", "green")
    assert code == 2 and "invalid choice" in err


# --- --test and --note -----------------------------------------------------------------------


def test_test_flag_sets_note(fake, capsys):
    run(capsys, "log", "diaper", "--kind", "wet", "--test")
    run(capsys, "log", "diaper", "--kind", "wet", "--test", "--note", "hello")
    run(capsys, "log", "diaper", "--kind", "wet", "--note", "plain")
    run(capsys, "log", "diaper", "--kind", "wet")
    assert [r.note for r in fake.logged] == ["TEST", "TEST: hello", "plain", None]


# --- --dry-run -------------------------------------------------------------------------------


def test_dry_run_sends_nothing_and_says_so(fake, capsys):
    code, out, _ = run(capsys, "log", "bottle", "--amount", "3oz", "--dry-run")
    assert code == 0
    assert fake.logged == []
    assert out.startswith("Dry run: would log a 3 oz bottle")
    assert "nothing was sent" in out.lower()
    assert "id:" not in out


def test_dry_run_prints_wire_request(monkeypatch, capsys):
    service = use(monkeypatch, WireFake())
    code, out, _ = run(capsys, "log", "diaper", "--kind", "dirty", "--dry-run")
    assert code == 0 and service.logged == []
    assert "nothing was sent" in out.lower()
    assert "POST /babies/baby-robin/diary/logs" in out
    assert json.loads(out[out.index("{") :]) == {"type": "x", "time": 1}


def test_real_log_does_not_print_wire(monkeypatch, capsys):
    use(monkeypatch, WireFake())
    code, out, _ = run(capsys, "log", "diaper", "--kind", "dirty")
    assert "POST /babies" not in out and "nothing was sent" not in out.lower()


# --- read-back warnings ----------------------------------------------------------------------


class NoReadBack(FakeService):
    async def log(self, request, *, dry_run=False, baby=None):
        result = await super().log(request, dry_run=dry_run, baby=baby)
        return replace(result, entry=None)


def test_warns_when_entry_cannot_be_read_back(monkeypatch, capsys):
    use(monkeypatch, NoReadBack())
    code, out, err = run(capsys, "log", "diaper", "--kind", "wet")
    assert code == 3  # written, but a script must be able to tell it needs a look
    assert "id: fake-1" in out
    assert err.count("\n") == 1
    assert "could not be read back" in err and "app" in err


class Mangling(FakeService):
    """Reads back something other than what was asked."""

    def __init__(self, **changes):
        super().__init__()
        self.changes = changes

    async def log(self, request, *, dry_run=False, baby=None):
        result = await super().log(request, dry_run=dry_run, baby=baby)
        if dry_run:
            return result
        return replace(result, entry=replace(result.entry, **self.changes))


def test_no_warning_when_read_back_matches(fake, capsys):
    code, out, err = run(capsys, "log", "bottle", "--amount", "3oz", "--note", "x")
    assert err == ""


def test_warns_on_amount_mismatch(monkeypatch, capsys):
    use(monkeypatch, Mangling(feed_amount_ml=4 * OZ))
    code, out, err = run(capsys, "log", "bottle", "--amount", "3oz")
    assert code == 3
    assert "WARNING" in err and "asked for 3 oz" in err and "Nanit has 4 oz" in err


def test_warns_on_diaper_kind_mismatch(monkeypatch, capsys):
    use(monkeypatch, Mangling(change_type="poo"))
    code, out, err = run(capsys, "log", "diaper", "--kind", "wet")
    assert "asked for wet" in err and "Nanit has dirty" in err


def test_warns_on_nursing_duration_mismatch(monkeypatch, capsys):
    use(monkeypatch, Mangling(left_duration_s=300, right_duration_s=None))
    code, out, err = run(capsys, "log", "nurse", "--side", "left", "--duration", "10m")
    assert "left duration: asked for 10 min, Nanit has 5 min" in err


def test_warns_on_note_mismatch(monkeypatch, capsys):
    use(monkeypatch, Mangling(comment=None))
    code, out, err = run(capsys, "log", "diaper", "--kind", "wet", "--note", "hi")
    assert "note: asked for 'hi'" in err


def test_milk_type_in_comment_is_not_a_mismatch(monkeypatch, capsys):
    use(monkeypatch, Mangling(comment="formula; hi"))
    code, out, err = run(
        capsys, "log", "bottle", "--amount", "3oz", "--type", "formula", "--note", "hi"
    )
    assert err == ""


# --- say -------------------------------------------------------------------------------------


def test_say_accepted(fake, capsys):
    code, out, _ = run(capsys, "say", "bottle 3 ounces 10 minutes ago")
    assert code == 0
    (req,) = fake.logged
    assert isinstance(req, BottleFeed)
    assert req.at == NOW - timedelta(minutes=10)
    assert out.splitlines()[0].startswith("Logged a 3 oz bottle")
    assert "id: fake-1" in out


def test_say_test_and_dry_run(fake, capsys):
    run(capsys, "say", "wet diaper", "--test")
    assert [r.note for r in fake.logged] == ["TEST"]
    code, out, _ = run(capsys, "say", "dirty diaper", "--dry-run")
    assert len(fake.logged) == 1 and out.startswith("Dry run")


def test_say_rejected_exits_2_with_reason(fake, capsys):
    code, out, err = run(capsys, "say", "something confusing")
    assert code == 2
    assert err.startswith("error: ") and len(err.strip()) > 10
    assert fake.logged == []


# --- delete ----------------------------------------------------------------------------------


def test_delete(monkeypatch, capsys):
    service = use(monkeypatch, FakeService(entries=[entry("e1", TYPE_BOTTLE, 30, feed_amount_ml=3 * OZ)]))
    code, out, _ = run(capsys, "delete", "e1")
    assert code == 0 and service.deleted == ["e1"]
    lines = out.strip().splitlines()
    assert lines[0].startswith("Deleted entry e1 (3 oz bottle")
    assert lines[1] == "id: e1"


def test_delete_dry_run(monkeypatch, capsys):
    service = use(monkeypatch, WireFake(entries=[entry("e1", TYPE_BOTTLE, 30, feed_amount_ml=3 * OZ)]))
    code, out, _ = run(capsys, "delete", "e1", "--dry-run")
    assert code == 0 and service.deleted == []
    assert "Dry run: would delete entry e1" in out
    assert "nothing was sent" in out.lower()
    assert "DELETE /babies/baby-robin/diary/logs/e1" in out


def test_delete_bad_id_exits_2(monkeypatch, capsys):
    class Strict(FakeService):
        async def delete(self, entry_uid, **kw):
            raise ValueError("Entry id must be letters, digits, '-' or '_' (at most 100)")

    use(monkeypatch, Strict())
    code, _, err = run(capsys, "delete", "a/b")
    assert code == 2 and "Entry id" in err


# --- api -------------------------------------------------------------------------------------


def test_api_get(fake, capsys):
    code, out, _ = run(capsys, "api", "GET", "/babies/{baby}/calendar")
    assert code == 0
    assert fake.raw_requests == [("GET", "/babies/baby-robin/calendar", None)]
    assert out.splitlines()[0] == "HTTP 200"
    assert out.splitlines()[1:] == ["{}"]


def test_api_post_declined_sends_nothing(fake, monkeypatch, capsys):
    prompts = []

    def answer(prompt=""):
        prompts.append(prompt)
        return "n"

    monkeypatch.setattr("builtins.input", answer)
    code, out, _ = run(capsys, "api", "POST", "/babies/{baby}/diary/logs", "--json", '{"a": 1}')
    assert code == 1
    assert fake.raw_requests == []
    assert prompts == ["Send POST /babies/baby-robin/diary/logs to Nanit? [y/N] "]
    assert "Nothing was sent" in out


def test_api_post_confirmed_with_input(fake, monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda prompt="": "y")
    code, out, _ = run(capsys, "api", "post", "/x", "--json", '{"a": 1}')
    assert code == 0
    assert fake.raw_requests == [("POST", "/x", {"a": 1})]


def test_api_post_yes_skips_prompt(fake, monkeypatch, capsys):
    def no_input(prompt=""):
        raise AssertionError("should not ask")

    monkeypatch.setattr("builtins.input", no_input)
    code, out, _ = run(capsys, "api", "POST", "/babies/{baby}/x", "--json", '{"a": [1]}', "--yes")
    assert code == 0
    assert fake.raw_requests == [("POST", "/babies/baby-robin/x", {"a": [1]})]


def test_api_pretty_prints_json_and_shows_error_status(monkeypatch, capsys):
    class Answers(FakeService):
        async def raw_request(self, method, path, json=None):
            return 422, '{"detail":"bad","n":1}'

    use(monkeypatch, Answers())
    code, out, _ = run(capsys, "api", "GET", "/x")
    assert code == 1
    assert out.splitlines()[0] == "HTTP 422"
    assert '  "detail": "bad"' in out


def test_api_plain_text_body(monkeypatch, capsys):
    class Answers(FakeService):
        async def raw_request(self, method, path, json=None):
            return 200, "ok then"

    use(monkeypatch, Answers())
    code, out, _ = run(capsys, "api", "GET", "/x")
    assert out == "HTTP 200\nok then\n"


@pytest.mark.parametrize("body", ["{not json", "[1, 2]", '"text"'])
def test_api_bad_json_exits_2(fake, capsys, body):
    code, _, err = run(capsys, "api", "POST", "/x", "--json", body, "--yes")
    assert code == 2 and "--json" in err
    assert fake.raw_requests == []


def test_api_bad_method_exits_2(fake, capsys):
    code, _, err = run(capsys, "api", "TRACE", "/x")
    assert code == 2 and "Method" in err


# --- serve / mcp -----------------------------------------------------------------------------


def test_serve_and_mcp_call_the_modules(monkeypatch, capsys):
    calls = []
    server = types.ModuleType("nanit_logger.server")
    server.run = lambda config, host=None, port=None: calls.append(("serve", host, port))
    mcp_server = types.ModuleType("nanit_logger.mcp_server")
    mcp_server.run = lambda config: calls.append(("mcp",))
    monkeypatch.setitem(sys.modules, "nanit_logger.server", server)
    monkeypatch.setitem(sys.modules, "nanit_logger.mcp_server", mcp_server)
    assert cli.main(["serve", "--host", "0.0.0.0", "--port", "9000"]) == 0
    assert cli.main(["serve"]) == 0
    assert cli.main(["mcp"]) == 0
    assert calls == [("serve", "0.0.0.0", 9000), ("serve", None, None), ("mcp",)]


# --- errors ----------------------------------------------------------------------------------


def failing(monkeypatch, exc):
    return use(monkeypatch, FakeService(fail_with=exc))


def test_auth_error_tells_to_log_in(monkeypatch, capsys):
    failing(monkeypatch, AuthError("Session expired."))
    code, out, err = run(capsys, "logs")
    assert code == 1 and out == ""
    assert "Session expired." in err and "nanit login" in err
    assert "Traceback" not in err


def test_api_error(monkeypatch, capsys):
    failing(monkeypatch, ApiError("Could not reach Nanit"))
    code, _, err = run(capsys, "babies")
    assert code == 1 and err == "error: Could not reach Nanit\n"


def test_baby_not_found(monkeypatch, capsys):
    failing(monkeypatch, BabyNotFound("Several babies on this account: set NANIT_BABY"))
    code, _, err = run(capsys, "log", "diaper", "--kind", "wet")
    assert code == 1 and "NANIT_BABY" in err


def test_write_rejected_shows_status_and_detail_verbatim(monkeypatch, capsys):
    detail = '{"errors":{"feed_amount":"should be a number"}}'
    failing(monkeypatch, WriteRejected("Nanit rejected the entry (HTTP 422).", 422, detail))
    code, out, err = run(capsys, "log", "bottle", "--amount", "3oz")
    assert code == 1
    assert "Nanit rejected the entry" in err
    assert "HTTP status: 422" in err
    assert f"Nanit said: {detail}" in err
    assert "Traceback" not in err


def test_verbose_shows_traceback_and_info_logs(monkeypatch, capsys):
    class Chatty(FakeService):
        async def babies(self):
            logging.getLogger("nanit_logger").info("refreshing tokens")
            raise ApiError("boom")

    use(monkeypatch, Chatty())
    code, out, err = run(capsys, "-v", "babies")
    assert code == 1
    assert "refreshing tokens" in err
    assert "Traceback" in err and "boom" in err
    # and -v also works after the command name
    code, out, err = run(capsys, "babies", "-v")
    assert "refreshing tokens" in err


def test_default_hides_info_logs_and_traceback(monkeypatch, capsys):
    class Chatty(FakeService):
        async def babies(self):
            logging.getLogger("nanit_logger").info("refreshing tokens")
            raise ApiError("boom")

    use(monkeypatch, Chatty())
    code, out, err = run(capsys, "babies")
    assert "refreshing tokens" not in err and "Traceback" not in err


def test_bad_units_config_exits_2(monkeypatch, capsys):
    monkeypatch.setenv("NANIT_UNITS", "stone")
    code, _, err = run(capsys, "status")
    assert code == 2 and "NANIT_UNITS" in err


def test_no_command_and_help(capsys):
    code, _, err = run(capsys, )
    assert code == 2
    code, out, _ = run(capsys, "--help")
    assert code == 0 and "login" in out and "serve" in out


def test_entry_helper_roundtrip():
    # keeps the fakes import honest: the fake builds entries the CLI can compare against
    req = DiaperChange(at=NOW, kind="both")
    assert entry_from_request("u", "b", req).change_type == "mixed"
    assert WriteResult(dry_run=True).wire is None
