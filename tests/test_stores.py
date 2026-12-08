"""The two session stores, and the Vercel Blob one against a small fake of Vercel's Blob API.

The fake checks that we send what Vercel's own client sends (token, private access,
overwrite allowed, cache=0 on reads). It proves our side of the conversation only.
"""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any

import pytest
from aiohttp import web
from nanit_server import FakeNanit, make_config, make_jwt
from nanit_server import serve as serve_nanit

from nanit_logger import auth, stores, tokens
from nanit_logger.config import load_config
from nanit_logger.errors import AuthError, SessionStoreError
from nanit_logger.service import NanitService
from nanit_logger.stores import BLOB_PATHNAME, BlobStore, FileStore, open_store

BLOB_TOKEN = "vercel_blob_rw_StoreId123_secretsecretsecret"


def session(n: int = 1, lifetime: float = 3600) -> tokens.Session:
    return tokens.Session(
        email="parent@example.com",
        access_token=make_jwt(datetime.now(UTC).timestamp() + lifetime, n=n),
        refresh_token=f"refresh-{n}",
        logged_in_at=datetime(2026, 12, 5, 12, 0, tzinfo=UTC),
    )


@dataclass
class FakeBlob:
    blobs: dict[str, bytes] = field(default_factory=dict)
    requests: list[tuple[str, str, dict[str, str], dict[str, str]]] = field(default_factory=list)
    put_statuses: list[int] = field(default_factory=list)  # forced answers, used in order
    get_status: int | None = None

    def _seen(self, request: web.Request) -> bool:
        self.requests.append(
            (request.method, request.path, dict(request.query), dict(request.headers))
        )
        return request.headers.get("Authorization") == f"Bearer {BLOB_TOKEN}"

    async def put(self, request: web.Request) -> web.Response:
        body = await request.read()
        if not self._seen(request):
            return web.Response(status=403)
        if self.put_statuses:
            status = self.put_statuses.pop(0)
            if status != 200:
                return web.Response(status=status)
        assert request.headers["x-vercel-blob-access"] == "private"
        assert request.headers["x-allow-overwrite"] == "1"
        assert request.headers["x-add-random-suffix"] == "0"
        self.blobs[request.query["pathname"]] = body
        return web.json_response({"pathname": request.query["pathname"]})

    async def get(self, request: web.Request) -> web.Response:
        if not self._seen(request):
            return web.Response(status=403)
        if self.get_status is not None:
            return web.Response(status=self.get_status)
        assert request.query.get("cache") == "0", "reads must bypass the CDN cache"
        body = self.blobs.get(request.match_info["pathname"])
        return web.Response(status=404) if body is None else web.Response(body=body)

    async def delete(self, request: web.Request) -> web.Response:
        urls = (await request.json())["urls"]
        if not self._seen(request):
            return web.Response(status=403)
        for url in urls:
            self.blobs.pop(url.split("/files/", 1)[1], None)
        return web.json_response({})


@asynccontextmanager
async def serve_blob(fake: FakeBlob):
    """Run the fake; yield (api url, read base url) for a BlobStore."""
    app = web.Application()
    app.router.add_put("/api/blob", fake.put)
    app.router.add_post("/api/blob/delete", fake.delete)
    app.router.add_get("/files/{pathname:.*}", fake.get)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    base = f"http://127.0.0.1:{site._server.sockets[0].getsockname()[1]}"
    try:
        yield f"{base}/api/blob", f"{base}/files"
    finally:
        await runner.cleanup()


def with_blob(test, fake: FakeBlob | None = None):
    """Run ``await test(store, fake)`` against a fresh fake."""
    fake = fake or FakeBlob()

    async def main() -> Any:
        async with serve_blob(fake) as (api, read_base):
            return await test(BlobStore(BLOB_TOKEN, api, read_base), fake)

    return asyncio.run(main())


# --- choosing the store ------------------------------------------------------------------------


def test_default_store_is_the_file(tmp_path):
    config = make_config(tmp_path)
    store = open_store(config)
    assert isinstance(store, FileStore) and store.label == str(config.token_file)


def test_blob_store_needs_its_token_and_a_known_name():
    env = {"NANIT_ENV_FILE": "/nonexistent", "NANIT_SESSION_STORE": "vercel-blob"}
    with pytest.raises(ValueError, match="BLOB_READ_WRITE_TOKEN"):
        open_store(load_config(env))
    store = open_store(load_config({**env, "BLOB_READ_WRITE_TOKEN": BLOB_TOKEN}))
    assert isinstance(store, BlobStore)
    # the address comes from the store id in the token, lower-cased; the label has no secret
    assert store._url == f"https://storeid123.private.blob.vercel-storage.com/{BLOB_PATHNAME}"
    assert "storeid123" in store.label and "secret" not in store.label
    with pytest.raises(ValueError, match="NANIT_SESSION_STORE"):
        load_config({**env, "NANIT_SESSION_STORE": "s3"})


@pytest.mark.parametrize("token", ["", "abc", "vercel_blob_rw_", "vercel_blob_rw_onlyid"])
def test_blob_store_rejects_a_token_of_the_wrong_shape(token):
    with pytest.raises(ValueError, match="BLOB_READ_WRITE_TOKEN"):
        BlobStore(token)


def test_secrets_are_not_in_the_config_repr():
    config = load_config(
        {
            "NANIT_ENV_FILE": "/nonexistent",
            "BLOB_READ_WRITE_TOKEN": BLOB_TOKEN,
            "NANIT_SERVER_TOKEN": "server-token-0123456789",
        }
    )
    assert BLOB_TOKEN not in repr(config) and "server-token-0123456789" not in repr(config)


# --- file store --------------------------------------------------------------------------------


def test_file_store_round_trip(tmp_path):
    async def main():
        store = FileStore(tmp_path / "cfg" / "session.json")
        assert await store.load() is None and await store.delete() is False
        async with store.lock():
            await store.save(session(1))
        assert (await store.load()).refresh_token == "refresh-1"
        assert await store.delete() is True and await store.load() is None

    asyncio.run(main())


# --- blob store --------------------------------------------------------------------------------


def test_blob_round_trip():
    async def test(store, fake):
        assert await store.load() is None
        assert await store.delete() is False
        s = session(1)
        await store.save(s)
        assert json.loads(fake.blobs[BLOB_PATHNAME])["refresh_token"] == "refresh-1"
        assert await store.load() == s
        await store.save(replace(s, refresh_token="refresh-2"))  # overwrites in place
        assert (await store.load()).refresh_token == "refresh-2"
        assert await store.delete() is True
        assert await store.load() is None and fake.blobs == {}

    with_blob(test)


def test_blob_save_retries_a_server_error_then_succeeds(monkeypatch):
    monkeypatch.setattr(stores, "SAVE_RETRY_DELAY", 0)

    async def test(store, fake):
        await store.save(session(1))
        assert BLOB_PATHNAME in fake.blobs
        assert [r[0] for r in fake.requests] == ["PUT", "PUT", "PUT"]

    with_blob(test, FakeBlob(put_statuses=[500, 503, 200]))


def test_blob_save_gives_up_with_a_store_error(monkeypatch):
    monkeypatch.setattr(stores, "SAVE_RETRY_DELAY", 0)

    async def always_down(store, fake):
        with pytest.raises(SessionStoreError, match="HTTP 500"):
            await store.save(session(1))
        assert len(fake.requests) == stores.SAVE_ATTEMPTS

    with_blob(always_down, FakeBlob(put_statuses=[500] * 5))

    async def forbidden(store, fake):
        with pytest.raises(SessionStoreError, match="HTTP 403"):
            await store.save(session(1))
        assert len(fake.requests) == 1  # a wrong token is not retried

    with_blob(forbidden, FakeBlob(put_statuses=[403]))


def test_blob_read_failure_is_an_error_not_logged_out():
    async def test(store, fake):
        with pytest.raises(SessionStoreError, match="HTTP 500"):
            await store.load()

    with_blob(test, FakeBlob(get_status=500))


def test_blob_unreachable_is_a_store_error_without_the_token():
    async def main():
        store = BlobStore(BLOB_TOKEN, "http://127.0.0.1:9/api/blob", "http://127.0.0.1:9/files")
        with pytest.raises(SessionStoreError) as info:
            await store.load()
        assert BLOB_TOKEN not in str(info.value) and "secret" not in str(info.value)

    asyncio.run(main())


def test_blob_garbage_reads_as_no_session():
    async def test(store, fake):
        fake.blobs[BLOB_PATHNAME] = b"not json"
        assert await store.load() is None

    with_blob(test)


# --- refresh when another machine got there first ----------------------------------------------


def test_refresh_uses_the_other_machines_tokens_when_ours_were_just_rotated():
    """No lock spans two machines: Nanit rejects our refresh token, the store has newer ones."""

    async def test(store, fake):
        old = session(1, lifetime=10)  # about to expire: needs a refresh
        await store.save(old)
        newer = replace(session(2), refreshed_at=datetime.now(UTC))

        async def call_nanit(access, refresh):
            await store.save(newer)  # the other machine finishes its refresh right now
            raise AuthError("Refresh token expired")

        assert await tokens.refresh(store, old, call_nanit) == newer

    with_blob(test)


def test_refresh_still_reports_a_dead_session_when_nothing_newer_is_stored():
    async def test(store, fake):
        old = session(1, lifetime=10)
        await store.save(old)

        async def call_nanit(access, refresh):
            raise AuthError("Refresh token expired")

        with pytest.raises(AuthError, match="nanit login"):
            await tokens.refresh(store, old, call_nanit)
        assert await store.load() == old  # never deleted or overwritten

    with_blob(test)


# --- end to end: login and a refresh through the blob store ------------------------------------


def test_login_and_service_keep_the_session_in_the_blob(tmp_path):
    async def main():
        nanit, blob = FakeNanit(access_lifetime=60), FakeBlob()  # 60 s: always needs a refresh
        async with serve_nanit(nanit) as nanit_url, serve_blob(blob) as (api, read_base):
            config = replace(
                make_config(tmp_path, nanit_url),
                session_store="vercel-blob",
                blob_token=BLOB_TOKEN,
                blob_api=api,
                blob_read_base=read_base,
            )
            info = await auth.login(config, "parent@example.com", "correct horse", lambda: "")
            assert "Vercel Blob" in info.location
            assert not config.token_file.exists()  # nothing on disk
            first = json.loads(blob.blobs[BLOB_PATHNAME])["refresh_token"]

            async with NanitService(config) as svc:
                assert [b.name for b in await svc.babies()] == ["Robin"]
            assert nanit.refresh_calls == 1
            stored = json.loads(blob.blobs[BLOB_PATHNAME])
            assert stored["refresh_token"] != first and stored["refreshed_at"]

            assert (await auth.session_info(config)).email == "parent@example.com"
            assert await auth.logout(config) is True and blob.blobs == {}

    asyncio.run(main())


def test_blob_store_connected_by_id_uses_the_requests_short_lived_token():
    """The Deploy button connects the store with BLOB_STORE_ID and no static token."""
    from nanit_logger.stores import request_oidc_token

    async def test():
        fake = FakeBlob()
        async with serve_blob(fake) as (api, read_base):
            store = BlobStore("", api, read_base, store_id="store_AbC123")
            with pytest.raises(SessionStoreError, match="no Vercel token"):
                await store.read_text()
            request_oidc_token.set(BLOB_TOKEN)  # the fake accepts this bearer
            await store.write_text("hello")
            assert await store.read_text() == "hello"
            put = next(h for m, _p, _q, h in fake.requests if m == "PUT")
            assert put["x-vercel-blob-store-id"] == "AbC123" and put["x-api-version"] == "13"
            get = next(h for m, _p, _q, h in fake.requests if m == "GET")
            assert "x-vercel-blob-store-id" not in get

    asyncio.run(test())
    env = {"NANIT_ENV_FILE": "/nonexistent", "NANIT_SESSION_STORE": "vercel-blob", "BLOB_STORE_ID": "store_AbC123"}
    assert isinstance(open_store(load_config(env)), BlobStore)
