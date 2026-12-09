"""The self-setup server (selfsetup.py): sign in on its home page, then use it like the usual one.

Runs against the fake Nanit (nanit_server.py) with the session and settings in files.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading

import nanit_server
import pytest
from fastapi.testclient import TestClient
from nanit_server import EMAIL, MFA_CODE, MFA_TOKEN, PASSWORD, FakeNanit, make_config, serve

from nanit_logger import selfsetup
from nanit_logger.config import load_config

MCP_HEADERS = {"Accept": "application/json, text/event-stream"}


@pytest.fixture
def nanit():
    """A fake Nanit on its own thread, so the app under test can call it. Yields (fake, url)."""
    fake = FakeNanit(mfa=True)
    started, stop, box = threading.Event(), threading.Event(), {}

    async def main():
        async with serve(fake) as base:
            box["base"] = base
            started.set()
            while not stop.is_set():
                await asyncio.sleep(0.02)

    thread = threading.Thread(target=lambda: asyncio.run(main()), daemon=True)
    thread.start()
    assert started.wait(5)
    yield fake, box["base"]
    stop.set()
    thread.join(5)


@pytest.fixture
def client(nanit, tmp_path):
    return TestClient(selfsetup.create_selfsetup_app(make_config(tmp_path, nanit[1])))


def sign_in(client, email=EMAIL, password=PASSWORD, code=MFA_CODE, **more):
    first = client.post("/setup/signin", json={"email": email, "password": password, **more})
    if not first.json().get("need_code"):
        return first
    body = {"email": email, "password": password, "mfa_token": first.json()["mfa_token"], "code": code}
    return client.post("/setup/signin", json={**body, **more})


def test_home_page_and_status_before_anyone_signs_in(client):
    page = client.get("/")
    assert page.status_code == 200 and "Sign in with your Nanit account" in page.text
    assert page.headers["cache-control"] == "no-store" and page.headers["x-frame-options"] == "DENY"
    assert client.get("/setup/status").json() == {
        "ok": True, "message": "", "storage": True, "set_up": False, "units": None,
    }  # fmt: skip
    assert client.get("/health").json() == {"ok": True}


def test_nothing_else_answers_before_setup(client):
    assert client.get("/summary").status_code == 404
    assert "not set up yet" in client.get("/summary").json()["message"]
    listed = client.post("/mcp/" + "x" * 48, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert listed.status_code == 404 and "not set up" not in listed.text


def test_sign_in_with_a_code_claims_the_copy_and_everything_works(client, nanit, tmp_path, caplog):
    fake, _ = nanit
    with caplog.at_level(logging.INFO):
        first = client.post("/setup/signin", json={"email": EMAIL, "password": PASSWORD})
        assert first.json()["need_code"] is True and first.json()["mfa_token"] == MFA_TOKEN
        done = sign_in(client, tz="America/Chicago", units="ml").json()
    assert done["ok"] and done["tz"] == "America/Chicago" and done["units"] == "ml"
    assert done["babies"] == [{"uid": "baby-1", "name": "Robin"}]
    secret = done["connector_url"].rsplit("/", 1)[1]
    assert done["connector_url"] == f"http://testserver/mcp/{secret}" and len(secret) >= 40
    assert len(done["voice_token"]) >= 40 and done["voice_token"] != secret

    # the password is nowhere: not in the files, not in the logs
    stored = "".join(p.read_text() for p in (tmp_path / "cfg").iterdir())
    assert PASSWORD not in stored and PASSWORD not in caplog.text
    assert secret not in caplog.text and done["voice_token"] not in caplog.text
    settings = json.loads((tmp_path / "cfg" / "settings.json").read_text())
    assert settings["owner_email"] == EMAIL and settings["mcp_secret"] == secret
    assert (tmp_path / "cfg" / "settings.json").stat().st_mode & 0o077 == 0

    # the ordinary server now answers, with the secrets this copy made for itself
    assert client.get("/setup/status").json()["set_up"] is True
    assert client.get("/summary").status_code == 401
    summary = client.get("/summary", headers={"Authorization": f"Bearer {done['voice_token']}"})
    assert summary.status_code == 200 and "No feeds" in summary.json()["message"]
    listed = client.post(
        done["connector_url"], json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=MCP_HEADERS
    )
    assert listed.status_code == 200 and len(listed.json()["result"]["tools"]) == 11
    wrong = client.post("/mcp/" + "x" * 48, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
    assert wrong.status_code == 404

    logged = client.post(
        "/log", json={"text": "bottle 35 ml"}, headers={"Authorization": f"Bearer {done['voice_token']}"}
    )
    assert logged.json()["message"].startswith("Logged a 35 ml bottle")
    assert fake.calendar["baby-1"][0]["feed_amount"] == 35.0


def test_signing_in_again_keeps_the_same_address(client):
    first = sign_in(client).json()
    again = sign_in(client, units="ml").json()
    assert again["connector_url"] == first["connector_url"]
    assert again["voice_token"] == first["voice_token"] and again["units"] == "ml"


def test_another_family_cannot_take_over_a_claimed_copy(client, nanit, tmp_path, monkeypatch):
    fake, _ = nanit
    first = sign_in(client).json()
    session_before = (tmp_path / "cfg" / "session.json").read_text()
    wrong = client.post("/setup/signin", json={"email": "other@example.com", "password": "x"})
    assert wrong.status_code == 401 and "connector_url" not in wrong.json()

    # a real Nanit account that signs in fine but has a different baby
    monkeypatch.setattr(nanit_server, "EMAIL", "stranger@example.com")
    fake.babies = [{"uid": "someone-elses-baby", "name": "Sam"}]
    refused = sign_in(client, email="stranger@example.com")
    assert refused.status_code == 403 and "different Nanit account" in refused.json()["message"]
    assert "connector_url" not in refused.json()
    assert (tmp_path / "cfg" / "session.json").read_text() == session_before

    # the same family under a new email (changed email, or the other parent) gets in
    monkeypatch.setattr(nanit_server, "EMAIL", "new-address@example.com")
    fake.babies = [{"uid": "baby-1", "name": "Robin"}]
    moved = sign_in(client, email="new-address@example.com").json()
    assert moved["ok"] and moved["connector_url"] == first["connector_url"]


def test_a_changed_password_just_needs_signing_in_again(client, monkeypatch):
    first = sign_in(client).json()
    monkeypatch.setattr(nanit_server, "PASSWORD", "a brand new password")
    assert sign_in(client).status_code == 401  # the old one no longer works
    again = sign_in(client, password="a brand new password").json()
    assert again["ok"] and again["connector_url"] == first["connector_url"]


def test_wrong_password_or_code_shows_nothing_and_is_slowed_down(client):
    wrong = client.post("/setup/signin", json={"email": EMAIL, "password": "nope"})
    assert wrong.status_code == 401 and "connector_url" not in wrong.json()
    assert sign_in(client, code="000000").status_code == 401
    assert client.get("/setup/status").json()["set_up"] is False
    for _ in range(selfsetup.MAX_FAILED_SIGN_INS):
        client.post("/setup/signin", json={"email": EMAIL, "password": "nope"})
    assert client.post("/setup/signin", json={"email": EMAIL, "password": PASSWORD}).status_code == 429


def test_options_need_the_voice_token(client):
    done = sign_in(client).json()
    assert client.post("/setup/options", json={"units": "ml"}).status_code == 401
    token = {"Authorization": f"Bearer {done['voice_token']}"}
    assert client.post("/setup/options", json={"tz": "Mars/Olympus"}, headers=token).status_code == 422
    saved = client.post("/setup/options", json={"units": "ml", "baby": "baby-1"}, headers=token).json()
    assert saved["ok"] and saved["units"] == "ml" and saved["baby"] == "baby-1"
    # changed later: the status shows it and read-backs use it straight away
    assert client.get("/setup/status").json()["units"] == "ml"
    client.post("/log", json={"text": "bottle 1 ounce"}, headers=token)
    assert "30 ml bottle" in client.get("/summary", headers=token).json()["message"]
    back = client.post("/setup/options", json={"units": "oz"}, headers=token).json()
    assert back["units"] == "oz"
    assert "1 oz bottle" in client.get("/summary", headers=token).json()["message"]


def test_a_copy_without_storage_says_how_to_fix_it():
    env = {"NANIT_ENV_FILE": "/nonexistent", "NANIT_SESSION_STORE": "vercel-blob"}
    client = TestClient(selfsetup.create_selfsetup_app(load_config(env)))
    status = client.get("/setup/status").json()
    assert status["storage"] is False and "Blob store" in status["message"]
    refused = client.post("/setup/signin", json={"email": EMAIL, "password": PASSWORD})
    assert refused.status_code == 503


def test_the_page_offers_siri_with_the_two_values_the_shortcuts_ask_for():
    from nanit_logger.setup_page import PAGE

    assert "Add it to Siri" in PAGE
    assert 'id="voiceaddr"' in PAGE and 'id="voicetoken"' in PAGE
    assert "shortcuts/share/Log%20Baby.shortcut" in PAGE
    assert "shortcuts/share/Baby%20Summary.shortcut" in PAGE
    # filled in only after sign-in, from the sign-in answer
    assert '$("voicetoken").textContent = data.voice_token;' in PAGE
    assert PAGE.index('id="voicetoken"') > PAGE.index('id="done"')
