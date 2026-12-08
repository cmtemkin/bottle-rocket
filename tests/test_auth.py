"""auth.login / session_info / logout against a local fake Nanit."""

from __future__ import annotations

import asyncio
import logging
import os
import stat

import pytest
from nanit_server import EMAIL, MFA_CODE, MFA_TOKEN, PASSWORD, FakeNanit, make_config, serve

from nanit_logger import auth
from nanit_logger.errors import ApiError, AuthError


def do_login(tmp_path, fake, password=PASSWORD, code=MFA_CODE):
    prompts = []

    def get_code():
        prompts.append(1)
        return code

    async def main():
        async with serve(fake) as base:
            config = make_config(tmp_path, base)
            return config, await auth.login(config, EMAIL, password, get_code)

    config, info = asyncio.run(main())
    return config, info, prompts


def test_login_without_mfa_stores_0600_session_without_password(tmp_path, caplog):
    fake = FakeNanit()
    with caplog.at_level(logging.INFO, logger="nanit_logger"):
        config, info, prompts = do_login(tmp_path, fake)
    assert prompts == []
    path = config.token_file
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    text = path.read_text()
    assert PASSWORD not in text
    assert info.email == EMAIL and info.location == str(path)
    assert info.logged_in_at is not None and info.refreshed_at is None
    assert info.access_expires_at is not None  # the fake issues JWT access tokens
    assert info.refresh_expires_at is None  # ...and opaque refresh tokens
    assert "Logged in" in caplog.text and "refresh token expiry unknown" in caplog.text
    assert PASSWORD not in caplog.text
    for token in fake.valid_access | fake.valid_refresh:
        assert token not in caplog.text
        assert token not in repr(info)


def test_login_with_mfa_prompts_once_and_sends_code(tmp_path):
    fake = FakeNanit(mfa=True)
    config, info, prompts = do_login(tmp_path, fake)
    assert prompts == [1]
    first, second = fake.calls("/login")
    assert "mfa_token" not in first
    assert second["mfa_token"] == MFA_TOKEN and second["mfa_code"] == MFA_CODE
    assert asyncio.run(auth.session_info(config)) == info


def test_wrong_password(tmp_path):
    with pytest.raises(AuthError, match="Wrong email or password"):
        do_login(tmp_path, FakeNanit(), password="wrong")
    assert not (tmp_path / "cfg" / "session.json").exists()


def test_wrong_mfa_code(tmp_path):
    with pytest.raises(AuthError, match="MFA code"):
        do_login(tmp_path, FakeNanit(mfa=True), code="000000")


def test_unreachable(tmp_path):
    config = make_config(tmp_path, "http://127.0.0.1:9")
    with pytest.raises(ApiError):
        asyncio.run(auth.login(config, EMAIL, PASSWORD, lambda: "1"))


def test_session_info_and_logout(tmp_path):
    config = make_config(tmp_path)
    assert asyncio.run(auth.session_info(config)) is None
    assert asyncio.run(auth.logout(config)) is False
    config, _info, _ = do_login(tmp_path, FakeNanit())
    assert asyncio.run(auth.session_info(config)) is not None
    assert asyncio.run(auth.logout(config)) is True
    assert asyncio.run(auth.session_info(config)) is None
