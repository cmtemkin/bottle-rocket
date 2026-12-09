"""The one object the CLI, HTTP server and MCP server all use to talk to Nanit."""

from __future__ import annotations

import logging
import math
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any, TypeVar

import aiohttp

from . import diary_api, tokens
from .api import NanitApi
from .config import Config
from .errors import ApiError, AuthError, BabyNotFound, WriteRejected
from .models import Baby, Entry, MedicationInfo, WireRequest, WriteRequest, WriteResult
from .net import new_session
from .stores import open_store

log = logging.getLogger("nanit_logger")

T = TypeVar("T")

# The longest single calendar request (upstream ha/calendar.py: CARE_LOG_MAX_PIECE).
MAX_PIECE_SECONDS = 90 * 24 * 3600
FIND_ENTRY_LOOKBACK = timedelta(days=30)
# How far around a new entry's time the calendar is read to find it again.
READ_BACK_WINDOW = timedelta(minutes=2)
RAW_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})


class NanitService:
    """Reads and writes one account's care logs. Use as ``async with NanitService(config) as svc``.

    Raises (from any method): AuthError when there is no usable session (run `nanit login`),
    ApiError when Nanit cannot be reached or answers unexpectedly, BabyNotFound when the
    baby cannot be resolved, WriteRejected when Nanit refuses a write.
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self._http: aiohttp.ClientSession | None = None
        self._api: NanitApi | None = None
        self._session: tokens.Session | None = None
        self._store = open_store(config)
        self._babies: list[Baby] | None = None

    async def __aenter__(self) -> NanitService:
        self._http = new_session()
        self._api = NanitApi(self._http, self.config.api_base)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._http is not None:
            await self._http.close()
        self._http = self._api = None

    # --- Tokens -----------------------------------------------------------------------

    @property
    def api(self) -> NanitApi:
        if self._api is None:
            raise RuntimeError("Use NanitService as: async with NanitService(config) as svc")
        return self._api

    async def _refresh(self, stale: tokens.Session) -> tokens.Session:
        async def call_nanit(access: str, refresh: str) -> tuple[str, str]:
            return tuple(await self.api.refresh(access, refresh))

        self._session = await tokens.refresh(self._store, stale, call_nanit)
        return self._session

    async def _access_token(self) -> str:
        """A usable access token, refreshed first when it expires within 5 minutes."""
        if self._session is None:
            self._session = await self._store.load()
            if self._session is None:
                raise AuthError(tokens.NOT_LOGGED_IN)
        if tokens.needs_refresh(self._session):
            await self._refresh(self._session)
        return self._session.access_token

    async def _call(self, call: Callable[[str], Awaitable[T]]) -> T:
        """Run ``call(access_token)``; on a 401, refresh once and retry once."""
        token = await self._access_token()
        try:
            return await call(token)
        except AuthError:
            log.debug("Nanit answered 401; refreshing tokens and retrying once")
        assert self._session is not None
        session = await self._refresh(self._session)
        try:
            return await call(session.access_token)
        except AuthError:
            raise AuthError(tokens.SESSION_EXPIRED) from None

    # --- Reads ------------------------------------------------------------------------

    async def babies(self) -> list[Baby]:
        """Every baby on the account."""
        if self._babies is None:
            self._babies = await self._call(self.api.get_babies)
        return list(self._babies)

    async def baby(self, name_or_uid: str | None = None) -> Baby:
        """Resolve one baby.

        ``name_or_uid`` falls back to ``config.baby``. With neither, the account's only baby
        is returned; BabyNotFound is raised when there are none or several. A name matches
        case-insensitively; a uid matches exactly.
        """
        wanted = name_or_uid or self.config.baby
        babies = await self.babies()
        if wanted:
            for baby in babies:
                if baby.uid == wanted:
                    return baby
            for baby in babies:
                if baby.name.casefold() == wanted.casefold():
                    return baby
            raise BabyNotFound(f"No baby named {wanted!r} on this account")
        if len(babies) == 1:
            return babies[0]
        if not babies:
            raise BabyNotFound("No babies on this Nanit account")
        raise BabyNotFound("Several babies on this account: set NANIT_BABY")

    async def medications(self, baby: str | None = None) -> list[MedicationInfo]:
        """The baby's medication list: Nanit's catalogue plus the family's custom ones."""
        chosen = await self.baby(baby)
        return await self._call(lambda token: self.api.get_medications(token, chosen.uid))

    async def create_medication(self, name: str, baby: str | None = None) -> MedicationInfo:
        """Add a custom medication to the baby's list. It cannot be removed from here."""
        chosen = await self.baby(baby)
        return await self._call(
            lambda token: diary_api.create_medication(self.api, token, chosen.uid, name)
        )

    async def entries(self, start: datetime, end: datetime, baby: str | None = None) -> list[Entry]:
        """Calendar entries with ``start <= time <= end``, oldest first.

        Both bounds must be timezone-aware. Every type Nanit returns is included.
        """
        if start.tzinfo is None or end.tzinfo is None:
            raise ValueError("entries() needs timezone-aware datetimes")
        chosen = await self.baby(baby)
        first, last = math.floor(start.timestamp()), math.ceil(end.timestamp())
        found: dict[str, Entry] = {}
        piece_start = first
        while piece_start <= last:
            # Both bounds are inclusive, so pieces of exactly 90 days never overlap.
            piece_end = min(piece_start + MAX_PIECE_SECONDS - 1, last)
            rows = await self._call(
                lambda token, s=piece_start, e=piece_end: self.api.get_calendar(
                    token, chosen.uid, s, e
                )
            )
            for entry in rows:
                found[entry.uid] = entry
            piece_start = piece_end + 1
        return sorted(
            (e for e in found.values() if start <= e.time <= end),
            key=lambda e: (e.time, e.uid),
        )

    async def find_entry(self, entry_uid: str, baby: str | None = None) -> Entry | None:
        """Look an entry up by uid among the last 30 days, or return None."""
        now = datetime.now(UTC)
        for entry in await self.entries(now - FIND_ENTRY_LOOKBACK, now + timedelta(days=1), baby):
            if entry.uid == entry_uid:
                return entry
        return None

    # --- Writes (every request shape lives in diary_api.py) ------------------------------

    async def log(
        self, request: WriteRequest, *, dry_run: bool = False, baby: str | None = None
    ) -> WriteResult:
        """Create one care log entry in Nanit.

        With ``dry_run`` nothing is sent to Nanit's write endpoints; the baby is still
        resolved, so a dry run proves the session works. ``result.wire`` is the request
        that was (or would be) sent; ``result.entry`` is the new entry as read back.
        """
        chosen = await self.baby(baby)
        wire = diary_api.build_create(chosen.uid, request)
        if dry_run:
            return WriteResult(dry_run=True, request=request, wire=wire)
        # A 401 means the request was not authorised, so nothing was written: the single
        # refresh-and-retry in _call cannot create the entry twice.
        uid = await self._call(
            lambda token: diary_api.create_entry(self.api, token, chosen.uid, request)
        )
        entry = await self._read_back(chosen.uid, request, wire, uid)
        return WriteResult(
            dry_run=False,
            entry_uid=entry.uid if entry else uid,
            request=request,
            entry=entry,
            wire=wire,
        )

    async def _read_back(
        self, baby_uid: str, request: WriteRequest, wire: WireRequest, uid: str | None
    ) -> Entry | None:
        """The entry just created, from the calendar around its time. Never raises ApiError."""
        try:
            nearby = await self.entries(
                request.at - READ_BACK_WINDOW, request.at + READ_BACK_WINDOW, baby_uid
            )
        except ApiError as err:
            log.warning("Created the entry but could not read it back: %s", err)
            return None
        if uid is not None:
            return next((e for e in nearby if e.uid == uid), None)
        body = wire.json or {}
        same = [
            e
            for e in nearby
            if e.type == body.get("type") and int(e.time.timestamp()) == body.get("time")
        ]
        if not same:
            return None
        # The most recently created; without created_at, the last one Nanit listed.
        indexed = list(enumerate(same))
        indexed.sort(key=lambda pair: (_created_at(pair[1]), pair[0]))
        return indexed[-1][1]

    async def delete(
        self, entry_uid: str, *, dry_run: bool = False, baby: str | None = None
    ) -> WriteResult:
        """Delete one entry by uid. ``result.entry`` is the entry as last read, when found.

        With ``dry_run`` the entry is looked up and nothing is deleted.
        """
        chosen = await self.baby(baby)
        wire = diary_api.build_delete(chosen.uid, entry_uid)
        found = await self.find_entry(entry_uid, chosen.uid)
        if dry_run:
            return WriteResult(dry_run=True, entry_uid=entry_uid, entry=found, wire=wire)
        try:
            await self._call(
                lambda token: diary_api.delete_entry(self.api, token, chosen.uid, entry_uid)
            )
        except WriteRejected as err:
            if found is None and err.status == 404:
                # Most likely a wrong or already-deleted id, not a wrong endpoint.
                raise WriteRejected(
                    f"No entry {entry_uid} found: it is not in the last 30 days of logs, "
                    "and Nanit answered 404.",
                    404,
                    err.detail,
                ) from None
            raise
        try:
            still_there = await self.find_entry(entry_uid, chosen.uid)
        except ApiError as err:
            log.warning("Deleted the entry but could not check that it is gone: %s", err)
            still_there = None
        if still_there is not None:
            raise ApiError("Nanit accepted the delete but the entry is still there")
        return WriteResult(dry_run=False, entry_uid=entry_uid, entry=found, wire=wire)

    # --- Discovery ------------------------------------------------------------------------

    async def raw_request(
        self, method: str, path: str, json: dict[str, Any] | None = None
    ) -> tuple[int, str]:
        """Send one request for `nanit api`: returns (status, response text, capped).

        ``{baby}`` in ``path`` becomes the resolved baby's uid. ``path`` must be relative
        to the API base. Only GET, POST, PUT, PATCH and DELETE are allowed.
        """
        method = method.upper()
        if method not in RAW_METHODS:
            raise ValueError(f"Method must be one of {', '.join(sorted(RAW_METHODS))}")
        chosen = await self.baby()
        path = path.replace("{baby}", chosen.uid)
        return await self._call(lambda token: self.api.request(method, path, token, json))


def _created_at(entry: Entry) -> float:
    """The raw row's created_at as Unix seconds (Unix number or ISO string), else -inf."""
    value = entry.raw.get("created_at")
    if isinstance(value, int | float) and not isinstance(value, bool):
        return float(value)
    if isinstance(value, str):
        try:
            moment = datetime.fromisoformat(value)
        except ValueError:
            return -math.inf
        return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()
    return -math.inf
