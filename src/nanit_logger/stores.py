"""Where the Nanit session is kept: a local file (the default) or a private Vercel Blob.

Both stores have the same five things, which is all the rest of the package uses:

    label            where the session is, for messages ("~/.config/..." or "Vercel Blob ...")
    await load()     the stored Session, or None when there is none
    await save(s)    store it
    await delete()   remove it; False when there was none
    lock()           ``async with store.lock():`` around read-refresh-write

FileStore is the 0600 file from tokens.py, with a lock shared by every process on the Mac.

BlobStore is for running the server on Vercel, where no disk outlasts a request. The session
JSON is one blob in a PRIVATE Vercel Blob store, and the deployed server and the Mac's CLI
both use it (set NANIT_SESSION_STORE=vercel-blob and BLOB_READ_WRITE_TOKEN in both places),
so there is exactly one copy of the rotating tokens. Its lock only covers one process: two
machines refreshing in the same instant is handled in tokens.refresh by reading the store
again when Nanit rejects a refresh token.

The three HTTP calls below are the ones Vercel's own Python client (vercel-blob 0.6.2) makes;
they are written out with aiohttp so no extra dependency is needed:

    read    GET  https://<store id>.private.blob.vercel-storage.com/<pathname>?cache=0
    write   PUT  https://vercel.com/api/blob?pathname=<pathname>
    delete  POST https://vercel.com/api/blob/delete   {"urls": [<read url>]}

all with ``Authorization: Bearer <BLOB_READ_WRITE_TOKEN>``. ``cache=0`` makes the read come
from storage, not the CDN cache: a cached copy of rotated tokens would be a dead session.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import os
import weakref
from contextlib import AbstractAsyncContextManager
from pathlib import Path
from urllib.parse import quote

import aiohttp

from . import tokens
from .config import DEFAULT_BLOB_API, Config
from .errors import SessionStoreError
from .net import new_session
from .tokens import Session

log = logging.getLogger("nanit_logger")

BLOB_API_VERSION = "12"
OIDC_API_VERSION = "13"  # what Vercel's own SDK sends with the short-lived token
OIDC_HEADER = "x-vercel-oidc-token"  # Vercel puts the short-lived token on each request

# The short-lived Vercel token of the request being served (set by the server, see selfsetup.py).
request_oidc_token: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "request_oidc_token", default=None
)


def _oidc_token() -> str:
    token = (request_oidc_token.get() or os.environ.get("VERCEL_OIDC_TOKEN") or "").strip()
    if not token:
        raise SessionStoreError("The session store (Vercel Blob) could not be opened: no Vercel token.")
    return token
BLOB_PATHNAME = "nanit-voice-logger/session.json"
SETTINGS_PATHNAME = "nanit-voice-logger/settings.json"  # only the self-setup server uses it
BLOB_TOKEN_PREFIX = "vercel_blob_rw_"
BLOB_TIMEOUT = aiohttp.ClientTimeout(total=10)
SAVE_ATTEMPTS = 3  # a refreshed token that cannot be saved is a lost session: try hard
SAVE_RETRY_DELAY = 1.0  # seconds, times the attempt number

FILE, VERCEL_BLOB = "file", "vercel-blob"


class FileStore:
    """The session in a local 0600 file (see tokens.py)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.label = str(path)

    async def load(self) -> Session | None:
        return tokens.load(self.path)

    async def save(self, session: Session) -> None:
        tokens.save(self.path, session)

    async def delete(self) -> bool:
        return tokens.delete(self.path)

    def lock(self) -> AbstractAsyncContextManager[None]:
        return tokens.locked(self.path)


# One lock per event loop: enough to stop two requests in the same server process from
# refreshing at once. (An asyncio.Lock cannot be shared between event loops.)
_blob_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
    weakref.WeakKeyDictionary()
)


class BlobStore:
    """The session in one blob of a private Vercel Blob store."""

    def __init__(
        self,
        token: str,
        api: str = DEFAULT_BLOB_API,
        read_base: str | None = None,
        pathname: str = BLOB_PATHNAME,
        store_id: str | None = None,
    ) -> None:
        """With ``token``: the static read-write token. With ``token=""`` and ``store_id``:
        the store Vercel connected by id, opened with each request's short-lived token."""
        self._store_id = None
        if not token and store_id:
            store_id = store_id.removeprefix("store_")
            self._store_id = store_id
        else:
            store_id, _, secret = token.removeprefix(BLOB_TOKEN_PREFIX).partition("_")
            if not token.startswith(BLOB_TOKEN_PREFIX) or not store_id or not secret:
                raise ValueError(
                    "BLOB_READ_WRITE_TOKEN does not look like a Vercel Blob read-write token "
                    "(vercel_blob_rw_...)."
                )
        self._token = token
        self._api = api.rstrip("/")
        # read_base is only for tests; the real address is fixed by the store id in the token.
        base = read_base or f"https://{store_id.lower()}.private.blob.vercel-storage.com"
        self._pathname = pathname
        self._url = f"{base.rstrip('/')}/{quote(pathname, safe='/')}"
        self.label = f"Vercel Blob store {store_id.lower()} ({pathname})"

    async def _request(self, method: str, url: str, what: str, **kwargs) -> tuple[int, str]:
        headers = {"Authorization": f"Bearer {self._token}", **kwargs.pop("headers", {})}
        if self._store_id:  # the request's short-lived token, plus which store it is for
            headers["Authorization"] = f"Bearer {_oidc_token()}"
            if "x-api-version" in headers:
                headers["x-api-version"] = OIDC_API_VERSION
                headers["x-vercel-blob-store-id"] = self._store_id
        failure = None
        try:
            async with new_session(timeout=BLOB_TIMEOUT) as http:
                async with http.request(method, url, headers=headers, **kwargs) as resp:
                    return resp.status, await resp.text(errors="replace")
        except (TimeoutError, aiohttp.ClientError) as err:
            failure = type(err).__name__
        # Raised outside the handler so the error is not chained (it can quote the URL).
        raise SessionStoreError(f"The session store (Vercel Blob) could not be reached: {what}, {failure}.")

    async def read_text(self) -> str | None:
        status, text = await self._request("GET", self._url, "read", params={"cache": "0"})
        if status == 404:
            return None
        if status != 200:
            raise SessionStoreError(f"The session store (Vercel Blob) refused the read: HTTP {status}.")
        return text

    async def load(self) -> Session | None:
        text = await self.read_text()
        return None if text is None else tokens.from_json(text)

    async def save(self, session: Session) -> None:
        await self.write_text(tokens.to_json(session))

    async def write_text(self, text: str) -> None:
        headers = {
            "x-api-version": BLOB_API_VERSION,
            "x-vercel-blob-access": "private",
            "x-add-random-suffix": "0",
            "x-allow-overwrite": "1",
            "x-content-type": "application/json",
        }
        body = text.encode()
        problem = ""
        for attempt in range(SAVE_ATTEMPTS):
            if attempt:
                await asyncio.sleep(attempt * SAVE_RETRY_DELAY)
            try:
                status, _ = await self._request(
                    "PUT", self._api, "write", params={"pathname": self._pathname},
                    headers=headers, data=body,
                )  # fmt: skip
            except SessionStoreError as err:
                problem = str(err)
                continue
            if status == 200:
                return
            problem = f"The session store (Vercel Blob) refused the write: HTTP {status}."
            if status < 500 and status != 429:
                break  # a wrong token or store will not get better by trying again
        raise SessionStoreError(problem)

    async def delete(self) -> bool:
        if await self.load() is None:
            return False
        status, _ = await self._request(
            "POST", f"{self._api}/delete", "delete",
            headers={"x-api-version": BLOB_API_VERSION}, json={"urls": [self._url]},
        )  # fmt: skip
        if status != 200:
            raise SessionStoreError(f"The session store (Vercel Blob) refused the delete: HTTP {status}.")
        return True

    def lock(self) -> AbstractAsyncContextManager[None]:
        return _blob_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())


class FileDoc:
    """One small private text file (0600), for the self-setup server's settings off Vercel."""

    def __init__(self, path: Path) -> None:
        self.path = path

    async def read_text(self) -> str | None:
        try:
            return self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    async def write_text(self, text: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.touch(mode=0o600)
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(self.path)


def open_settings(config: Config, name: str = "settings.json") -> FileDoc | BlobStore:
    """Where the self-setup server keeps its settings: next to the session, same privacy.
    ``name`` picks another small file in the same place (the storage check uses one)."""
    if config.session_store == VERCEL_BLOB:
        if not (config.blob_token or config.blob_store_id):
            raise ValueError("The settings need a connected Blob store, like the session.")
        return BlobStore(
            config.blob_token or "",
            config.blob_api,
            config.blob_read_base,
            SETTINGS_PATHNAME.replace("settings.json", name),
            store_id=config.blob_store_id,
        )
    return FileDoc(config.token_file.with_name(name))


def open_store(config: Config) -> FileStore | BlobStore:
    """The store NANIT_SESSION_STORE names: the local file unless it says vercel-blob."""
    if config.session_store == VERCEL_BLOB:
        if not (config.blob_token or config.blob_store_id):
            raise ValueError(
                "NANIT_SESSION_STORE=vercel-blob needs BLOB_READ_WRITE_TOKEN "
                "(from the Blob store's page in the Vercel dashboard)."
            )
        return BlobStore(
            config.blob_token or "",
            config.blob_api,
            config.blob_read_base,
            store_id=config.blob_store_id,
        )
    return FileStore(config.token_file)
