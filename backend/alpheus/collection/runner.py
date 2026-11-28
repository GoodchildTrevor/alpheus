"""Running the collectors of several platforms side by side in one event loop."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Sequence

from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.events.grouping import run_events_loop
from alpheus.exceptions import AlpheusError
from alpheus.feed.search import index_missing
from alpheus.maintenance.cleanup import run_cleanup_loop
from alpheus.rss import collector as rss_collector
from alpheus.settings import Settings
from alpheus.telegram import collector as telegram_collector
from alpheus.vk import collector as vk_collector

logger = logging.getLogger(__name__)


async def run_collectors(
    settings: Settings,
    session_factory: sessionmaker[Session],
    platforms: Sequence[str],
    *,
    once: bool = False,
) -> bool:
    """Run the collectors of the given platforms until they stop.

    The collectors do not depend on each other: when one stops with an error, the
    others go on.

    :param settings: Runtime settings with the credentials of the platforms.
    :param session_factory: Factory of database sessions.
    :param platforms: Platforms to collect, values of ``config.COLLECTOR_PLATFORMS``.
    :param once: Run one cycle per platform and return.
    :return: ``True`` when every collector ended without an error.
    """
    collectors = {
        config.PLATFORM_TELEGRAM: telegram_collector.run_collector,
        config.PLATFORM_VK: vk_collector.run_collector,
        config.PLATFORM_RSS: rss_collector.run_collector,
    }
    # New posts are indexed for search when stored; posts stored by an older version of
    # the collector are indexed here once.
    index_missing(session_factory)
    # Events are updated beside the endless collectors when the embeddings API is set;
    # the task ends together with them.
    events_task = None
    if not once and settings.embeddings_url:
        events_task = asyncio.create_task(run_events_loop(settings, session_factory))
    # Old posts are deleted once a day when ALPHEUS_KEEP_DAYS is set.
    cleanup_task = None
    if not once and settings.keep_days is not None:
        cleanup_task = asyncio.create_task(run_cleanup_loop(settings, session_factory))
    try:
        results = await asyncio.gather(
            *(
                _logged_end(platform, collectors[platform](settings, session_factory, once=once))
                for platform in platforms
            ),
            return_exceptions=True,
        )
    finally:
        for task in (events_task, cleanup_task):
            if task is not None:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task

    return not any(isinstance(result, Exception) for result in results)


async def _logged_end(platform: str, collector: Awaitable[None]) -> None:
    """Run one collector and log its error at once, not when the other collectors end.

    In the endless mode the other collectors never end, so an error kept by ``gather``
    would stay unseen.

    :param platform: Platform of the collector, for the log.
    :param collector: The running collector.
    :raises Exception: The collector's error, after it is logged.
    """
    try:
        await collector
    except AlpheusError as err:
        logger.error("The %s collector stopped: %s", platform, err)
        raise
    except Exception:
        logger.exception("The %s collector crashed", platform)
        raise


async def run_sync(
    settings: Settings, session_factory: sessionmaker[Session], platforms: Sequence[str]
) -> dict[str, int]:
    """Refresh the source lists of the given platforms once, without collecting posts.

    Only VK has a list to import. Telegram channels are added by link and do not follow
    the account's subscriptions, so Telegram is skipped.

    :param settings: Runtime settings with the credentials of the platforms.
    :param session_factory: Factory of database sessions.
    :param platforms: Platforms to sync, values of ``config.COLLECTOR_PLATFORMS``.
    :return: Number of sources created, by platform that has a list.
    :raises AlpheusError: If a platform is not set up or rejects the credentials.
    """
    syncers = {config.PLATFORM_VK: vk_collector.run_sync}
    created = {}
    for platform in platforms:
        if platform in syncers:
            created[platform] = await syncers[platform](settings, session_factory)
    return created
