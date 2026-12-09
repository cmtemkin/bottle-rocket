"""A tiny fake of the Nanit endpoints the client uses, served by aiohttp.web on 127.0.0.1.

The read calls in api.py: POST /login, POST /tokens/refresh, GET /babies and
GET /babies/{uid}/calendar. Like Nanit, a refresh rotates both tokens and invalidates the
old ones. Plus the write calls from diary_api.py: POST /babies/{uid}/diary/logs and
DELETE /babies/{uid}/diary/logs/{log_uid}.

The write handlers answer the way real Nanit did on 2026-12-07: 201 with the stored row under
"diary_log", 422 for a nursing entry without both durations, 200 with the row for a delete.
And as it did on 2026-12-08: 422 for an entry with no "comment" key.
They prove our code path; only a real write proves Nanit still behaves this way.
"""

from __future__ import annotations

import base64
import json
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import web

from nanit_logger.config import load_config

EMAIL = "parent@example.com"
PASSWORD = "correct horse"
MFA_CODE = "123456"
INGREDIENTS = {"tylenol": "Acetaminophen (paracetamol)", "motrin": "Ibuprofen"}
MFA_TOKEN = "mfa-token-abc"


def make_jwt(exp: float, **claims: Any) -> str:
    """An unsigned JWT-shaped token with the given exp (enough for decoding the claim)."""

    def part(obj: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()

    return f"{part({'alg': 'none'})}.{part({'exp': exp, **claims})}.sig"


@dataclass
class FakeNanit:
    mfa: bool = False
    babies: list[Any] = field(default_factory=lambda: [{"uid": "baby-1", "name": "Robin"}])
    calendar: dict[str, list[Any]] = field(default_factory=dict)
    access_lifetime: float = 3600.0
    calendar_body: Any = None  # when set, /calendar answers exactly this
    refresh_status: int | None = None  # force this status from /tokens/refresh
    valid_access: set[str] = field(default_factory=set)
    valid_refresh: set[str] = field(default_factory=set)
    requests: list[tuple[str, str, dict[str, Any]]] = field(default_factory=list)
    refresh_calls: int = 0
    create_returns_uid: bool = True  # False: the 201 answer has no uid
    create_status: int | None = None  # force this status (and create_text) from create
    create_text: str = ""
    delete_status: int | None = None  # force this status from delete (nothing is removed)
    delete_removes: bool = True  # False: answers 204 but keeps the entry
    medications: dict[str, str] = field(
        default_factory=lambda: {"tylenol": "Tylenol", "motrin": "Motrin", "gripe_water": "Gripe Water"}
    )  # id -> name, like the real list
    _counter: int = 0

    def issue(self) -> dict[str, str]:
        self._counter += 1
        access = make_jwt(time.time() + self.access_lifetime, n=self._counter)
        refresh = f"refresh-{self._counter}"
        self.valid_access.add(access)
        self.valid_refresh.add(refresh)
        return {"access_token": access, "refresh_token": refresh}

    def calls(self, path_prefix: str) -> list[dict[str, Any]]:
        return [data for _m, path, data in self.requests if path.startswith(path_prefix)]

    # --- handlers ---

    async def login(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.requests.append(("POST", "/login", body))
        if body.get("email") != EMAIL or body.get("password") != PASSWORD:
            return web.json_response({"message": "Invalid email or password"}, status=401)
        if self.mfa and "mfa_code" not in body:
            return web.json_response({"mfa_token": MFA_TOKEN}, status=482)
        if self.mfa and (body.get("mfa_token") != MFA_TOKEN or body.get("mfa_code") != MFA_CODE):
            return web.json_response({"message": "Invalid code"}, status=401)
        return web.json_response(self.issue(), status=201)

    async def refresh(self, request: web.Request) -> web.Response:
        body = await request.json()
        self.requests.append(("POST", "/tokens/refresh", body))
        self.refresh_calls += 1
        if self.refresh_status is not None:
            return web.json_response({}, status=self.refresh_status)
        old = body.get("refresh_token")
        if old not in self.valid_refresh:
            return web.json_response({"message": "not found"}, status=404)
        self.valid_refresh.discard(old)
        self.valid_access.discard(request.headers.get("Authorization"))
        return web.json_response(self.issue())

    def _authorized(self, request: web.Request) -> bool:
        return request.headers.get("Authorization") in self.valid_access

    async def get_babies(self, request: web.Request) -> web.Response:
        self.requests.append(("GET", "/babies", {}))
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        return web.json_response({"babies": self.babies})

    async def get_calendar(self, request: web.Request) -> web.Response:
        uid = request.match_info["uid"]
        start, end = int(request.query["start"]), int(request.query["end"])
        self.requests.append(("GET", f"/babies/{uid}/calendar", {"start": start, "end": end}))
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        if self.calendar_body is not None:
            return web.json_response(self.calendar_body)
        rows = [
            row
            for row in self.calendar.get(uid, [])
            if not isinstance(row, dict)
            or not isinstance(row.get("time"), int | float)
            or start <= row["time"] <= end
        ]
        return web.json_response({"calendar": rows})

    async def create_log(self, request: web.Request) -> web.Response:
        uid = request.match_info["uid"]
        body = await request.json()
        self.requests.append(("POST", f"/babies/{uid}/diary/logs", body))
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        if self.create_status is not None:
            return web.Response(status=self.create_status, text=self.create_text)
        if body.get("type") not in (
            "bottle_feed", "nursing", "diaper_change", "pumping", "sleep", "solids", "medication"
        ):  # fmt: skip
            return web.Response(  # as real Nanit answered an unknown type on 2026-12-08
                status=422, text='{"message": {"error": "unsupported-type"}}'
            )
        if body["type"] == "sleep" and "duration" not in body:
            return web.Response(
                status=422,
                text='{"message": {"problems": [{"pred": ["clojure.core/fn", ["%"], '
                '["clojure.core/contains?", "%", "duration"]]}]}}',
            )
        if body["type"] == "medication":
            given = body.get("medication_id")
            if given not in self.medications:  # as real Nanit answered on 2026-12-08
                return web.Response(
                    status=422, text='{"message": {"error": "unknown medication_id [%s]"}}' % given
                )
            if body.get("unit") not in (None, "ml", "drops", "tsp", "oz", "tablet", "application", "spray"):
                return web.Response(
                    status=422,
                    text='{"message": {"problems": [{"path": ["unit"], '
                    '"pred": "diary.web.schemas.logs/medication-units"}]}}',
                )
            body = {
                **body,
                "medication_name": self.medications[given],
                "is_custom": given.startswith("cmed_"),
            }
        if not isinstance(body.get("time"), int):
            return web.Response(
                status=422, text='{"message": "val: {} fails spec: :log/entry predicate: time"}'
            )
        if body["type"] == "nursing" and not {"left_duration", "right_duration"} <= body.keys():
            return web.Response(
                status=422,
                text='{"message": {"problems": [{"pred": ["clojure.core/contains?", "%", '
                '"right-duration"]}], "spec": "diary.web.schemas.logs/nursing-schema"}}',
            )
        if body["type"] == "bottle_feed" and not isinstance(body.get("feed_amount"), float):
            return web.Response(  # as real Nanit answered a whole-number amount on 2026-12-08
                status=422,
                text='{"message": {"problems": [{"path": ["feed-amount"], '
                '"pred": "clojure.core/float?"}]}}',
            )
        if "comment" not in body:
            return web.Response(
                status=422,
                text='{"message": {"problems": [{"pred": ["clojure.core/fn", ["%"], '
                '["clojure.core/contains?", "%", "comment"]]}]}}',
            )
        self._counter += 1
        log_uid = f"log-{self._counter}"
        row = {**body, "uid": log_uid, "created_at": time.time(), "user": {"name": "Test"}}
        self.calendar.setdefault(uid, []).append(row)
        answer = {"diary_log": row} if self.create_returns_uid else {"ok": True}
        return web.json_response(answer, status=201)

    async def get_medications(self, request: web.Request) -> web.Response:
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        rows = [
            {"id": key, "name": name, "category": None, "active_ingredient": INGREDIENTS.get(key),
             "is_custom": key.startswith("cmed_"), "last_dose_at": None}
            for key, name in self.medications.items()
        ]  # fmt: skip
        return web.json_response({"medications": rows})

    async def create_medication(self, request: web.Request) -> web.Response:
        uid = request.match_info["uid"]
        body = await request.json()
        self.requests.append(("POST", f"/babies/{uid}/diary/medications", body))
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        if "name" not in body:  # as real Nanit answered an empty body on 2026-12-08
            return web.Response(
                status=422,
                text='{"message": {"problems": [{"pred": ["clojure.core/fn", ["%"], '
                '["clojure.core/contains?", "%", "name"]]}]}}',
            )
        key = f"cmed_{len(self.medications) + 1}"
        self.medications[key] = body["name"]
        row = {"id": key, "name": body["name"], "category": None, "is_custom": True,
               "active_ingredient": None, "last_dose_at": None}  # fmt: skip
        return web.json_response({"medication": row}, status=201)

    async def delete_log(self, request: web.Request) -> web.Response:
        uid, log_uid = request.match_info["uid"], request.match_info["log_uid"]
        self.requests.append(("DELETE", f"/babies/{uid}/diary/logs/{log_uid}", {}))
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        if self.delete_status is not None:
            return web.Response(status=self.delete_status, text="Not Found")
        rows = self.calendar.get(uid, [])
        match = [r for r in rows if isinstance(r, dict) and r.get("uid") == log_uid]
        if not match:
            return web.Response(status=404, text="Not Found")
        if self.delete_removes:
            rows.remove(match[0])
        return web.json_response({"diary_log": match[0]}, status=200)

    async def echo(self, request: web.Request) -> web.Response:
        """Any other path: answers 418 with what it got, for raw_request tests."""
        if not self._authorized(request):
            return web.json_response({"message": "unauthorized"}, status=401)
        text = await request.text()
        self.requests.append((request.method, request.path, {"body": text}))
        return web.Response(status=418, text=f"{request.method} {request.path} {text}")


@asynccontextmanager
async def serve(fake: FakeNanit):
    """Run ``fake`` on 127.0.0.1 and yield its base URL."""
    app = web.Application()
    app.router.add_post("/login", fake.login)
    app.router.add_post("/tokens/refresh", fake.refresh)
    app.router.add_get("/babies", fake.get_babies)
    app.router.add_get("/babies/{uid}/calendar", fake.get_calendar)
    app.router.add_post("/babies/{uid}/diary/logs", fake.create_log)
    app.router.add_get("/babies/{uid}/diary/medications", fake.get_medications)
    app.router.add_post("/babies/{uid}/diary/medications", fake.create_medication)
    app.router.add_delete("/babies/{uid}/diary/logs/{log_uid}", fake.delete_log)
    app.router.add_route("*", "/{tail:.*}", fake.echo)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        await runner.cleanup()


def make_config(tmp_path: Path, base_url: str = "http://127.0.0.1:9", baby: str | None = None):
    env = {
        "NANIT_ENV_FILE": str(tmp_path / "missing.env"),
        "NANIT_TOKEN_FILE": str(tmp_path / "cfg" / "session.json"),
        "NANIT_API_BASE": base_url,
    }
    if baby:
        env["NANIT_BABY"] = baby
    return load_config(env)
