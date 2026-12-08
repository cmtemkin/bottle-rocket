"""Entry point for running the voice server on Vercel. Not used on the Mac (`nanit serve`).

Vercel looks for a FastAPI instance named ``app`` in this file. It is the same app that
`nanit serve` runs: POST /log, GET /summary and GET /health, behind NANIT_SERVER_TOKEN,
plus the connector address /mcp/<NANIT_MCP_SECRET> when that secret is set.

Vercel has no disk that outlasts a request, so here the Nanit session is kept in a private
Vercel Blob store (stores.py) and this refuses to start without one. See "Running on Vercel"
in the README for the settings and for how the session gets there (`nanit login` on the Mac).
"""

import logging
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent / "src"))

from nanit_logger.config import load_config  # noqa: E402
from nanit_logger.server import create_app  # noqa: E402
from nanit_logger.stores import BlobStore, open_store  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

os.environ.setdefault("NANIT_SESSION_STORE", "vercel-blob")
config = load_config()
if config.server_token and not isinstance(open_store(config), BlobStore):
    # also raises when the Blob token is missing
    raise RuntimeError("On Vercel, NANIT_SESSION_STORE must be vercel-blob.")



def build():
    if config.server_token:
        return create_app(config)  # raises when NANIT_SERVER_TOKEN is too short
    # No token set: this is a shared copy that sets itself up from its own home page.
    from nanit_logger.selfsetup import create_selfsetup_app

    return create_selfsetup_app(config)


app = build()  # Vercel wants this exact shape: a top-level assignment named app
