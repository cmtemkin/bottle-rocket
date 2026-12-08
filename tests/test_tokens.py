"""The session file and the cross-process refresh guard."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import time
from datetime import UTC, datetime, timedelta

import pytest
from nanit_server import make_jwt

from nanit_logger import tokens
from nanit_logger.errors import ApiError, AuthError
from nanit_logger.stores import FileStore


def session(access: str, refresh: str = "r1", **kw) -> tokens.Session:
    return tokens.Session(
        email="parent@example.com",
        access_token=access,
        refresh_token=refresh,
        logged_in_at=kw.pop("logged_in_at", datetime.now(UTC) - timedelta(days=2)),
        **kw,
    )


def mode(path) -> int:
    return stat.S_IMODE(os.stat(path).st_mode)


def test_save_is_0600_in_0700_dir_and_round_trips(tmp_path):
    path = tmp_path / "new" / "dir" / "session.json"
    s = session(make_jwt(time.time() + 3600), refreshed_at=datetime.now(UTC))
    tokens.save(path, s)
    assert mode(path) == 0o600
    assert mode(path.parent) == 0o700
    assert tokens.load(path) == s
    data = json.loads(path.read_text())
    assert set(data) == {"email", "access_token", "refresh_token", "logged_in_at", "refreshed_at"}
    assert [p.name for p in path.parent.iterdir()] == ["session.json"]  # no temp file left


def test_save_tightens_an_existing_loose_file(tmp_path):
    path = tmp_path / "session.json"
    path.write_text("{}")
    os.chmod(path, 0o644)
    tokens.save(path, session("a"))
    assert mode(path) == 0o600


def test_load_missing_or_garbage_is_none(tmp_path):
    assert tokens.load(tmp_path / "none.json") is None
    (tmp_path / "bad.json").write_text("not json")
    assert tokens.load(tmp_path / "bad.json") is None
    (tmp_path / "partial.json").write_text('{"access_token": "a"}')
    assert tokens.load(tmp_path / "partial.json") is None


def test_delete(tmp_path):
    path = tmp_path / "session.json"
    assert tokens.delete(path) is False
    tokens.save(path, session("a"))
    assert tokens.delete(path) is True and not path.exists()


def test_jwt_expiry():
    exp = time.time() + 1234
    assert tokens.jwt_expiry(make_jwt(exp)) == datetime.fromtimestamp(exp, UTC)
    assert tokens.jwt_expiry("opaque-token") is None
    assert tokens.jwt_expiry("a.b.c") is None


def test_needs_refresh_uses_jwt_exp_or_one_hour_fallback():
    assert tokens.needs_refresh(session(make_jwt(time.time() + 60)))
    assert not tokens.needs_refresh(session(make_jwt(time.time() + 3600)))
    now = datetime.now(UTC)
    assert not tokens.needs_refresh(session("opaque", refreshed_at=now))
    assert tokens.needs_refresh(session("opaque", refreshed_at=now - timedelta(minutes=56)))


class Counter:
    def __init__(self, error: Exception | None = None) -> None:
        self.calls: list[tuple[str, str]] = []
        self.error = error

    async def __call__(self, access: str, refresh: str) -> tuple[str, str]:
        self.calls.append((access, refresh))
        await asyncio.sleep(0.05)  # long enough for a racing caller to queue up
        if self.error:
            raise self.error
        n = len(self.calls)
        return make_jwt(time.time() + 3600, n=n), f"rotated-{n}"


def test_refresh_rotates_and_saves(tmp_path, caplog):
    path = tmp_path / "session.json"
    stale = session(make_jwt(time.time() + 10), "r1")
    tokens.save(path, stale)
    call = Counter()
    with caplog.at_level(logging.INFO, logger="nanit_logger"):
        new = asyncio.run(tokens.refresh(FileStore(path), stale, call))
    assert call.calls == [(stale.access_token, "r1")]
    assert new.refresh_token == "rotated-1" and new.refreshed_at is not None
    assert tokens.load(path) == new
    assert mode(path) == 0o600
    text = caplog.text
    assert "access token expires" in text and "refresh token expiry unknown" in text
    assert new.access_token not in text and "rotated-1" not in text


def test_stale_copy_uses_newer_file_without_rotating(tmp_path):
    """Process A holds an old copy; process B already refreshed and wrote the file."""
    path = tmp_path / "session.json"
    stale = session(make_jwt(time.time() - 10), "r1")  # what A has in memory
    newer = session(make_jwt(time.time() + 3600), "r2", refreshed_at=datetime.now(UTC))
    tokens.save(path, newer)  # what B wrote
    call = Counter()
    got = asyncio.run(tokens.refresh(FileStore(path), stale, call))
    assert call.calls == []  # A never presents the dead refresh token r1
    assert got == newer


def test_newer_file_that_is_itself_expiring_is_refreshed(tmp_path):
    path = tmp_path / "session.json"
    stale = session(make_jwt(time.time() - 10), "r1")
    newer = session(make_jwt(time.time() + 30), "r2")
    tokens.save(path, newer)
    call = Counter()
    asyncio.run(tokens.refresh(FileStore(path), stale, call))
    assert call.calls == [(newer.access_token, "r2")]


def test_concurrent_refreshes_rotate_once(tmp_path):
    """Two callers with the same stale copy: the flock serialises them, only one rotates."""
    path = tmp_path / "session.json"
    stale = session(make_jwt(time.time() + 10), "r1")
    tokens.save(path, stale)
    call = Counter()

    async def main():
        return await asyncio.gather(
            tokens.refresh(FileStore(path), stale, call), tokens.refresh(FileStore(path), stale, call)
        )

    first, second = asyncio.run(main())
    assert len(call.calls) == 1
    assert first == second == tokens.load(path)


def test_dead_refresh_token_raises_session_expired_and_logs_age(tmp_path, caplog):
    path = tmp_path / "session.json"
    stale = session(make_jwt(time.time() - 10), "r1")
    tokens.save(path, stale)
    with caplog.at_level(logging.INFO, logger="nanit_logger"):
        with pytest.raises(AuthError, match="Session expired. Run: nanit login"):
            asyncio.run(tokens.refresh(FileStore(path), stale, Counter(AuthError("Refresh token expired"))))
    assert "lasted 2 days" in caplog.text
    assert tokens.load(path) == stale  # left for `nanit login` to replace


def test_transient_refresh_failure_is_not_auth(tmp_path):
    path = tmp_path / "session.json"
    stale = session(make_jwt(time.time() - 10))
    tokens.save(path, stale)
    with pytest.raises(ApiError):
        asyncio.run(tokens.refresh(FileStore(path), stale, Counter(ApiError("HTTP 503"))))


def test_refresh_without_session_file(tmp_path):
    with pytest.raises(AuthError, match="nanit login"):
        asyncio.run(tokens.refresh(FileStore(tmp_path / "s.json"), session("a"), Counter()))
