"""A copy of the server that sets itself up, for sharing the project with another family.

Used when NANIT_SERVER_TOKEN is NOT set (see app.py). Nothing has to be typed into Vercel:

* The home page asks the parent to sign in to their own Nanit account (email, password, and
  the texted code when Nanit wants one). The password goes to Nanit and nowhere else: it is
  never stored and never logged.
* The first successful sign-in claims this copy for that Nanit account. The server then makes
  its own two secrets (the voice token and the connector secret) and keeps them, with the
  time zone and units, in a small settings file next to the session (stores.open_settings).
* After that only the same Nanit account can sign in here again (or one that reaches the same
  baby: a changed email, or the other parent), which is also how an expired session is
  renewed, a changed password is picked up, and the connector address is shown again.
* Every other address (/log, /summary, /mcp/<secret>) is answered by the ordinary app from
  server.py, built from the stored settings. Nothing in server.py knows about this file.

Each family runs their own copy with their own storage, so no copy can see another's data.
"""

from __future__ import annotations

import hmac
import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal
from zoneinfo import ZoneInfo

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field
from starlette.requests import Request

from . import tokens
from .api import NanitApi
from .config import Config
from .errors import ApiError, AuthError, MfaRequired, NanitError
from .net import new_session
from .server import MCP_PREFIX, NOTHING_THERE, create_app
from .service import NanitService
from .setup_page import PAGE
from .stores import OIDC_HEADER, open_settings, open_store, request_oidc_token

log = logging.getLogger("nanit_logger")

SETTINGS_TTL = 60.0  # seconds a server process trusts the settings it last read
MAX_FAILED_SIGN_INS = 8  # per server process, per window: slows password guessing
FAILED_WINDOW = 600.0
NOT_SET_UP = "This copy is not set up yet. Open its home page and sign in to Nanit."
OTHER_ACCOUNT = "This copy is already connected to a different Nanit account."
NO_STORAGE = (
    "This copy has no storage connected, so it cannot remember a sign-in. In Vercel, open the "
    "project, go to Storage, create a Blob store with private access and connect it to the "
    "project, then redeploy."
)
CANNOT_WRITE = (
    "This copy cannot save to its storage, so signing in would not stick. In Vercel, open the "
    "project, go to Storage and check that a private Blob store is connected, then redeploy."
)
PAGE_HEADERS = {
    "Cache-Control": "no-store",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; connect-src 'self'; form-action 'none'; base-uri 'none'",
}


@dataclass(frozen=True)
class Settings:
    owner_email: str  # lower case: the Nanit account this copy belongs to
    server_token: str
    mcp_secret: str
    tz: str = "America/New_York"
    units: str = "oz"
    baby: str | None = None  # uid, only needed when the account has several babies
    # The babies the owner's account had at the last sign-in. A sign-in with another email is
    # accepted only when it reaches one of these babies (a changed email, or the other parent).
    babies: tuple[str, ...] = ()
    created_at: str = ""


def _valid_tz(name: str | None) -> str | None:
    try:
        return ZoneInfo(name).key if name else None
    except (KeyError, ValueError, OSError):  # unknown or malformed zone name
        return None


async def load_settings(config: Config) -> Settings | None:
    text = await open_settings(config).read_text()
    if text is None:
        return None
    data = json.loads(text)
    data["babies"] = tuple(data.get("babies") or ())
    return Settings(**{k: data[k] for k in Settings.__dataclass_fields__ if k in data})


async def save_settings(config: Config, settings: Settings) -> None:
    await open_settings(config).write_text(json.dumps(asdict(settings)))


class SignIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=200)
    mfa_token: str | None = Field(default=None, max_length=2000)
    code: str | None = Field(default=None, max_length=20)
    tz: str | None = Field(default=None, max_length=64)
    units: Literal["oz", "ml"] | None = None


class Options(BaseModel):
    tz: str | None = Field(default=None, max_length=64)
    units: Literal["oz", "ml"] | None = None
    baby: str | None = Field(default=None, max_length=100)


def _reply(status: int, message: str, ok: bool = False, **fields: Any) -> JSONResponse:
    return JSONResponse(
        {"ok": ok, "message": message, **fields},
        status_code=status,
        headers={"Cache-Control": "no-store"},
    )


def _origin(request: Request) -> str:
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or "localhost"
    local = host.split(":")[0] in ("localhost", "127.0.0.1", "testserver")
    return f"{'http' if local else 'https'}://{host}"


def create_selfsetup_app(config: Config, service_factory: Callable = NanitService) -> FastAPI:
    """The self-setup app: a sign-in page, and the ordinary app once someone has signed in."""
    try:
        open_store(config)
        open_settings(config)
        storage_problem = None
    except ValueError:
        storage_problem = NO_STORAGE

    app = FastAPI(title="nanit-voice-logger", docs_url=None, redoc_url=None, openapi_url=None)
    cached: dict[str, Any] = {"settings": None, "read_at": 0.0, "inner": None, "inner_for": None}
    failures: list[float] = []

    async def current_settings(fresh: bool = False) -> Settings | None:
        if storage_problem:
            return None
        if fresh or cached["settings"] is None or time.monotonic() - cached["read_at"] > SETTINGS_TTL:
            cached["settings"] = await load_settings(config)  # "not set up" is never cached
            cached["read_at"] = time.monotonic()
        return cached["settings"]

    def remember(settings: Settings) -> None:
        cached["settings"], cached["read_at"] = settings, time.monotonic()

    def inner_app(settings: Settings) -> FastAPI:
        """The ordinary app from server.py for these settings (rebuilt when they change)."""
        if cached["inner_for"] != settings:
            tz = ZoneInfo(_valid_tz(settings.tz) or "America/New_York")
            inner_config = replace(
                config,
                email=settings.owner_email,
                server_token=settings.server_token,
                mcp_secret=settings.mcp_secret,
                tz=tz,
                units=settings.units,
                baby=settings.baby or config.baby,
            )
            cached["inner"] = create_app(inner_config, service_factory)
            cached["inner_for"] = settings
        return cached["inner"]

    def addresses(request: Request, settings: Settings) -> dict[str, Any]:
        origin = _origin(request)
        return {
            "connector_url": f"{origin}{MCP_PREFIX}{settings.mcp_secret}",
            "voice_url": f"{origin}/log",
            "voice_token": settings.server_token,
            "tz": settings.tz,
            "units": settings.units,
            "baby": settings.baby,
        }

    @app.middleware("http")
    async def note_vercel_token(request: Request, call_next: Callable) -> Any:
        """Vercel hands each request a short-lived token; the Blob store is opened with it."""
        request_oidc_token.set(request.headers.get(OIDC_HEADER))
        return await call_next(request)

    @app.exception_handler(RequestValidationError)
    async def bad_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _reply(422, "Please fill in your Nanit email and password.")

    @app.get("/", response_class=HTMLResponse)
    async def home() -> HTMLResponse:
        return HTMLResponse(PAGE, headers=PAGE_HEADERS)

    @app.get("/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/setup/status")
    async def status() -> JSONResponse:
        if storage_problem:
            return _reply(200, storage_problem, storage=False, set_up=False)
        try:
            settings = await current_settings(fresh=True)
        except NanitError:
            return _reply(200, "The storage could not be read. Try again in a minute.", storage=False, set_up=False)
        if settings is None and not cached.get("can_write"):
            # Before asking anyone for a password, prove the storage can be written to.
            try:
                await open_settings(config, "check.txt").write_text("ok")
                cached["can_write"] = True
            except NanitError as exc:
                log.warning("Storage check failed: %s", exc)
                return _reply(200, CANNOT_WRITE, storage=False, set_up=False)
        # The units are not a secret; the page uses them to preselect the right choice.
        units = settings.units if settings else None
        return _reply(200, "", ok=True, storage=True, set_up=settings is not None, units=units)

    @app.post("/setup/signin")
    async def sign_in(body: SignIn, request: Request) -> JSONResponse:
        if storage_problem:
            return _reply(503, storage_problem)
        now = time.monotonic()
        failures[:] = [t for t in failures if now - t < FAILED_WINDOW]
        if len(failures) >= MAX_FAILED_SIGN_INS:
            return _reply(429, "Too many tries. Wait ten minutes and try again.")
        email = body.email.strip()
        try:
            settings = await current_settings(fresh=True)
            same_email = settings is None or hmac.compare_digest(
                settings.owner_email, email.lower()
            )
            if not same_email and not settings.babies:
                failures.append(now)
                return _reply(403, OTHER_ACCOUNT)
            async with new_session() as http:
                api = NanitApi(http, config.api_base)
                try:
                    if body.mfa_token and body.code:
                        pair = await api.login_mfa(
                            email, body.password, body.mfa_token, body.code.strip()
                        )
                    else:
                        pair = await api.login(email, body.password)
                except MfaRequired as needed:
                    return _reply(
                        200,
                        "Nanit sent you a code. Type it in.",
                        ok=True,
                        need_code=True,
                        mfa_token=needed.mfa_token,
                    )
                try:
                    babies = await api.get_babies(pair.access_token)
                except NanitError:
                    babies = []
            if not same_email and not {b.uid for b in babies} & set(settings.babies):
                # A real Nanit account, but not this family's: nothing is saved or shown.
                failures.append(now)
                return _reply(403, OTHER_ACCOUNT)
            session = tokens.Session(
                email=email,
                access_token=pair.access_token,
                refresh_token=pair.refresh_token,
                logged_in_at=datetime.now(UTC),
            )
            store = open_store(config)
            async with store.lock():
                await store.save(session)
            if settings is None:
                settings = Settings(
                    owner_email=email.lower(),
                    server_token=secrets.token_urlsafe(32),
                    mcp_secret=secrets.token_urlsafe(36),
                    created_at=datetime.now(UTC).isoformat(timespec="seconds"),
                )
                log.info("This copy now belongs to a Nanit account (first sign-in).")
            settings = replace(
                settings,
                owner_email=email.lower(),
                babies=tuple(b.uid for b in babies) or settings.babies,
                tz=_valid_tz(body.tz) or settings.tz,
                units=body.units or settings.units,
            )
            await save_settings(config, settings)
            remember(settings)
        except AuthError:
            failures.append(now)
            return _reply(401, "Nanit did not accept that email, password or code.")
        except ApiError:
            return _reply(502, "Could not reach Nanit. Try again in a minute.")
        except NanitError as exc:
            log.warning("Sign-in could not be saved: %s", type(exc).__name__)
            return _reply(502, "Signed in, but the session could not be saved. Try again.")
        log.info("Signed in to Nanit from the setup page: %s", tokens.describe_expiry(session))
        return _reply(
            200,
            "You are connected.",
            ok=True,
            babies=[{"uid": b.uid, "name": b.name} for b in babies],
            **addresses(request, settings),
        )

    @app.post("/setup/options")
    async def options(body: Options, request: Request) -> JSONResponse:
        """Change the time zone, units or baby. Needs the voice token the sign-in showed."""
        settings = await current_settings(fresh=True)
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        if (
            settings is None
            or scheme.lower() != "bearer"
            or not hmac.compare_digest(given.strip().encode(), settings.server_token.encode())
        ):
            return _reply(401, "Sign in again to change settings.")
        if body.tz and not _valid_tz(body.tz):
            return _reply(422, "That time zone is not one I know.")
        settings = replace(
            settings,
            tz=_valid_tz(body.tz) or settings.tz,
            units=body.units or settings.units,
            baby=body.baby or settings.baby,
        )
        await save_settings(config, settings)
        remember(settings)
        return _reply(200, "Saved.", ok=True, **addresses(request, settings))

    async def everything_else(scope, receive, send) -> None:
        if scope["type"] != "http":
            return
        try:
            settings = await current_settings()
        except NanitError:
            settings = None
        if settings is None:
            path = scope.get("path", "")
            message = NOTHING_THERE if path.startswith(MCP_PREFIX.rstrip("/")) else NOT_SET_UP
            await _reply(404, message)(scope, receive, send)
            return
        await inner_app(settings)(scope, receive, send)

    app.mount("", everything_else)
    return app
