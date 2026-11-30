"""Collection of entries from the RSS and Atom feeds the reader added.

Every cycle downloads each switched-on feed and stores the entries that are not stored yet.
The first collection of a feed takes only its newest ``config.RSS_BACKFILL_LIMIT`` entries
(or ``ALPHEUS_BACKFILL_LIMIT``),
so a feed with years of entries does not flood the feed. Between cycles the collector
checks every minute for feeds added since and collects them at once.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from datetime import UTC, datetime
from urllib.parse import urljoin

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.collection.ingest import NormalizedItem, store_items
from alpheus.collection.loop_timing import wait_interval
from alpheus.collection.status import recorded_run
from alpheus.db.models import Source
from alpheus.db.types import utc_now
from alpheus.exceptions import AlpheusError
from alpheus.rss.feeds import FeedEntry, download, html_to_text, open_http, parse_feed
from alpheus.settings import Settings
from alpheus.sources.sync import record_source_error
from alpheus.telegram.proxy_port import current_proxy

logger = logging.getLogger(__name__)

# Longest external id stored as is; a longer entry id is stored as its SHA-1.
_MAX_EXTERNAL_ID_LENGTH = 255


class RssCycleError(AlpheusError):
    """No feed could be collected in a cycle; the endless loop logs it and goes on."""


def _external_id(entry: FeedEntry) -> str:
    """Return the id an entry is stored under.

    :param entry: The entry.
    :return: Its feed id, or the SHA-1 of it when it is too long for the column.
    """
    if len(entry.entry_id) <= _MAX_EXTERNAL_ID_LENGTH:
        return entry.entry_id
    return hashlib.sha1(entry.entry_id.encode()).hexdigest()


def _text(entry: FeedEntry) -> str:
    """Build the post text: the title, an empty line and the summary as plain text.

    :param entry: The entry.
    :return: Text of at most ``config.RSS_TEXT_MAX_CHARS`` characters.
    """
    title = html_to_text(entry.title)
    summary = html_to_text(entry.summary)
    text = title if not summary or summary == title else f"{title}\n\n{summary}".strip()
    if len(text) > config.RSS_TEXT_MAX_CHARS:
        text = text[: config.RSS_TEXT_MAX_CHARS - 1].rstrip() + "…"
    return text


def _absolute(base: str, address: str) -> str:
    """Resolve a link of an entry against the feed address.

    :param base: Address of the feed.
    :param address: Link or image address as the feed gives it.
    :return: Absolute address; a malformed one (for example ``http://[broken``) as it is,
        so one bad entry does not stop the whole feed.
    """
    try:
        return urljoin(base, address)
    except ValueError:
        return address


def normalize_entries(
    entries: list[FeedEntry], fallback_url: str, now: datetime, base_url: str | None = None
) -> list[NormalizedItem]:
    """Turn feed entries into items in the common shape.

    :param entries: Entries of one feed.
    :param fallback_url: Link used for an entry without its own link (the site).
    :param now: Date used for an entry without a date.
    :param base_url: Address of the feed; relative links and image addresses are resolved
        against it (``fallback_url`` when it is ``None``). Without this a relative link
        would open on the Alpheus site.
    :return: One item per entry that has an id.
    """
    base = base_url or fallback_url
    items = []
    for entry in entries:
        if not entry.entry_id:
            continue
        link = _absolute(base, entry.link) if entry.link else None
        raw = {"title": entry.title, "link": link}
        if entry.image:
            raw["image"] = _absolute(base, entry.image)
        items.append(
            NormalizedItem(
                external_id=_external_id(entry),
                text=_text(entry),
                url=link or fallback_url,
                published_at=entry.published_at or now,
                raw=raw,
            )
        )
    return items


async def collect_source(
    client: httpx.AsyncClient,
    session_factory: sessionmaker[Session],
    source_id: int,
    backfill_limit: int | None = None,
) -> int:
    """Download one feed and store its new entries.

    :param client: HTTP client from :func:`alpheus.rss.feeds.open_http`.
    :param session_factory: Factory of database sessions.
    :param source_id: Id of the RSS source.
    :param backfill_limit: Entries taken at the first collection;
        ``None`` = ``config.RSS_BACKFILL_LIMIT``.
    :return: Number of items added.
    :raises LookupError: If the source does not exist.
    :raises FeedError: If the site answers with an error or sends no feed.
    :raises httpx.HTTPError: If the site cannot be reached.
    """
    with session_factory() as session:
        source = session.get(Source, source_id)
        if source is None:
            raise LookupError(f"Source {source_id} does not exist")
        feed_url = source.external_id
        site_url = source.url or feed_url
        # Date of the oldest entry taken at the first collection: older entries the first
        # collection left out are not taken later either.
        start = datetime.fromisoformat(source.collect_cursor) if source.collect_cursor else None
        first_time = source.last_collected_at is None

    # Relative links are resolved against the address the feed came from after redirects.
    body, final_url = await download(client, feed_url)
    feed = parse_feed(body)
    now = datetime.now(UTC)
    items = normalize_entries(feed.entries, site_url, now, base_url=final_url)
    if first_time:
        items = sorted(items, key=lambda item: item.published_at, reverse=True)
        items = items[: backfill_limit or config.RSS_BACKFILL_LIMIT]
        if items:
            start = min(item.published_at for item in items)
    elif start is not None:
        items = [item for item in items if item.published_at >= start]

    with session_factory() as session:
        source = session.get(Source, source_id)
        added = store_items(session, source, items)
        if first_time and start is not None:
            source.collect_cursor = start.isoformat()
        source.last_collected_at = utc_now()
        source.last_error = None
        session.commit()
    return added


async def _collect_sources(
    client: httpx.AsyncClient,
    session_factory: sessionmaker[Session],
    source_ids: list[int],
    backfill_limit: int | None = None,
) -> tuple[int, int]:
    """Collect the given feeds one after another; a failure is stored on its source.

    :param client: HTTP client.
    :param session_factory: Factory of database sessions.
    :param source_ids: Ids of RSS sources.
    :param backfill_limit: Entries taken from a never collected feed; ``None`` = the default.
    :return: Number of items added and number of feeds collected without an error.
    """
    added_total = 0
    collected = 0
    for source_id in source_ids:
        try:
            added_total += await collect_source(
                client, session_factory, source_id, backfill_limit
            )
            collected += 1
        except Exception as err:
            # Worker-loop boundary: one broken site must not stop the other feeds.
            # The type is logged too: a timeout has an empty message.
            logger.warning(
                "Collection of RSS source %d failed: %s: %s", source_id, type(err).__name__, err
            )
            record_source_error(session_factory, source_id, err)
        await asyncio.sleep(config.RSS_SOURCE_PAUSE_SECONDS)
    return added_total, collected


def _active_source_ids(session_factory: sessionmaker[Session], *, new_only: bool) -> list[int]:
    """List the switched-on RSS sources.

    :param session_factory: Factory of database sessions.
    :param new_only: Only the never collected ones without a stored error.
    :return: Their ids.
    """
    statement = select(Source.id).where(
        Source.platform == config.PLATFORM_RSS, Source.is_active.is_(True)
    )
    if new_only:
        statement = statement.where(
            Source.last_collected_at.is_(None), Source.last_error.is_(None)
        )
    with session_factory() as session:
        return list(session.scalars(statement.order_by(Source.id)))


async def run_cycle(
    client: httpx.AsyncClient,
    session_factory: sessionmaker[Session],
    backfill_limit: int | None = None,
) -> int:
    """Collect every switched-on feed once.

    :param client: HTTP client.
    :param session_factory: Factory of database sessions.
    :param backfill_limit: Entries taken from a never collected feed; ``None`` = the default.
    :return: Number of items added.
    :raises RssCycleError: If no feed was collected although some are switched on.
    """
    source_ids = _active_source_ids(session_factory, new_only=False)
    added, collected = await _collect_sources(
        client, session_factory, source_ids, backfill_limit
    )
    if source_ids and not collected:
        raise RssCycleError(f"No feed was collected in this cycle ({len(source_ids)} tried)")
    logger.info("RSS cycle finished: %d feeds, %d new items", len(source_ids), added)
    return added


async def collect_new_sources(
    client: httpx.AsyncClient,
    session_factory: sessionmaker[Session],
    backfill_limit: int | None = None,
) -> int:
    """Collect the feeds added since the last cycle.

    :param client: HTTP client.
    :param session_factory: Factory of database sessions.
    :param backfill_limit: Entries taken from each feed; ``None`` = the default.
    :return: Number of items added.
    """
    source_ids = _active_source_ids(session_factory, new_only=True)
    if not source_ids:
        return 0
    added, _ = await _collect_sources(client, session_factory, source_ids, backfill_limit)
    logger.info("Collected %d new feeds: %d items", len(source_ids), added)
    return added


async def run_collector(
    settings: Settings, session_factory: sessionmaker[Session], *, once: bool = False
) -> None:
    """Collect feeds until the process is stopped.

    A failed cycle or check is logged and the next one tries again. A single run
    (``once``) raises every error.

    :param settings: Runtime settings; feeds need no credentials.
    :param session_factory: Factory of database sessions.
    :param once: Run a single full cycle and return.
    """
    interval_seconds = config.RSS_POLL_INTERVAL_SECONDS

    async def cycle() -> None:
        """Run one full cycle through the proxy as it is now.

        :raises ConfigError: If the proxy process is set but does not listen.
        """
        with recorded_run(session_factory, config.PLATFORM_RSS, interval_seconds):
            async with open_http(proxy=_feed_proxy(settings)) as client:
                await run_cycle(client, session_factory, settings.backfill_limit)

    if once:
        await cycle()
        return
    while True:
        try:
            await cycle()
        except Exception:
            # Worker-loop boundary: the next cycle tries again.
            logger.exception("RSS cycle failed; the next one starts in %d s", interval_seconds)
        await wait_interval(
            interval_seconds,
            config.RSS_NEW_SOURCE_CHECK_SECONDS,
            lambda: _check_new_sources(settings, session_factory),
        )


def _feed_proxy(settings: Settings) -> str | None:
    """Return the proxy for site feeds: the Telegram proxy with its current port.

    Some foreign sites need the VPN, so feeds go the same way as Telegram.

    :param settings: Runtime settings.
    :return: Proxy URL, or ``None`` when no proxy is set.
    :raises ConfigError: If the proxy process is set but does not listen.
    """
    return current_proxy(settings.telegram_proxy, settings.telegram_proxy_process)


async def _check_new_sources(
    settings: Settings, session_factory: sessionmaker[Session]
) -> None:
    """Collect feeds added since the last cycle; log a failure and go on.

    The client is opened only when there is a new feed, through the proxy as it is now.

    :param settings: Runtime settings with the proxy.
    :param session_factory: Factory of database sessions.
    """
    try:
        if not _active_source_ids(session_factory, new_only=True):
            return
        async with open_http(proxy=_feed_proxy(settings)) as client:
            await collect_new_sources(client, session_factory, settings.backfill_limit)
    except Exception:
        # Worker-loop boundary: the next check tries again.
        logger.exception("RSS new-source check failed; the collector goes on")
