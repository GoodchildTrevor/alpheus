"""Application factory of the HTTP API.

Start it with ``uvicorn alpheus.api.app:create_app --factory``.
"""

from __future__ import annotations

import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.api.routes import router
from alpheus.db.engine import create_db_engine, create_session_factory, init_db
from alpheus.events.grouping import model_key
from alpheus.exceptions import ConfigError
from alpheus.feed.muting import refresh_muted_items
from alpheus.feed.search import index_missing
from alpheus.logging_setup import configure_logging
from alpheus.settings import load_settings
from alpheus.sources.links import VkOpener
from alpheus.telegram.proxy_port import current_proxy
from alpheus.vk.client import VkClient, open_client


@asynccontextmanager
async def _vk_not_set_up() -> AsyncIterator[VkClient]:
    """Stand in for the VK client opener when the app is built without settings.

    :return: Never yields.
    :raises ConfigError: Always.
    """
    raise ConfigError("VK is not set up in this process")
    yield  # pragma: no cover


def create_app(
    session_factory: sessionmaker[Session] | None = None,
    media_dir: Path | None = None,
    embeddings_model: str = config.DEFAULT_EMBEDDINGS_MODEL,
) -> FastAPI:
    """Create the FastAPI application.

    Without arguments this is the entry point of the API process: it reads the settings
    from the environment, configures logging and creates missing tables. Tests pass their
    own session factory and skip all of that.

    :param session_factory: Ready session factory; built from the environment when omitted.
    :param media_dir: Folder of downloaded images served under ``config.MEDIA_URL_PREFIX``;
        taken from the settings when the factory is built from the environment.
    :param embeddings_model: Model whose stored vectors build the events again when the
        reader switches a source's events; taken from the settings with the environment.
    :return: The application.
    :raises ConfigError: If the factory is built from the environment and a setting is
        missing or invalid.
    """
    open_vk: VkOpener = _vk_not_set_up
    # Sites added by link go through the Telegram proxy with its current port, like the
    # collector; without settings (tests) they connect directly.
    feed_proxy: Callable[[], str | None] | None = None
    if session_factory is None:
        settings = load_settings()
        open_vk = partial(open_client, settings)
        feed_proxy = partial(
            current_proxy, settings.telegram_proxy, settings.telegram_proxy_process
        )
        configure_logging(settings.log_level)
        engine = create_db_engine(settings.database_url)
        init_db(engine)
        session_factory = create_session_factory(engine)
        media_dir = media_dir or settings.media_dir
        embeddings_model = settings.embeddings_model
        # Muted-post matches may be missing in a database written by an older version.
        with session_factory() as session:
            refresh_muted_items(session)
            session.commit()
        # Older posts get their search form in the background; until then search uses
        # their raw text.
        threading.Thread(
            target=index_missing, args=(session_factory,), name="search-index", daemon=True
        ).start()

    app = FastAPI(title=config.APP_TITLE)
    app.state.session_factory = session_factory
    app.state.events_key = model_key(embeddings_model)
    # VK images are cached in the media folder; tests replace the transport with a mock.
    app.state.media_dir = media_dir
    app.state.vk_image_transport = None
    # Adding VK communities by link calls the VK API; tests replace the opener.
    app.state.open_vk = open_vk
    # Adding site feeds downloads them; tests replace the transport with a mock.
    app.state.rss_transport = None
    app.state.feed_proxy = feed_proxy
    app.include_router(router, prefix=config.API_PREFIX)
    if media_dir is not None:
        # Only the Telegram previews are served as files: a media folder set to the data
        # folder by mistake must not hand out the database or the Telegram session. The
        # folder may not exist before the first Telegram collection.
        telegram_dir = media_dir / config.TELEGRAM_MEDIA_SUBDIR
        telegram_dir.mkdir(parents=True, exist_ok=True)
        app.mount(
            f"{config.MEDIA_URL_PREFIX}/{config.TELEGRAM_MEDIA_SUBDIR}",
            StaticFiles(directory=telegram_dir),
            name="media",
        )
    return app
