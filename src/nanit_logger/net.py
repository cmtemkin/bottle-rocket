"""The one place that opens HTTP sessions, so every call trusts the same certificates.

Python from python.org on a Mac ships with no CA certificates until its "Install
Certificates" script is run, and every HTTPS call then fails with a certificate error.
When Python's default trust store is empty, the operating system's bundle is used instead.
"""

from __future__ import annotations

import os
import ssl
from typing import Any

import aiohttp

# System CA bundles to fall back on (macOS first). Only read when Python has none of its own.
SYSTEM_CA_FILES = ("/etc/ssl/cert.pem",)


def ssl_context() -> ssl.SSLContext:
    """Python's default verifying context, plus the system bundle when it came up empty."""
    context = ssl.create_default_context()
    if not context.cert_store_stats()["x509_ca"]:
        for path in SYSTEM_CA_FILES:
            if os.path.exists(path):
                context.load_verify_locations(cafile=path)
                break
    return context


def new_session(**kwargs: Any) -> aiohttp.ClientSession:
    """An aiohttp session that honours proxy settings and verifies certificates."""
    connector = aiohttp.TCPConnector(ssl=ssl_context())
    return aiohttp.ClientSession(connector=connector, trust_env=True, **kwargs)
