"""Creation of the Telethon client, sign-in and proxy settings."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import urlsplit

from telethon import TelegramClient
from telethon.errors import PasswordHashInvalidError

from alpheus import config
from alpheus.exceptions import ConfigError, TelegramLoginError, TelegramNotAuthorizedError
from alpheus.settings import Settings
from alpheus.telegram.proxy_port import current_proxy


def parse_proxy(proxy_url: str) -> dict[str, Any]:
    """Convert a proxy URL into the proxy settings Telethon expects.

    :param proxy_url: URL such as ``socks5://127.0.0.1:10808`` or ``http://user:pw@host:3128``.
    :return: Proxy settings for ``TelegramClient(proxy=...)``.
    :raises ConfigError: If the scheme is not supported or the host or port is missing.
        The URL itself is not reported, because it may hold a password.
    """
    try:
        parsed = urlsplit(proxy_url)
        port = parsed.port
    except ValueError as err:
        raise ConfigError(f"{config.ENV_TELEGRAM_PROXY} is not a valid URL") from err

    if parsed.scheme not in config.TELEGRAM_PROXY_SCHEMES or not parsed.hostname or not port:
        raise ConfigError(
            f"{config.ENV_TELEGRAM_PROXY} must look like scheme://host:port with a scheme of: "
            f"{', '.join(config.TELEGRAM_PROXY_SCHEMES)}"
        )
    return {
        "proxy_type": parsed.scheme,
        "addr": parsed.hostname,
        "port": port,
        "username": parsed.username,
        "password": parsed.password,
        # Resolve host names on the proxy side, so DNS requests do not bypass it.
        "rdns": True,
    }


def create_client(settings: Settings) -> TelegramClient:
    """Create a Telethon client that is not connected yet.

    Call this inside a running event loop, because Telethon binds the client to it.

    :param settings: Runtime settings with the Telegram credentials.
    :return: The client.
    :raises ConfigError: If the API credentials are missing, the proxy URL is invalid, or
        the proxy process (``ALPHEUS_TELEGRAM_PROXY_PROCESS``) does not listen.
    """
    if settings.telegram_api_id is None or not settings.telegram_api_hash:
        raise ConfigError(
            f"Telegram API credentials are missing: set {config.ENV_TELEGRAM_API_ID} "
            f"and {config.ENV_TELEGRAM_API_HASH}"
        )
    # The proxy app may have moved to another port, or another VPN app may be on, since the
    # last client: the proxy is looked up each time.
    proxy_url = current_proxy(settings.telegram_proxy, settings.telegram_proxy_process)
    proxy = parse_proxy(proxy_url) if proxy_url else None
    settings.telegram_session.parent.mkdir(parents=True, exist_ok=True)
    return TelegramClient(
        str(settings.telegram_session),
        settings.telegram_api_id,
        settings.telegram_api_hash,
        proxy=proxy,
        flood_sleep_threshold=config.TELEGRAM_FLOOD_SLEEP_THRESHOLD_SECONDS,
    )


@asynccontextmanager
async def authorized_client(settings: Settings) -> AsyncIterator[TelegramClient]:
    """Connect with the saved session and disconnect at the end.

    ``async with client`` is not used on purpose: it calls ``start()``, which would ask
    for a phone number in a process that has no terminal.

    :param settings: Runtime settings with the Telegram credentials.
    :return: Async iterator that yields the connected, signed-in client.
    :raises TelegramNotAuthorizedError: If the session is missing or signed out.
    :raises ConfigError: If the credentials or the proxy URL are invalid.
    """
    client = create_client(settings)
    await client.connect()
    try:
        if not await client.is_user_authorized():
            raise TelegramNotAuthorizedError(
                "The Telegram session is not signed in; run `alpheus telegram-login` first"
            )
        yield client
    finally:
        await client.disconnect()


async def login(settings: Settings) -> str:
    """Sign in to Telegram interactively and save the session file.

    Telethon asks in the terminal for the phone number, the login code and, when set, the
    two-step password (with hidden input).

    :param settings: Runtime settings with the Telegram credentials.
    :return: Display name of the signed-in account.
    :raises ConfigError: If the credentials or the proxy URL are invalid.
    :raises TelegramLoginError: If every try of the two-step password was wrong.
    """
    client = create_client(settings)
    try:
        try:
            await client.start()
        except PasswordHashInvalidError as err:
            raise TelegramLoginError(
                "The two-step (cloud) password was wrong in every try; the session is not "
                "signed in. Find the password or reset it in a Telegram app, then run "
                "telegram-login again."
            ) from err
        me = await client.get_me()
        name_parts = [me.first_name, me.last_name]
        return " ".join(part for part in name_parts if part) or str(me.id)
    finally:
        await client.disconnect()
