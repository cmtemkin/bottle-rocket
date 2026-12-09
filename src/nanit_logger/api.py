"""A small async client for the Nanit cloud REST API: login, tokens, babies, calendar.

Adapted from aionanit/rest.py by wealthystudent (MIT; see LICENSE and NOTICE.md). The
endpoints, headers, status handling and row-validation rules are upstream's; only the
camera, speaker and websocket parts are left out, and the result types are ours.

Nanit has no official API. Only calls that appear in upstream are made here. Write calls
(create/delete an entry) live in diary_api.py and nowhere else.

Error messages never contain tokens, passwords or URLs (a URL holds the baby's uid), and
aiohttp errors are not chained, because their text can quote the request URL.
"""

from __future__ import annotations

import json as json_module
import math
import re
import unicodedata
from datetime import UTC, date, datetime
from typing import Any, NamedTuple

import aiohttp

from .errors import ApiError, AuthError, MfaRequired
from .models import Baby, Entry, MedicationInfo

# Headers required by the Nanit API (upstream: NANIT_API_HEADERS). The API rejects requests
# without nanit-api-version (especially with MFA on) and may reject a non-mobile User-Agent.
NANIT_API_HEADERS: dict[str, str] = {
    "nanit-api-version": "1",
    "User-Agent": "Nanit/767 CFNetwork/1498.700.2 Darwin/23.6.0",
}

TIMEOUT = aiohttp.ClientTimeout(total=15)

# Ceilings no real entry reaches (upstream): 100 litres and a week.
MAX_AMOUNT_ML = 100_000.0
MAX_DURATION_S = 7 * 24 * 3600.0
# Calendar times are Unix seconds; anything at or past this (year 2286) is not one.
_MAX_UNIX_SECONDS = 10_000_000_000
_MAX_COMMENT_LENGTH = 500
_MAX_NAME_LENGTH = 100
_MAX_ERROR_LENGTH = 120
# How much of a raw answer request() returns: enough for a validation message.
MAX_RESPONSE_TEXT = 4000
# Kinds and change types are kept only when they are a short lowercase token.
_TOKEN_RE = re.compile(r"[a-z][a-z0-9_]{0,31}")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_REMOVED_CATEGORIES = frozenset({"Cc", "Cf", "Cs"})

# The exceptions a request or a body read can raise that mean "Nanit not reached properly".
_TRANSPORT_ERRORS = (TimeoutError, aiohttp.ClientError, ValueError)


class TokenPair(NamedTuple):
    access_token: str
    refresh_token: str


# --- Row parsing (from upstream's _parse_baby, _parse_care_log, _parse_care_log_detail) ---


def _finite_number(value: Any) -> float | None:
    """Return value as a float when it is a finite number (not a bool), else None."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _measurement(row: dict[str, Any], key: str, ceiling: float) -> float | None:
    """The amount or duration under ``key``; None when missing, negative, absurd or not a number."""
    number = _finite_number(row.get(key))
    if number is None or number < 0 or number > ceiling:
        return None
    return number


def _unix_time(value: Any) -> datetime | None:
    """A UTC datetime from plausible Unix seconds, else None."""
    number = _finite_number(value)
    if number is None or not 0 < number < _MAX_UNIX_SECONDS:
        return None
    return datetime.fromtimestamp(number, UTC)


def _token(value: Any) -> str | None:
    return value if isinstance(value, str) and _TOKEN_RE.fullmatch(value) else None


def clean_text(value: Any, max_length: int) -> str | None:
    """Plain one-line text without control or format characters, or None when empty."""
    if not isinstance(value, str):
        return None
    kept = "".join(
        ch for ch in value if ch.isspace() or unicodedata.category(ch) not in _REMOVED_CATEGORIES
    )
    text = " ".join(kept.split())[:max_length].rstrip()
    return text or None


def _calendar_date(value: Any) -> date | None:
    """The date an ISO 8601 date or date-time string gives, else None."""
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        try:
            return datetime.fromisoformat(value).date()
        except ValueError:
            return None


def parse_baby(row: Any) -> Baby | None:
    """One /babies row, or None when it is not an object with a non-empty string uid."""
    if not isinstance(row, dict):
        return None
    uid = row.get("uid")
    if not isinstance(uid, str) or not uid:
        return None
    raw_name = row.get("name")
    name = _HTML_TAG_RE.sub("", raw_name) if isinstance(raw_name, str) else ""
    return Baby(
        uid=uid,
        name=clean_text(name, _MAX_NAME_LENGTH) or "",
        birth_date=_calendar_date(row.get("birthdate")),
    )


def parse_entry(row: Any, baby_uid: str) -> Entry | None:
    """One /calendar row, or None when it lacks a uid, a type token or a valid time.

    Unknown types pass through. A negative or absurd measurement reads as not logged.
    """
    if not isinstance(row, dict):
        return None
    uid = row.get("uid")
    kind = _token(row.get("type"))
    time = _unix_time(row.get("time"))
    if not isinstance(uid, str) or not uid or kind is None or time is None:
        return None
    # The end the row states, from end_ts before end_time; never worked out from a duration.
    raw_end = row.get("end_ts")
    end = _unix_time(row.get("end_time") if raw_end is None else raw_end)
    user = row.get("user") if isinstance(row.get("user"), dict) else {}
    return Entry(
        uid=uid,
        type=kind,
        time=time,
        baby_uid=baby_uid,
        change_type=_token(row.get("change_type")),
        feed_amount_ml=_measurement(row, "feed_amount", MAX_AMOUNT_ML),
        left_duration_s=_measurement(row, "left_duration", MAX_DURATION_S),
        right_duration_s=_measurement(row, "right_duration", MAX_DURATION_S),
        left_amount_ml=_measurement(row, "left_amount", MAX_AMOUNT_ML),
        right_amount_ml=_measurement(row, "right_amount", MAX_AMOUNT_ML),
        duration_s=_measurement(row, "duration", MAX_DURATION_S),
        end_time=end if end is not None and end >= time else None,
        medication_name=clean_text(row.get("medication_name"), _MAX_NAME_LENGTH),
        dose_amount=_measurement(row, "amount", MAX_AMOUNT_ML) if kind == "medication" else None,
        dose_unit=_token(row.get("unit")) if kind == "medication" else None,
        reaction=_token(row.get("reaction")) if kind == "solids" else None,
        comment=clean_text(row.get("comment"), _MAX_COMMENT_LENGTH),
        logged_by=clean_text(user.get("name"), _MAX_NAME_LENGTH),
        raw=row,
    )


def parse_medication(row: Any) -> MedicationInfo | None:
    """One row of GET /babies/{uid}/diary/medications, or None when it has no id or name."""
    if not isinstance(row, dict):
        return None
    identifier, name = row.get("id"), clean_text(row.get("name"), _MAX_NAME_LENGTH)
    if not isinstance(identifier, str) or not identifier or not name:
        return None
    return MedicationInfo(
        id=identifier,
        name=name,
        active_ingredient=clean_text(row.get("active_ingredient"), _MAX_NAME_LENGTH),
        is_custom=row.get("is_custom") is True,
    )


def _error_message(body: Any) -> str | None:
    """Nanit's error text from an OAuth2-style or simple error body, else None."""
    if not isinstance(body, dict):
        return None
    if "error" in body:
        desc = body.get("error_description")
        text = f"{body['error']}: {desc}" if desc else str(body["error"])
    elif "message" in body and "access_token" not in body:
        text = str(body["message"])
    else:
        return None
    return clean_text(text, _MAX_ERROR_LENGTH) or "no details"


def _token_pair(body: Any, what: str) -> TokenPair:
    access = body.get("access_token") if isinstance(body, dict) else None
    refresh = body.get("refresh_token") if isinstance(body, dict) else None
    if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
        raise ApiError(f"Invalid {what} response from Nanit: no tokens")
    return TokenPair(access, refresh)


class NanitApi:
    """Thin async wrapper over the Nanit endpoints. Does not own the aiohttp session."""

    def __init__(self, session: aiohttp.ClientSession, base_url: str) -> None:
        self._session = session
        self._base = base_url.rstrip("/")

    async def _send_text(
        self,
        method: str,
        path: str,
        what: str,
        *,
        access_token: str | None = None,
        json: dict[str, Any] | None = None,
        params: dict[str, int] | None = None,
    ) -> tuple[int, str]:
        """Make one request; return (status, body text). Raises ApiError when not reached."""
        headers = dict(NANIT_API_HEADERS)
        if access_token is not None:
            headers["Authorization"] = access_token  # upstream sends the bare token
        failure: str | None = None
        try:
            async with self._session.request(
                method,
                f"{self._base}{path}",
                headers=headers,
                json=json,
                params=params,
                timeout=TIMEOUT,
            ) as resp:
                status = resp.status
                text = await resp.text(errors="replace")
        except _TRANSPORT_ERRORS as err:
            failure = type(err).__name__
        if failure is not None:
            # Raised outside the handler: aiohttp's error may quote the URL, so it is not chained.
            raise ApiError(f"Could not reach Nanit ({what}: {failure})")
        return status, text

    async def _send(self, method: str, path: str, what: str, **kwargs: Any) -> tuple[int, Any]:
        """Like _send_text, with the body decoded as JSON (None when it is not JSON)."""
        status, text = await self._send_text(method, path, what, **kwargs)
        try:
            body = json_module.loads(text)
        except ValueError:
            body = None
        return status, body

    async def request(
        self, method: str, path: str, access_token: str, json: dict[str, Any] | None = None
    ) -> tuple[int, str]:
        """Send any request to the API base; return (status, response text, capped).

        For the write calls in diary_api.py and the `nanit api` discovery
        command. ``path`` must start with "/" and is always appended to the configured base
        URL: a full URL is refused. Raises AuthError on 401 (so the caller can refresh and
        retry) and ApiError when Nanit cannot be reached; every other status is returned.
        """
        if not path.startswith("/") or path.startswith("//") or any(c.isspace() for c in path):
            raise ValueError("path must start with a single '/' and be relative to the API base")
        status, text = await self._send_text(
            method.upper(), path, "request", access_token=access_token, json=json
        )
        if status == 401:
            raise AuthError("Access token invalid")
        return status, text[:MAX_RESPONSE_TEXT]

    async def get_medications(self, access_token: str, baby_uid: str) -> list[MedicationInfo]:
        """The baby's medication list: Nanit's catalogue plus the family's custom ones.

        GET /babies/{uid}/diary/medications, first seen working on 2026-12-08 (98 rows, each
        with id, name, category, active_ingredient, is_custom, last_dose_at).
        """
        status, body = await self._send(
            "GET", f"/babies/{baby_uid}/diary/medications", "medications", access_token=access_token
        )
        if status == 401:
            raise AuthError("Access token invalid")
        rows = body.get("medications") if isinstance(body, dict) else None
        if status != 200 or not isinstance(rows, list):
            raise ApiError(f"Nanit medication list failed with HTTP {status}")
        return [m for m in map(parse_medication, rows) if m is not None]

    async def _login_request(self, data: dict[str, str], rejected: str) -> TokenPair:
        status, body = await self._send("POST", "/login", "login", json=data)
        if status == 401:
            raise AuthError(rejected)
        if status == 429 or status >= 500:
            raise ApiError(f"Nanit login failed with HTTP {status}; try again later")
        # Nanit answers HTTP 482 with an mfa_token when it wants a code.
        if isinstance(body, dict) and isinstance(body.get("mfa_token"), str):
            raise MfaRequired(body["mfa_token"])
        message = _error_message(body)
        if message:
            raise AuthError(f"Nanit refused the login: {message}")
        if not 200 <= status < 300:
            raise ApiError(f"Nanit login failed with HTTP {status}")
        return _token_pair(body, "login")

    async def login(self, email: str, password: str) -> TokenPair:
        """Sign in. Raises MfaRequired when Nanit wants a code, AuthError when refused."""
        return await self._login_request(
            {"email": email, "password": password}, "Wrong email or password"
        )

    async def login_mfa(
        self, email: str, password: str, mfa_token: str, mfa_code: str
    ) -> TokenPair:
        """Second login step: the same credentials plus the mfa_token and the code."""
        data = {"email": email, "password": password, "mfa_token": mfa_token, "mfa_code": mfa_code}
        return await self._login_request(data, "Wrong or expired MFA code")

    async def refresh(self, access_token: str, refresh_token: str) -> TokenPair:
        """Rotate the token pair. AuthError means the session is dead; ApiError is transient."""
        status, body = await self._send(
            "POST",
            "/tokens/refresh",
            "token refresh",
            access_token=access_token,
            json={"refresh_token": refresh_token},
        )
        if status == 404:
            raise AuthError("Refresh token expired")
        if status == 401:
            raise AuthError("Access token invalid during refresh")
        # Throttling and server failures must not force a new login.
        if status == 429 or status >= 500:
            raise ApiError(f"Nanit token refresh failed with HTTP {status}")
        message = _error_message(body)
        if message:
            raise AuthError(f"Nanit refused the token refresh: {message}")
        if not 200 <= status < 300:
            raise ApiError(f"Nanit token refresh failed with HTTP {status}")
        return _token_pair(body, "token refresh")

    async def _get_data(
        self, path: str, what: str, access_token: str, params: dict[str, int] | None = None
    ) -> Any:
        status, body = await self._send("GET", path, what, access_token=access_token, params=params)
        if status == 401:
            raise AuthError("Access token invalid")
        if status == 429:
            raise ApiError(f"Nanit is rate limiting requests ({what}); try again later")
        if not 200 <= status < 300:
            raise ApiError(f"Nanit {what} failed with HTTP {status}")
        if body is None:
            raise ApiError(f"Invalid {what} response from Nanit: not JSON")
        return body

    async def get_babies(self, access_token: str) -> list[Baby]:
        """Every baby on the account; malformed rows are skipped."""
        body = await self._get_data("/babies", "babies fetch", access_token)
        rows = body.get("babies") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ApiError("Invalid babies response from Nanit: no babies list")
        return [baby for row in rows if (baby := parse_baby(row)) is not None]

    async def get_calendar(
        self, access_token: str, baby_uid: str, start: int, end: int
    ) -> list[Entry]:
        """Calendar rows whose start is in [start, end] (whole Unix seconds, both inclusive).

        Nanit answers 422 to a fractional bound, so both must be ints.
        """
        body = await self._get_data(
            f"/babies/{baby_uid}/calendar",
            "calendar fetch",
            access_token,
            params={"start": int(start), "end": int(end)},
        )
        rows = body.get("calendar") if isinstance(body, dict) else None
        if not isinstance(rows, list):
            raise ApiError("Invalid calendar response from Nanit: no calendar list")
        return [entry for row in rows if (entry := parse_entry(row, baby_uid)) is not None]
