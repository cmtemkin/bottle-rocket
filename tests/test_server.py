"""The HTTP server, tested with FastAPI's TestClient and an in-memory FakeService."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fakes import ROBIN, FakeService
from fastapi.testclient import TestClient

from nanit_logger import server
from nanit_logger.config import load_config
from nanit_logger.errors import (
    ApiError,
    AuthError,
    BabyNotFound,
    WriteRejected,
    WriteUnconfirmed,
)
from nanit_logger.models import BottleFeed, DiaperChange, Entry, Nursing
from nanit_logger.units import OZ_TO_ML

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 5, 18, 2, 30, tzinfo=TZ)
TOKEN = "correct-horse-battery-staple"
AUTH = {"Authorization": f"Bearer {TOKEN}"}

# Every response the tests see, so the last test can check that each has a message.
SEEN: list[tuple[str, int, object]] = []


def make_config(token=TOKEN):
    return load_config(
        {
            "NANIT_ENV_FILE": "/nonexistent",
            "NANIT_SERVER_TOKEN": token or "",
            "NANIT_TZ": "America/New_York",
        }
    )


@pytest.fixture
def fake():
    return FakeService(make_config())


@pytest.fixture(autouse=True)
def pinned_now(monkeypatch):
    monkeypatch.setattr(server, "_now", lambda tz: NOW.astimezone(tz))


@pytest.fixture
def client(fake):
    app = server.create_app(make_config(), service_factory=lambda config: fake)
    test_client = TestClient(app)
    original = test_client.request

    def recording(method, url, **kwargs):
        response = original(method, url, **kwargs)
        SEEN.append((f"{method} {url}", response.status_code, response.json()))
        return response

    test_client.request = recording
    return test_client


def post_log(client, text="bottle 3 ounces", **extra):
    return client.post("/log", json={"text": text, **extra}, headers=AUTH)


def ago(**kw):
    return (NOW - timedelta(**kw)).astimezone(UTC)


# --- app construction and auth ------------------------------------------------------------


@pytest.mark.parametrize("token", [None, "", "short-token"])
def test_app_refuses_to_build_without_a_proper_token(token):
    with pytest.raises(ValueError, match="NANIT_SERVER_TOKEN"):
        server.create_app(make_config(token))


def test_missing_wrong_and_right_token(client, fake):
    body = {"text": "bottle 3 ounces"}
    for headers in (
        {},
        {"Authorization": "Bearer wrong"},
        {"Authorization": TOKEN},
        {"Authorization": "Basic " + TOKEN},
    ):
        response = client.post("/log", json=body, headers=headers)
        assert response.status_code == 401
        assert response.json() == {"ok": False, "message": "Unauthorized."}
    assert fake.logged == []
    assert client.post("/log", json=body, headers=AUTH).status_code == 200


def test_unauthorised_request_with_a_bad_body_is_still_401(client):
    assert client.post("/log", json={}).status_code == 401
    # not even parsed: malformed JSON without the token is 401, not 422
    broken = client.post("/log", content=b"{not json", headers={"Content-Type": "application/json"})
    assert broken.status_code == 401


def test_unknown_paths_need_the_token_too(client):
    assert client.get("/nope").status_code == 401
    assert client.get("/nope", headers=AUTH).status_code == 404


def test_non_boolean_flags_get_a_message_about_the_flags(client, fake):
    response = client.post("/log", json={"text": "bottle 3 ounces", "dry_run": "true"}, headers=AUTH)
    assert response.status_code == 422
    assert response.json()["message"] == "dry_run and test must be true or false."
    assert fake.logged == []


def test_summary_needs_the_token(client):
    assert client.get("/summary").status_code == 401
    assert client.get("/summary", headers=AUTH).status_code == 200


def test_health_is_open_and_minimal(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_docs_are_off(client):
    for path in ("/docs", "/redoc", "/openapi.json"):
        response = client.get(path, headers=AUTH)
        assert response.status_code == 404
        assert isinstance(response.json()["message"], str)


def test_unknown_path_and_wrong_method_are_json_sentences(client):
    assert client.get("/nope", headers=AUTH).status_code == 404
    response = client.get("/log", headers=AUTH)
    assert response.status_code == 405
    assert isinstance(response.json()["message"], str)


def test_nothing_else_is_exposed(client):
    for path in ("/delete", "/export", "/raw", "/entries"):
        assert client.post(path, json={}, headers=AUTH).status_code == 404


# --- /log success ---------------------------------------------------------------------------


def test_log_bottle(client, fake):
    response = post_log(client, "bottle 3 ounces")
    assert response.status_code == 200
    body = response.json()
    assert body == {
        "ok": True,
        "message": "Logged a 3 oz bottle at 6:02 PM.",
        "entry_id": "fake-1",
        "dry_run": False,
    }
    [request] = fake.logged
    assert isinstance(request, BottleFeed)
    assert request.at == NOW
    assert request.amount_ml == pytest.approx(3 * OZ_TO_ML)
    assert request.note is None


def test_log_nursing(client, fake):
    response = post_log(client, "nursed left 10 minutes")
    assert response.status_code == 200
    assert response.json()["message"].startswith("Logged nursing, left side")
    [request] = fake.logged
    assert isinstance(request, Nursing)
    assert request.left_duration_s == 600
    assert request.at == NOW - timedelta(minutes=10)  # spoken afterwards: started 10 min ago


def test_log_diaper(client, fake):
    response = post_log(client, "wet diaper")
    assert response.json()["message"] == "Logged a wet diaper at 6:02 PM."
    [request] = fake.logged
    assert isinstance(request, DiaperChange)
    assert request.kind == "wet"
    assert request.at == NOW


def test_relative_time(client, fake):
    response = post_log(client, "bottle 3 ounces 10 minutes ago")
    assert response.json()["message"] == "Logged a 3 oz bottle at 5:52 PM."
    assert fake.logged[0].at == NOW - timedelta(minutes=10)


def test_now_is_taken_once_per_request(monkeypatch, client, fake):
    calls = []

    def counting(tz):
        calls.append(tz)
        return NOW.astimezone(tz)

    monkeypatch.setattr(server, "_now", counting)
    post_log(client, "bottle 3 ounces")
    assert len(calls) == 1


def test_dry_run_writes_nothing(client, fake):
    response = post_log(client, "bottle 3 ounces", dry_run=True)
    assert response.status_code == 200
    body = response.json()
    assert body["message"] == "Dry run: would log a 3 oz bottle at 6:02 PM."
    assert body["dry_run"] is True
    assert body["entry_id"] is None
    assert fake.logged == []


def test_test_flag_sets_the_note(client, fake):
    post_log(client, "wet diaper", test=True)
    assert fake.logged[0].note == "TEST"


def test_dry_run_and_test_are_optional_and_default_off(client, fake):
    post_log(client, "wet diaper")
    assert fake.logged[0].note is None


# --- /log failures ----------------------------------------------------------------------------


def test_parser_rejection_is_422_with_the_reason(client, fake):
    response = post_log(client, "bottle")
    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False
    assert body["message"].startswith("How much?")
    assert fake.logged == []


def test_mixed_sentence_is_rejected(client, fake):
    response = post_log(client, "bottle 3 ounces and a wet diaper")
    assert response.status_code == 422
    assert fake.logged == []


@pytest.mark.parametrize(
    "payload",
    [{}, {"text": ""}, {"dry_run": True}, {"text": 5}, {"text": None}, {"text": ["a"]}],
)
def test_missing_empty_or_mistyped_text(client, fake, payload):
    response = client.post("/log", json=payload, headers=AUTH)
    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False
    assert isinstance(body["message"], str) and body["message"]
    assert "detail" not in body
    assert fake.logged == []


def test_blank_text_is_a_parser_rejection(client, fake):
    response = post_log(client, "   ")
    assert response.status_code == 422
    assert fake.logged == []


def test_overlong_text(client, fake):
    response = post_log(client, "bottle 3 ounces " + "x" * 500)
    assert response.status_code == 422
    assert "too long" in response.json()["message"]
    assert fake.logged == []


def test_text_of_exactly_the_limit_is_read(client, fake):
    response = post_log(client, "a" * 500)  # long but within bounds: parser says it didn't understand
    assert response.status_code == 422
    assert "too long" not in response.json()["message"]


def test_wrong_flag_types_are_rejected_not_guessed(client, fake):
    response = post_log(client, "wet diaper", dry_run="yes")
    assert response.status_code == 422
    assert fake.logged == []


def test_invalid_json_body(client):
    response = client.post(
        "/log", content=b"{not json", headers={**AUTH, "Content-Type": "application/json"}
    )
    assert response.status_code == 422
    assert isinstance(response.json()["message"], str)


@pytest.mark.parametrize(
    ("error", "status", "message"),
    [
        (
            AuthError("x"),
            503,
            "The Nanit session has expired. Sign in again: on this server's home page, or with nanit login on the Mac.",
        ),
        (
            WriteRejected("bad", 422, "secret detail from nanit"),
            502,
            "Nanit refused the entry. Nothing was logged. Trying again will not help.",
        ),
        (BabyNotFound("Several babies on this account: set NANIT_BABY"), 500, None),
        (ApiError("timeout"), 502, "Could not reach Nanit. Nothing was logged."),
        # sent, no clear answer: it must not claim nothing was logged (a retry could duplicate)
        (WriteUnconfirmed("timeout after sending"), 502, "I could not confirm that with Nanit. Check the Nanit app before trying again."),
        (RuntimeError("boom"), 500, "Something went wrong. Nothing was logged."),
    ],
)
def test_error_mapping(client, fake, error, status, message):
    fake.fail_with = error
    response = post_log(client, "bottle 3 ounces")
    assert response.status_code == status
    body = response.json()
    assert body["ok"] is False
    assert isinstance(body["message"], str) and body["message"]
    if message:
        assert body["message"] == message
    else:
        assert body["message"] == str(error)
    assert "logged at" not in body["message"].lower()
    assert "Logged" not in body["message"]
    assert "secret detail" not in response.text
    assert fake.logged == []


def test_write_rejection_details_go_to_the_log_only(client, fake, caplog):
    fake.fail_with = WriteRejected("bad", 422, "secret detail from nanit")
    with caplog.at_level("INFO", logger="nanit_logger"):
        post_log(client, "bottle 3 ounces")
    assert "422" in caplog.text and "secret detail from nanit" in caplog.text


def test_unexpected_error_logs_a_traceback(client, fake, caplog):
    fake.fail_with = RuntimeError("boom")
    with caplog.at_level("INFO", logger="nanit_logger"):
        post_log(client, "bottle 3 ounces")
    assert "Traceback" in caplog.text or any(r.exc_info for r in caplog.records)


def test_one_info_line_per_log_request_and_no_token(client, caplog):
    with caplog.at_level("INFO", logger="nanit_logger"):
        post_log(client, "bottle 3 ounces")
    lines = [r for r in caplog.records if r.name == "nanit_logger" and r.levelname == "INFO"]
    assert len(lines) == 1
    assert "bottle 3 ounces" in lines[0].getMessage()
    assert TOKEN not in caplog.text


def test_a_fresh_service_is_opened_per_request(fake):
    opened = []

    def factory(config):
        opened.append(1)
        return fake

    client = TestClient(server.create_app(make_config(), service_factory=factory))
    client.post("/log", json={"text": "wet diaper"}, headers=AUTH)
    client.post("/log", json={"text": "wet diaper"}, headers=AUTH)
    client.post("/log", json={"text": "wet diaper"}, headers={})  # unauthorised: none opened
    assert len(opened) == 2


# --- /summary ---------------------------------------------------------------------------------


def seeded(*entries):
    return FakeService(make_config(), entries=list(entries))


def entry(uid, type_, when, **kw):
    return Entry(uid=uid, type=type_, time=when, baby_uid=ROBIN.uid, **kw)


def test_summary_content():
    fake = seeded(
        entry("b1", "bottle_feed", ago(hours=1, minutes=10), feed_amount_ml=3 * OZ_TO_ML),
        entry("n1", "nursing", ago(hours=5), left_duration_s=600),
        entry("d1", "diaper_change", ago(minutes=25), change_type="mixed"),
        entry("d2", "diaper_change", ago(hours=3), change_type="pee"),
    )
    client = TestClient(server.create_app(make_config(), service_factory=lambda config: fake))
    response = client.get("/summary", headers=AUTH)
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["message"].startswith("Last feed: 3 oz bottle at 4:52 PM, 1 hour 10 minutes ago.")
    assert (body["feeds_24h"], body["diapers_24h"]) == (2, 2)
    assert (body["wet_24h"], body["dirty_24h"]) == (2, 1)
    assert body["bottle_ml_24h"] == pytest.approx(3 * OZ_TO_ML)
    assert (body["feeds_today"], body["diapers_today"]) == (2, 2)
    assert (body["wet_today"], body["dirty_today"]) == (2, 1)
    assert body["last_feed"]["type"] == "bottle"
    assert body["last_feed"]["description"] == "3 oz bottle"
    assert body["last_feed"]["minutes_ago"] == 70
    assert body["last_feed"]["time"] == "2026-12-05T16:52:30-05:00"
    assert body["last_diaper"]["description"] == "wet and dirty diaper"
    assert body["last_diaper"]["minutes_ago"] == 25


def test_summary_with_nothing_logged():
    fake = seeded()
    client = TestClient(server.create_app(make_config(), service_factory=lambda config: fake))
    body = client.get("/summary", headers=AUTH).json()
    assert body["ok"] is True
    assert body["last_feed"] is None and body["last_diaper"] is None
    assert body["feeds_24h"] == 0
    assert "Nothing logged in the last 24 hours." in body["message"]


def test_summary_errors(client, fake):
    fake.fail_with = ApiError("down")
    response = client.get("/summary", headers=AUTH)
    assert response.status_code == 502
    assert response.json() == {"ok": False, "message": "Could not reach Nanit."}
    fake.fail_with = AuthError("x")
    response = client.get("/summary", headers=AUTH)
    assert response.status_code == 503
    fake.fail_with = RuntimeError("boom")
    assert client.get("/summary", headers=AUTH).status_code == 500


# --- run ----------------------------------------------------------------------------------------


def test_run_warns_when_not_local(monkeypatch, caplog):
    calls = []
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kw: calls.append(kw))
    with caplog.at_level("WARNING", logger="nanit_logger"):
        server.run(make_config(), host="0.0.0.0", port=9000)
    assert calls[0]["host"] == "0.0.0.0" and calls[0]["port"] == 9000
    assert "reachable from the network" in caplog.text
    assert TOKEN not in caplog.text


def test_run_defaults_to_config_and_is_quiet_on_localhost(monkeypatch, caplog):
    calls = []
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kw: calls.append(kw))
    config = make_config()
    with caplog.at_level("WARNING", logger="nanit_logger"):
        server.run(config)
    assert (calls[0]["host"], calls[0]["port"]) == (config.server_host, config.server_port)
    assert caplog.text == ""


def test_run_refuses_without_a_token(monkeypatch):
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kw: pytest.fail("must not listen"))
    with pytest.raises(ValueError):
        server.run(make_config(None))


# --- every response has a message -----------------------------------------------------------


def test_every_response_in_this_file_has_a_string_message():
    assert SEEN, "run the whole file so responses are collected"
    for label, status, body in SEEN:
        assert isinstance(body, dict), (label, status)
        if label.endswith("/health"):
            continue  # the one endpoint that is {"ok": true} and nothing else
        assert isinstance(body.get("message"), str) and body["message"], (label, status, body)
        if status != 200:
            assert body["ok"] is False
