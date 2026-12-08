"""Login and session status for the CLI."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from . import tokens
from .api import NanitApi
from .stores import open_store
from .config import Config
from .errors import MfaRequired
from .net import new_session

log = logging.getLogger("nanit_logger")


@dataclass(frozen=True)
class SessionInfo:
    """What is known about the stored session. Never contains the tokens themselves."""

    email: str | None
    location: str  # where the session is kept: the file path, or the Vercel Blob store
    logged_in_at: datetime | None  # when `nanit login` last succeeded
    refreshed_at: datetime | None  # when the tokens were last rotated
    access_expires_at: datetime | None  # None when the token does not say
    refresh_expires_at: datetime | None  # None when the token does not say


async def login(
    config: Config, email: str, password: str, get_mfa_code: Callable[[], str]
) -> SessionInfo:
    """Sign in, asking ``get_mfa_code`` for the code only when Nanit requires one.

    Stores the session in the configured store (by default the 0600 file
    ``config.token_file``) and returns its SessionInfo.
    Raises AuthError on wrong credentials or a wrong code, ApiError when Nanit is unreachable.
    The password is used for this call only and is never stored or logged.
    """
    store = open_store(config)  # before asking Nanit: a bad store setting should fail first
    async with new_session() as http:
        api = NanitApi(http, config.api_base)
        try:
            pair = await api.login(email, password)
        except MfaRequired as needed:
            pair = await api.login_mfa(email, password, needed.mfa_token, get_mfa_code())
    session = tokens.Session(
        email=email,
        access_token=pair.access_token,
        refresh_token=pair.refresh_token,
        logged_in_at=datetime.now(UTC),
    )
    async with store.lock():
        await store.save(session)
    log.info("Logged in to Nanit: %s", tokens.describe_expiry(session))
    return _info(store.label, session)


def _info(location: str, session: tokens.Session) -> SessionInfo:
    return SessionInfo(
        email=session.email,
        location=location,
        logged_in_at=session.logged_in_at,
        refreshed_at=session.refreshed_at,
        access_expires_at=tokens.jwt_expiry(session.access_token),
        refresh_expires_at=tokens.jwt_expiry(session.refresh_token),
    )


async def session_info(config: Config) -> SessionInfo | None:
    """Describe the stored session, or None when there is none. Never calls Nanit."""
    store = open_store(config)
    session = await store.load()
    return None if session is None else _info(store.label, session)


async def logout(config: Config) -> bool:
    """Delete the stored session. Returns False when there was none."""
    return await open_store(config).delete()
