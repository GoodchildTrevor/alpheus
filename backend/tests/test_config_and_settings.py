"""Sanity checks of the constants and tests of the settings loader."""

from __future__ import annotations

from pathlib import Path

import pytest

from alpheus import config
from alpheus.exceptions import ConfigError
from alpheus.settings import load_settings


def test_config_values_are_consistent() -> None:
    """Check the relations between constants that the code relies on."""
    assert 1 <= config.FEED_PAGE_SIZE_DEFAULT <= config.FEED_PAGE_SIZE_MAX
    assert config.MIN_POLL_INTERVAL_SECONDS <= config.DEFAULT_POLL_INTERVAL_SECONDS
    assert config.DEFAULT_LOG_LEVEL in config.LOG_LEVELS
    assert config.TELEGRAM_BACKFILL_LIMIT > 0
    assert config.TELEGRAM_BATCH_LIMIT > 0
    assert not config.FEED_CURSOR_SEPARATOR.isdigit()
    assert len(config.LIKE_ESCAPE_CHAR) == 1

    attributes = [attribute for attribute, _ in config.TELEGRAM_ATTACHMENT_ATTRIBUTES]
    # A GIF is also a video and every media file is also a document.
    assert attributes.index("gif") < attributes.index("video") < attributes.index("document")


def test_load_settings_reads_values() -> None:
    """Read every supported variable from a given environment."""
    settings = load_settings(
        {
            config.ENV_DATABASE_URL: "sqlite://",
            config.ENV_TELEGRAM_API_ID: "12345",
            config.ENV_TELEGRAM_API_HASH: "abcdef",
            config.ENV_TELEGRAM_SESSION: "custom/me.session",
            config.ENV_TELEGRAM_PROXY: "socks5://127.0.0.1:10808",
            config.ENV_POLL_INTERVAL_SECONDS: "120",
            config.ENV_VK_TOKEN: "vk-token",
            config.ENV_VK_POLL_INTERVAL_SECONDS: "900",
            config.ENV_LOG_LEVEL: "debug",
        }
    )

    assert settings.vk_token == "vk-token"
    assert settings.vk_poll_interval_seconds == 900
    assert settings.database_url == "sqlite://"
    assert settings.telegram_api_id == 12345
    assert settings.telegram_api_hash == "abcdef"
    assert settings.telegram_session == Path("custom/me.session")
    assert settings.telegram_proxy == "socks5://127.0.0.1:10808"
    assert settings.poll_interval_seconds == 120
    assert settings.log_level == "DEBUG"


def test_load_settings_uses_defaults() -> None:
    """Fall back to the defaults when only the database URL is set."""
    settings = load_settings({config.ENV_DATABASE_URL: "sqlite://"})

    assert settings.telegram_api_id is None
    assert settings.telegram_api_hash is None
    assert settings.telegram_proxy is None
    assert settings.telegram_session == Path(config.DEFAULT_TELEGRAM_SESSION)
    assert settings.poll_interval_seconds == config.DEFAULT_POLL_INTERVAL_SECONDS
    assert settings.vk_token is None
    assert settings.vk_poll_interval_seconds == config.DEFAULT_VK_POLL_INTERVAL_SECONDS
    assert settings.log_level == config.DEFAULT_LOG_LEVEL


def test_load_settings_requires_database_url() -> None:
    """Refuse to start without a database URL."""
    with pytest.raises(ConfigError, match=config.ENV_DATABASE_URL):
        load_settings({})


@pytest.mark.parametrize(
    ("name", "value"),
    [
        (config.ENV_TELEGRAM_API_ID, "not-a-number"),
        (config.ENV_POLL_INTERVAL_SECONDS, "5"),
        (config.ENV_VK_POLL_INTERVAL_SECONDS, "30"),
        (config.ENV_LOG_LEVEL, "LOUD"),
        (config.ENV_BACKFILL_LIMIT, "0"),
        (config.ENV_BACKFILL_LIMIT, "51"),
    ],
)
def test_load_settings_rejects_invalid_values(name: str, value: str) -> None:
    """Reject a non-integer id, a too short interval and an unknown log level.

    :param name: Name of the variable under test.
    :param value: Invalid value of the variable.
    """
    with pytest.raises(ConfigError, match=name):
        load_settings({config.ENV_DATABASE_URL: "sqlite://", name: value})


def test_settings_repr_hides_secrets() -> None:
    """Keep secrets out of the text form of the settings."""
    settings = load_settings(
        {
            config.ENV_DATABASE_URL: "postgresql+psycopg://user:db-secret@host/db",
            config.ENV_TELEGRAM_API_ID: "12345",
            config.ENV_TELEGRAM_API_HASH: "hash-secret",
            config.ENV_TELEGRAM_PROXY: "socks5://user:proxy-secret@127.0.0.1:1080",
            config.ENV_VK_TOKEN: "vk-secret",
        }
    )

    text = repr(settings)
    assert "vk-secret" not in text
    assert "db-secret" not in text
    assert "hash-secret" not in text
    assert "proxy-secret" not in text
    assert "12345" not in text


def test_load_settings_reads_backfill_limit() -> None:
    """Read the first-collection depth; unset keeps the platform defaults."""
    assert load_settings({config.ENV_DATABASE_URL: "sqlite://"}).backfill_limit is None
    settings = load_settings(
        {config.ENV_DATABASE_URL: "sqlite://", config.ENV_BACKFILL_LIMIT: "10"}
    )
    assert settings.backfill_limit == 10
