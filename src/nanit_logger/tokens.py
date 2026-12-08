"""The stored Nanit session: one small JSON document shared by the CLI, HTTP server and MCP server.

It holds the email, both tokens and when the session was made and last refreshed. By default
it is a local file, written atomically with 0600 permissions (the functions below); stores.py
wraps that file as a "store" and adds a second one for running on Vercel.

Nanit rotates the refresh token on every refresh, so two processes refreshing at once would
leave one holding a dead token: every refresh happens under the store's lock (for the file, an
exclusive flock on ``<session file>.lock``), re-reads the session inside the lock, and only
asks Nanit when the stored token really still needs it.
"""

from __future__ import annotations

import asyncio
import base64
import fcntl
import json
import logging
import os
import tempfile
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .errors import AuthError

log = logging.getLogger("nanit_logger")

# Refresh when the access token has less than this left (upstream's min_ttl).
REFRESH_MARGIN = timedelta(minutes=5)
# Upstream's assumed access token lifetime when the token is not a JWT.
FALLBACK_ACCESS_LIFETIME = timedelta(hours=1)

SESSION_EXPIRED = "Session expired. Run: nanit login"
NOT_LOGGED_IN = "Not logged in. Run: nanit login"


@dataclass(frozen=True)
class Session:
    email: str | None
    access_token: str
    refresh_token: str
    logged_in_at: datetime
    refreshed_at: datetime | None = None


def jwt_expiry(token: str) -> datetime | None:
    """The ``exp`` claim of a JWT as a UTC datetime, or None when the token is not a JWT."""
    try:
        _header, payload, _signature = token.split(".", 2)
        payload += "=" * (-len(payload) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload.encode()))
        return datetime.fromtimestamp(float(claims["exp"]), UTC)
    except (ValueError, KeyError, TypeError, OverflowError, OSError):
        return None


def access_deadline(session: Session) -> datetime:
    """When the access token expires: its JWT exp, else an hour after it was issued."""
    issued = session.refreshed_at or session.logged_in_at
    return jwt_expiry(session.access_token) or issued + FALLBACK_ACCESS_LIFETIME


def needs_refresh(session: Session, now: datetime | None = None) -> bool:
    """True when the access token expires within REFRESH_MARGIN."""
    return (now or datetime.now(UTC)) + REFRESH_MARGIN >= access_deadline(session)


def describe_expiry(session: Session) -> str:
    """One log line about both expiries. Never contains the tokens."""
    access = jwt_expiry(session.access_token)
    refresh = jwt_expiry(session.refresh_token)
    access_text = (
        f"access token expires {access.isoformat()}"
        if access
        else f"access token expiry unknown (assuming {access_deadline(session).isoformat()})"
    )
    refresh_text = (
        f"refresh token expires {refresh.isoformat()}"
        if refresh
        else "refresh token expiry unknown"
    )
    return f"{access_text}; {refresh_text}"


# --- The file ---------------------------------------------------------------------------


def _parse_time(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def load(path: Path) -> Session | None:
    """The stored session, or None when there is none or the file is unreadable."""
    try:
        return from_json(path.read_text(encoding="utf-8"))
    except OSError:
        return None


def from_json(text: str) -> Session | None:
    """The session in ``text``, or None when it is not a usable session document."""
    try:
        data = json.loads(text)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    access, refresh = data.get("access_token"), data.get("refresh_token")
    if not isinstance(access, str) or not isinstance(refresh, str) or not access or not refresh:
        return None
    email = data.get("email")
    return Session(
        email=email if isinstance(email, str) else None,
        access_token=access,
        refresh_token=refresh,
        logged_in_at=_parse_time(data.get("logged_in_at")) or datetime.now(UTC),
        refreshed_at=_parse_time(data.get("refreshed_at")),
    )


def _ensure_dir(directory: Path) -> None:
    """Create the session directory 0700. An existing directory is left as it is."""
    if not directory.exists():
        directory.mkdir(mode=0o700, parents=True)
        os.chmod(directory, 0o700)  # mkdir's mode is reduced by the umask


def to_json(session: Session) -> str:
    """The session as the JSON document that from_json reads."""
    data = asdict(session)
    for key in ("logged_in_at", "refreshed_at"):
        data[key] = data[key].isoformat() if data[key] else None
    return json.dumps(data, indent=2)


def save(path: Path, session: Session) -> None:
    """Write the session atomically: a 0600 temp file in the same directory, then os.replace."""
    _ensure_dir(path.parent)
    text = to_json(session)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    os.chmod(path, 0o600)


def delete(path: Path) -> bool:
    """Remove the session file. False when there was none. The lock file is left alone."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


@asynccontextmanager
async def locked(path: Path) -> AsyncIterator[None]:
    """Hold an exclusive flock on ``<path>.lock`` (shared by every process using this file).

    The wait happens in a thread so the event loop keeps running.
    """
    _ensure_dir(path.parent)
    lock_path = path.with_name(path.name + ".lock")
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        os.fchmod(fd, 0o600)
        await asyncio.to_thread(fcntl.flock, fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)  # closing releases the lock


# --- Refresh ----------------------------------------------------------------------------

RefreshCall = Callable[[str, str], Awaitable[tuple[str, str]]]


async def refresh(store: Any, stale: Session, call_nanit: RefreshCall) -> Session:
    """Return a session whose access token can be used, refreshing at most once across processes.

    ``store`` is where the session is kept (stores.FileStore or stores.BlobStore). ``stale``
    is the session the caller holds: its access token was just rejected or is about to
    expire. Inside the lock the session is read again. When it already holds a newer,
    unexpired access token (another process refreshed), that is returned without asking
    Nanit. Otherwise ``call_nanit(access, refresh)`` rotates the pair and the store is updated.

    Raises AuthError(SESSION_EXPIRED) when Nanit says the session is dead; ApiError passes
    through, since throttling or an outage is not a reason to log in again.
    """
    async with store.lock():
        current = await store.load()
        if current is None:
            raise AuthError(NOT_LOGGED_IN)
        if current.access_token != stale.access_token and not needs_refresh(current):
            log.debug("Using tokens another process refreshed")
            return current
        try:
            access, refresh_token = await call_nanit(current.access_token, current.refresh_token)
        except AuthError as err:
            # The Vercel Blob store has no lock across machines: another one may have
            # refreshed between our read and our call. If so, its tokens are the live ones.
            latest = await store.load()
            if latest is not None and latest.refresh_token != current.refresh_token:
                log.info("Another machine refreshed the Nanit tokens first; using those")
                return latest
            lasted = datetime.now(UTC) - current.logged_in_at
            last = current.refreshed_at.isoformat() if current.refreshed_at else "never"
            # A warning, so it shows without -v: this is how often a new login is needed.
            log.warning(
                "Nanit session ended (%s): "
                "it lasted %s since login (logged in %s, last refresh %s)",
                err,
                _round(lasted),
                current.logged_in_at.isoformat(),
                last,
            )
            raise AuthError(SESSION_EXPIRED) from None
        new = replace(
            current,
            access_token=access,
            refresh_token=refresh_token,
            refreshed_at=datetime.now(UTC),
        )
        await store.save(new)
    log.info(
        "Refreshed Nanit tokens (session age %s): %s",
        _round(new.refreshed_at - new.logged_in_at),
        describe_expiry(new),
    )
    return new


def _round(delta: timedelta) -> timedelta:
    return timedelta(seconds=round(delta.total_seconds()))
