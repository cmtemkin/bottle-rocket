"""net.py: the HTTP session trusts the system CA bundle when Python has none of its own."""

from __future__ import annotations

import asyncio
import ssl

from nanit_logger import net


class _EmptyContext:
    """Stands in for a default context that came up with no CA certificates."""

    def __init__(self, loaded: int = 0) -> None:
        self.loaded = loaded
        self.cafiles: list[str] = []

    def cert_store_stats(self) -> dict[str, int]:
        return {"x509": self.loaded, "crl": 0, "x509_ca": self.loaded}

    def load_verify_locations(self, cafile: str) -> None:
        self.cafiles.append(cafile)


def test_empty_trust_store_falls_back_to_the_system_bundle(monkeypatch, tmp_path):
    bundle = tmp_path / "cert.pem"
    bundle.write_text("")
    context = _EmptyContext()
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    monkeypatch.setattr(net, "SYSTEM_CA_FILES", (str(tmp_path / "missing.pem"), str(bundle)))
    assert net.ssl_context() is context
    assert context.cafiles == [str(bundle)]


def test_a_working_trust_store_is_left_alone(monkeypatch, tmp_path):
    bundle = tmp_path / "cert.pem"
    bundle.write_text("")
    context = _EmptyContext(loaded=140)
    monkeypatch.setattr(ssl, "create_default_context", lambda: context)
    monkeypatch.setattr(net, "SYSTEM_CA_FILES", (str(bundle),))
    net.ssl_context()
    assert context.cafiles == []


def test_no_bundle_anywhere_still_returns_a_verifying_context(monkeypatch, tmp_path):
    monkeypatch.setattr(net, "SYSTEM_CA_FILES", (str(tmp_path / "missing.pem"),))
    context = net.ssl_context()
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname is True


def test_new_session_verifies_certificates_and_honours_proxy_settings():
    async def run() -> None:
        async with net.new_session() as http:
            assert http.trust_env is True
            context = http.connector._ssl  # the context every request uses
            assert isinstance(context, ssl.SSLContext)
            assert context.verify_mode == ssl.CERT_REQUIRED

    asyncio.run(run())
