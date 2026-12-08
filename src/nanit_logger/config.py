"""Settings, read from environment variables and an optional .env file.

Nothing about the account is hardcoded: the email, the session file and the baby are all
settings, so moving to a dedicated caregiver account is a config change plus `nanit login`.
The Nanit password is never a setting; `nanit login` asks for it and does not store it.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_API_BASE = "https://api.nanit.com"
DEFAULT_TOKEN_FILE = "~/.config/nanit-logger/session.json"
DEFAULT_TZ = "America/New_York"
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
DEFAULT_BLOB_API = "https://vercel.com/api/blob"
SESSION_STORES = ("file", "vercel-blob")


@dataclass(frozen=True)
class Config:
    email: str | None
    token_file: Path
    baby: str | None  # name or uid; None means "the only baby on the account"
    tz: ZoneInfo
    units: str  # "oz" or "ml": how bottle amounts are shown
    api_base: str
    server_token: str | None = field(repr=False)
    server_host: str
    server_port: int
    # Secret last part of the connector address (/mcp/<secret>); None = no connector.
    mcp_secret: str | None = field(default=None, repr=False)
    # Where the session is kept: "file" (token_file) or "vercel-blob" (see stores.py).
    session_store: str = "file"
    blob_token: str | None = field(default=None, repr=False)
    # Set by Vercel when a Blob store is connected without a static token (the Deploy button
    # does this): the store is then opened with the short-lived token Vercel gives each request.
    blob_store_id: str | None = None
    blob_api: str = DEFAULT_BLOB_API  # only tests change these two
    blob_read_base: str | None = None


def read_env_file(path: Path) -> dict[str, str]:
    """Parse KEY=VALUE lines. Blank lines and # comments are skipped, quotes are stripped."""
    values: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return values
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.removeprefix("export ").strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            values[key] = value
    return values


def load_config(env: Mapping[str, str] | None = None) -> Config:
    """Build the Config. Real environment variables win over the .env file.

    The .env file is NANIT_ENV_FILE when set, otherwise ./.env.
    """
    real = dict(os.environ if env is None else env)
    env_file = Path(real.get("NANIT_ENV_FILE") or ".env").expanduser()
    merged = {**read_env_file(env_file), **real}

    def get(name: str) -> str | None:
        value = merged.get(name, "").strip()
        return value or None

    units = (get("NANIT_UNITS") or "oz").lower()
    if units not in ("oz", "ml"):
        raise ValueError(f"NANIT_UNITS must be oz or ml, not {units!r}")

    session_store = (get("NANIT_SESSION_STORE") or "file").lower()
    if session_store not in SESSION_STORES:
        raise ValueError(
            f"NANIT_SESSION_STORE must be one of {', '.join(SESSION_STORES)}, "
            f"not {session_store!r}"
        )

    return Config(
        email=get("NANIT_EMAIL"),
        token_file=Path(get("NANIT_TOKEN_FILE") or DEFAULT_TOKEN_FILE).expanduser(),
        baby=get("NANIT_BABY"),
        tz=ZoneInfo(get("NANIT_TZ") or DEFAULT_TZ),
        units=units,
        api_base=(get("NANIT_API_BASE") or DEFAULT_API_BASE).rstrip("/"),
        server_token=get("NANIT_SERVER_TOKEN"),
        server_host=get("NANIT_SERVER_HOST") or DEFAULT_HOST,
        server_port=int(get("NANIT_SERVER_PORT") or DEFAULT_PORT),
        mcp_secret=get("NANIT_MCP_SECRET"),
        session_store=session_store,
        blob_token=get("BLOB_READ_WRITE_TOKEN"),
        blob_store_id=get("BLOB_STORE_ID"),
        blob_api=(get("NANIT_BLOB_API") or DEFAULT_BLOB_API).rstrip("/"),
        blob_read_base=get("NANIT_BLOB_READ_BASE"),
    )
