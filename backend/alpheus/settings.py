"""Runtime settings read from environment variables."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from alpheus import config
from alpheus.exceptions import ConfigError


@dataclass(frozen=True)
class Settings:
    """Runtime settings of one Alpheus process.

    Secret fields are left out of ``repr``, so a logged settings object cannot leak them.
    """

    database_url: str = field(repr=False)
    telegram_api_id: int | None = field(default=None, repr=False)
    telegram_api_hash: str | None = field(default=None, repr=False)
    telegram_session: Path = Path(config.DEFAULT_TELEGRAM_SESSION)
    telegram_proxy: str | None = field(default=None, repr=False)
    # Start of the proxy process name; its current port replaces the one in the proxy URL.
    telegram_proxy_process: str | None = None
    poll_interval_seconds: int = config.DEFAULT_POLL_INTERVAL_SECONDS
    vk_token: str | None = field(default=None, repr=False)
    vk_poll_interval_seconds: int = config.DEFAULT_VK_POLL_INTERVAL_SECONDS
    log_level: str = config.DEFAULT_LOG_LEVEL
    embeddings_url: str | None = None
    embeddings_model: str = config.DEFAULT_EMBEDDINGS_MODEL
    embeddings_key: str | None = field(default=None, repr=False)
    media_dir: Path = config.DEFAULT_MEDIA_DIR
    # Days posts are kept after their collection; None switches the cleanup off.
    keep_days: int | None = None
    # Newest posts taken at the first collection of a source; None keeps the platform defaults.
    backfill_limit: int | None = None


def _read_text(environ: Mapping[str, str], name: str) -> str | None:
    """Read an optional text variable.

    :param environ: Environment to read from.
    :param name: Name of the variable.
    :return: The stripped value, or ``None`` when the variable is unset or empty.
    """
    value = environ.get(name, "").strip()
    return value or None


def _read_int(environ: Mapping[str, str], name: str) -> int | None:
    """Read an optional integer variable.

    :param environ: Environment to read from.
    :param name: Name of the variable.
    :return: The integer value, or ``None`` when the variable is unset or empty.
    :raises ConfigError: If the value is not an integer. The value itself is not reported,
        because the variable may hold a secret.
    """
    value = _read_text(environ, name)
    if value is None:
        return None
    try:
        return int(value)
    except ValueError as err:
        raise ConfigError(f"Environment variable {name} must be an integer") from err


def _read_interval(environ: Mapping[str, str], name: str, default: int, minimum: int) -> int:
    """Read an optional pause between collection cycles.

    :param environ: Environment to read from.
    :param name: Name of the variable.
    :param default: Value used when the variable is unset.
    :param minimum: Smallest allowed value, in seconds.
    :return: The pause in seconds.
    :raises ConfigError: If the value is not an integer or is below the minimum.
    """
    value = _read_int(environ, name)
    if value is None:
        return default
    if value < minimum:
        raise ConfigError(f"{name} must be at least {minimum} seconds")
    return value


def load_settings(environ: Mapping[str, str] | None = None) -> Settings:
    """Build the settings from environment variables.

    :param environ: Environment to read from; the process environment when omitted.
    :return: Validated settings.
    :raises ConfigError: If the database URL is missing or a value is invalid.
    """
    env = os.environ if environ is None else environ

    database_url = _read_text(env, config.ENV_DATABASE_URL)
    if database_url is None:
        raise ConfigError(f"Environment variable {config.ENV_DATABASE_URL} is not set")

    poll_interval = _read_interval(
        env,
        config.ENV_POLL_INTERVAL_SECONDS,
        config.DEFAULT_POLL_INTERVAL_SECONDS,
        config.MIN_POLL_INTERVAL_SECONDS,
    )
    vk_poll_interval = _read_interval(
        env,
        config.ENV_VK_POLL_INTERVAL_SECONDS,
        config.DEFAULT_VK_POLL_INTERVAL_SECONDS,
        config.MIN_VK_POLL_INTERVAL_SECONDS,
    )

    keep_days = _read_int(env, config.ENV_KEEP_DAYS)
    if keep_days is not None and keep_days < config.MIN_KEEP_DAYS:
        raise ConfigError(f"{config.ENV_KEEP_DAYS} must be at least {config.MIN_KEEP_DAYS} days")

    backfill_limit = _read_int(env, config.ENV_BACKFILL_LIMIT)
    if backfill_limit is not None and not (
        config.MIN_BACKFILL_LIMIT <= backfill_limit <= config.MAX_BACKFILL_LIMIT
    ):
        raise ConfigError(
            f"{config.ENV_BACKFILL_LIMIT} must be from {config.MIN_BACKFILL_LIMIT} "
            f"to {config.MAX_BACKFILL_LIMIT}"
        )

    log_level = (_read_text(env, config.ENV_LOG_LEVEL) or config.DEFAULT_LOG_LEVEL).upper()
    if log_level not in config.LOG_LEVELS:
        raise ConfigError(
            f"{config.ENV_LOG_LEVEL} must be one of: {', '.join(config.LOG_LEVELS)}"
        )

    return Settings(
        database_url=database_url,
        telegram_api_id=_read_int(env, config.ENV_TELEGRAM_API_ID),
        telegram_api_hash=_read_text(env, config.ENV_TELEGRAM_API_HASH),
        telegram_session=Path(
            _read_text(env, config.ENV_TELEGRAM_SESSION) or config.DEFAULT_TELEGRAM_SESSION
        ),
        telegram_proxy=_read_text(env, config.ENV_TELEGRAM_PROXY),
        telegram_proxy_process=_read_text(env, config.ENV_TELEGRAM_PROXY_PROCESS),
        poll_interval_seconds=poll_interval,
        vk_token=_read_text(env, config.ENV_VK_TOKEN),
        vk_poll_interval_seconds=vk_poll_interval,
        log_level=log_level,
        embeddings_url=_read_text(env, config.ENV_EMBEDDINGS_URL),
        embeddings_model=(
            _read_text(env, config.ENV_EMBEDDINGS_MODEL) or config.DEFAULT_EMBEDDINGS_MODEL
        ),
        embeddings_key=_read_text(env, config.ENV_EMBEDDINGS_KEY),
        media_dir=Path(_read_text(env, config.ENV_MEDIA_DIR) or config.DEFAULT_MEDIA_DIR),
        keep_days=keep_days,
        backfill_limit=backfill_limit,
    )
