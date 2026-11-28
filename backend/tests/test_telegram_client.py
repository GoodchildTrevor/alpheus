"""Tests of the proxy parsing and of the client creation checks."""

from __future__ import annotations

import asyncio

import pytest
from telethon.errors import PasswordHashInvalidError

from alpheus import config
from alpheus.exceptions import ConfigError, TelegramLoginError
from alpheus.settings import load_settings
from alpheus.telegram import client as telegram_client
from alpheus.telegram.client import create_client, parse_proxy


def test_parse_socks5_proxy_with_credentials() -> None:
    """Split a SOCKS5 URL into the settings Telethon expects."""
    assert parse_proxy("socks5://user:secret@127.0.0.1:10808") == {
        "proxy_type": "socks5",
        "addr": "127.0.0.1",
        "port": 10808,
        "username": "user",
        "password": "secret",
        "rdns": True,
    }


def test_parse_http_proxy_without_credentials() -> None:
    """Accept an HTTP proxy without a user name."""
    proxy = parse_proxy("http://127.0.0.1:10808")

    assert proxy["proxy_type"] == "http"
    assert proxy["username"] is None
    assert proxy["password"] is None


@pytest.mark.parametrize(
    "proxy_url",
    [
        "https://user:secret@127.0.0.1:10808",
        "socks5://user:secret@127.0.0.1",
        "socks5://user:secret@127.0.0.1:port",
        "user:secret@127.0.0.1:10808",
    ],
)
def test_parse_proxy_rejects_bad_urls_without_leaking_them(proxy_url: str) -> None:
    """Reject an unsupported scheme and a missing or invalid port.

    The error text must not repeat the URL, because it may hold a password.

    :param proxy_url: Invalid proxy URL.
    """
    with pytest.raises(ConfigError) as error:
        parse_proxy(proxy_url)

    assert "secret" not in str(error.value)
    assert config.ENV_TELEGRAM_PROXY in str(error.value)


class _WrongPasswordClient:
    """Stand-in for a Telethon client whose sign-in fails at the two-step password."""

    def __init__(self) -> None:
        self.disconnected = False

    async def start(self) -> None:
        """Fail as Telethon does after the last wrong password."""
        raise PasswordHashInvalidError(request=None)

    async def disconnect(self) -> None:
        """Record that the connection was closed."""
        self.disconnected = True


def test_login_reports_wrong_password_without_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    """Turn a wrong two-step password into a one-line error and close the connection.

    :param monkeypatch: Pytest fixture that replaces the client factory.
    """
    fake = _WrongPasswordClient()
    monkeypatch.setattr(telegram_client, "create_client", lambda settings: fake)
    settings = load_settings({config.ENV_DATABASE_URL: "sqlite://"})

    with pytest.raises(TelegramLoginError, match="two-step"):
        asyncio.run(telegram_client.login(settings))

    assert fake.disconnected


def test_create_client_requires_credentials() -> None:
    """Refuse to create a client without the API id and hash."""
    settings = load_settings({config.ENV_DATABASE_URL: "sqlite://"})

    with pytest.raises(ConfigError, match=config.ENV_TELEGRAM_API_ID):
        create_client(settings)
