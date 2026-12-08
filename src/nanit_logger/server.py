"""HTTP endpoint for voice assistants: plain text in, one speakable sentence out.

Every response body is a JSON object with a ``message`` that is one short sentence, because
the iPhone Shortcut speaks ``message`` whatever happens. /log, /summary and /health are
the voice endpoints, behind NANIT_SERVER_TOKEN.

When NANIT_MCP_SECRET is set there is also /mcp/<secret>: the MCP tools (mcp_server.py) for
a Claude or ChatGPT connector. Those apps cannot send a bearer header, so the secret is part
of the address; whoever has the full address can read, write and delete entries. Keep it
private, and change NANIT_MCP_SECRET to cut every connector off.
"""

from __future__ import annotations

import hmac
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import uvicorn
from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictBool
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.requests import Request

from .config import Config
from .tools import NOTHING_LOGGED, explain_error, get_summary, write_entry
from .parser import parse_command
from .service import NanitService

log = logging.getLogger("nanit_logger")

MIN_TOKEN_LENGTH = 16
MIN_MCP_SECRET_LENGTH = 32
MCP_PREFIX = "/mcp/"
NOTHING_THERE = "There is nothing at that address."
MAX_TEXT_LENGTH = 500
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")


class LogRequest(BaseModel):
    text: str = Field(min_length=1, max_length=MAX_TEXT_LENGTH)
    dry_run: StrictBool = False
    test: StrictBool = False


def _now(tz: ZoneInfo) -> datetime:
    """The moment a request is received. A function so tests can pin it."""
    return datetime.now(tz)


def _reply(status: int, message: str, ok: bool = False, **fields: Any) -> JSONResponse:
    return JSONResponse({"ok": ok, "message": message, **fields}, status_code=status)


def _validation_message(exc: RequestValidationError) -> str:
    """A plain sentence for a malformed request, never the framework's own text."""
    for error in exc.errors():
        if error["loc"][-1:] == ("text",):
            if error["type"] == "string_too_long":
                return f"That was too long. Keep it under {MAX_TEXT_LENGTH} characters."
            if error["type"] in ("missing", "string_too_short"):
                return "I didn't hear anything."
            return "The text must be a string."
        if error["loc"][-1:] in (("dry_run",), ("test",)):
            return "dry_run and test must be true or false."
    return "I couldn't read that request. It needs a text field."


def create_app(config: Config, service_factory: Callable = NanitService) -> FastAPI:
    """Build the app. Refuses to build without a token: it must never run open."""
    token = config.server_token
    if not token or len(token) < MIN_TOKEN_LENGTH:
        raise ValueError(
            f"NANIT_SERVER_TOKEN must be set to a secret of at least {MIN_TOKEN_LENGTH} "
            "characters before the server will start."
        )
    expected = token.encode()
    mcp_secret = config.mcp_secret
    if mcp_secret is not None and len(mcp_secret) < MIN_MCP_SECRET_LENGTH:
        raise ValueError(
            f"NANIT_MCP_SECRET must be at least {MIN_MCP_SECRET_LENGTH} characters "
            "(or unset, for no connector)."
        )
    mcp_expected = mcp_secret.encode() if mcp_secret else None

    app = FastAPI(title="nanit-voice-logger", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def require_token(request: Request, call_next: Callable) -> Any:
        """Everything except /health needs the token, checked before the body is read."""
        path = request.url.path
        if path.startswith(MCP_PREFIX) or path == MCP_PREFIX.rstrip("/"):
            # The connector: the secret is the rest of the address. A wrong one gets the
            # same 404 as any unknown address, so nothing shows a connector exists.
            given = path[len(MCP_PREFIX) :].rstrip("/").encode()
            if mcp_expected is None or not hmac.compare_digest(given, mcp_expected):
                return _reply(404, NOTHING_THERE)
            if request.method != "POST":
                # A GET would open a stream that never ends; every answer here is one reply.
                response = _reply(405, "That method is not allowed here.")
                response.headers["Allow"] = "POST"
                return response
            return await call_next(request)
        if path.startswith("/.well-known/"):
            # Connector apps look here for a sign-in service. There is none.
            return _reply(404, NOTHING_THERE)
        if path != "/health":
            scheme, _, given = request.headers.get("authorization", "").partition(" ")
            given_bytes = given.strip().encode()
            if scheme.lower() != "bearer" or not hmac.compare_digest(given_bytes, expected):
                response = _reply(401, "Unauthorized.")
                response.headers["WWW-Authenticate"] = "Bearer"
                return response
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _reply(422, _validation_message(exc))

    @app.exception_handler(StarletteHTTPException)
    async def other_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        if exc.status_code == 405:
            return _reply(405, "That method is not allowed here.")
        return _reply(exc.status_code, NOTHING_THERE)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.post("/log")
    async def post_log(body: LogRequest) -> JSONResponse:
        now = _now(config.tz)  # taken once: the default time for the entry
        try:
            request = parse_command(body.text, now, config.tz)
            payload = await write_entry(
                config, service_factory, request, dry_run=body.dry_run, test=body.test, now=now
            )
        except Exception as exc:
            status, message = explain_error(exc, after=NOTHING_LOGGED)
            log.info("/log text=%r -> failed (%s): %s", body.text, status, message)
            return _reply(status, message)
        log.info("/log text=%r -> %s", body.text, payload["message"])
        return _reply(200, payload["message"], ok=True, **{
            k: payload[k] for k in ("entry_id", "dry_run")
        })

    @app.get("/summary")
    async def get_summary_endpoint() -> JSONResponse:
        try:
            payload = await get_summary(config, service_factory, now=_now(config.tz))
        except Exception as exc:
            status, message = explain_error(exc)
            log.info("/summary -> failed (%s): %s", status, message)
            return _reply(status, message)
        return JSONResponse(payload)

    if mcp_expected is not None:
        from .mcp_server import http_handler

        app.mount(MCP_PREFIX.rstrip("/"), http_handler(config, service_factory))

    return app


def run(config: Config, host: str | None = None, port: int | None = None) -> None:
    """Serve the app with uvicorn. ``host`` and ``port`` default to the config."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    host = host or config.server_host
    port = port or config.server_port
    app = create_app(config)  # raises before anything listens if the token is missing
    if host not in LOCAL_HOSTS:
        log.warning(
            "Listening on %s:%s: reachable from the network, so keep NANIT_SERVER_TOKEN secret.",
            host,
            port,
        )
    uvicorn.run(app, host=host, port=port, log_level="info")
