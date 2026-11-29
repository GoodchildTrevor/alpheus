"""Adding sources by link: the reader pastes Telegram, VK or site links in the sidebar.

A site link gives an RSS or Atom feed: the link itself, or the feed the page declares. A VK
community is looked up at once with the VK API. A Telegram channel is stored with its
username only: the API process does not open the Telegram session (the collector holds it),
so the collector learns the channel's id and title within a minute
(see :mod:`alpheus.telegram.collector`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.db.models import Source
from alpheus.exceptions import AlpheusError
from alpheus.rss.feeds import FeedError, find_feed, open_http
from alpheus.sources.sync import AddOutcome, RemoteSource, add_platform_source
from alpheus.vk import collector as vk_collector
from alpheus.vk.client import VkClient

logger = logging.getLogger(__name__)

# Opens a VK client for the duration of an ``async with`` block.
VkOpener = Callable[[], AbstractAsyncContextManager[VkClient]]


class SourceLinkError(AlpheusError):
    """A pasted line is not a link Alpheus can follow; the message is shown to the reader."""


@dataclass(frozen=True)
class LinkResult:
    """What was done with one pasted link.

    :ivar link: The link as the reader pasted it.
    :ivar ok: ``True`` if the source is stored and switched on.
    :ivar message: Outcome ("added", "switched on", "already on") or the reason of a failure.
    :ivar platform: Platform of the link, when it was recognized.
    :ivar title: Name of the source, when known.
    """

    link: str
    ok: bool
    message: str
    platform: str | None = None
    title: str | None = None


def parse_link(link: str) -> tuple[str, str]:
    """Find the platform and the source name in a pasted link.

    :param link: Link as the reader pasted it.
    :return: Platform and the Telegram username or the VK community reference.
    :raises SourceLinkError: If the link is a private invite or not a Telegram or VK link.
    """
    text = link.strip()
    if re.match(config.TELEGRAM_INVITE_LINK_PATTERN, text, flags=re.IGNORECASE):
        raise SourceLinkError("Private channel: Alpheus reads only public channels")
    match = re.match(config.TELEGRAM_LINK_PATTERN, text, flags=re.IGNORECASE)
    if match:
        return config.PLATFORM_TELEGRAM, match["name"]
    if re.match(config.VK_ADDRESS_PREFIX_PATTERN, text, flags=re.IGNORECASE):
        ref = vk_collector.normalize_ref(text)
        if ref:
            return config.PLATFORM_VK, ref
        raise SourceLinkError("Not a link to a VK community")
    # Any other web address: a feed, or a page of a site that declares its feed.
    if re.match(r"^https?://[^\s/]+\.[^\s/]+", text, flags=re.IGNORECASE):
        return config.PLATFORM_RSS, text
    raise SourceLinkError("Not a link: paste an address that starts with https://")


def add_telegram_channel(session: Session, username: str) -> tuple[AddOutcome, str]:
    """Store a Telegram channel by username and switch it on. The caller commits.

    A channel known under this username is switched on. A new one is stored with
    ``config.TELEGRAM_PENDING_ID_PREFIX`` and the username as its id, until the collector
    looks it up.

    :param session: Open database session.
    :param username: Username of the channel, without "@".
    :return: What was done, and the title to show.
    """
    known = session.scalars(
        select(Source).where(
            Source.platform == config.PLATFORM_TELEGRAM,
            func.lower(Source.handle) == username.lower(),
        )
    ).first()
    if known is not None:
        outcome = AddOutcome.ALREADY_ON if known.is_active else AddOutcome.SWITCHED_ON
        known.is_active = True
        return outcome, known.title
    remote = RemoteSource(
        external_id=f"{config.TELEGRAM_PENDING_ID_PREFIX}{username.lower()}",
        title=f"@{username}",
        handle=username,
        url=config.TELEGRAM_CHANNEL_URL_TEMPLATE.format(handle=username),
    )
    return add_platform_source(session, config.PLATFORM_TELEGRAM, remote), remote.title


async def add_links(
    session_factory: sessionmaker[Session],
    links: Sequence[str],
    open_vk: VkOpener,
    rss_transport: httpx.AsyncBaseTransport | None = None,
    feed_proxy: Callable[[], str | None] | None = None,
) -> list[LinkResult]:
    """Add the sources behind the pasted links and switch them on.

    :param session_factory: Factory of database sessions.
    :param links: Links as the reader pasted them; empty lines are skipped.
    :param open_vk: Opens a VK client; called only when a VK link is among the links.
    :param rss_transport: Replacement HTTP transport for sites; tests pass a mock.
    :param feed_proxy: Returns the proxy for sites as it is now; ``None`` connects directly.
    :return: One result per non-empty link, in the given order.
    """
    results: dict[int, LinkResult] = {}
    vk_refs: dict[int, str] = {}
    cleaned = [link.strip() for link in links if link.strip()]
    for index, link in enumerate(cleaned):
        try:
            platform, name = parse_link(link)
        except SourceLinkError as err:
            results[index] = LinkResult(link, ok=False, message=str(err))
            continue
        if platform == config.PLATFORM_VK:
            vk_refs[index] = name
            continue
        if platform == config.PLATFORM_RSS:
            results[index] = await add_feed(session_factory, link, rss_transport, feed_proxy)
            continue
        with session_factory() as session:
            outcome, title = add_telegram_channel(session, name)
            session.commit()
        results[index] = LinkResult(link, True, outcome.value, platform, title)

    if vk_refs:
        results.update(await _add_vk(session_factory, cleaned, vk_refs, open_vk))
    logger.info(
        "Added by link: %d of %d", sum(result.ok for result in results.values()), len(cleaned)
    )
    return [results[index] for index in range(len(cleaned))]


async def add_feed(
    session_factory: sessionmaker[Session],
    link: str,
    transport: httpx.AsyncBaseTransport | None = None,
    feed_proxy: Callable[[], str | None] | None = None,
) -> LinkResult:
    """Find the feed behind a site link, store it and switch it on.

    The feed's address is the source's id, so the same feed pasted again is found.

    :param session_factory: Factory of database sessions.
    :param link: Feed address or address of a page of the site.
    :param transport: Replacement HTTP transport; tests pass a mock.
    :param feed_proxy: Returns the proxy for sites as it is now; ``None`` connects directly.
    :return: What was done, or why not.
    """
    try:
        proxy = feed_proxy() if feed_proxy else None
    except AlpheusError as err:
        return LinkResult(link, False, f"The proxy is not available: {err}", config.PLATFORM_RSS)
    try:
        async with open_http(transport, proxy) as client:
            feed_url, feed = await find_feed(client, link)
    except FeedError as err:
        return LinkResult(link, False, str(err), config.PLATFORM_RSS)
    except httpx.InvalidURL as err:
        # Not an httpx.HTTPError: a link such as https://example.com:abc/feed.
        return LinkResult(link, False, f"The link is not valid: {err}", config.PLATFORM_RSS)
    except httpx.HTTPError as err:
        return LinkResult(link, False, f"The site did not answer: {err}", config.PLATFORM_RSS)
    title = feed.title or urlsplit(feed_url).netloc
    remote = RemoteSource(external_id=feed_url, title=title, url=feed.link or link)
    with session_factory() as session:
        outcome = add_platform_source(session, config.PLATFORM_RSS, remote)
        session.commit()
    return LinkResult(link, True, outcome.value, config.PLATFORM_RSS, title)


async def _add_vk(
    session_factory: sessionmaker[Session],
    links: list[str],
    refs: dict[int, str],
    open_vk: VkOpener,
) -> dict[int, LinkResult]:
    """Add the VK communities of the given links.

    :param session_factory: Factory of database sessions.
    :param links: All pasted links.
    :param refs: Community reference by position of its link.
    :param open_vk: Opens a VK client.
    :return: Result by position of the link.
    """
    try:
        async with open_vk() as client:
            added = await vk_collector.add_sources(client, session_factory, list(refs.values()))
    except (AlpheusError, httpx.HTTPError) as err:
        # A missing or rejected token, or VK unreachable: every VK link gets the reason.
        logger.warning("Adding VK communities failed: %s", err)
        return {
            index: LinkResult(links[index], False, f"VK failed: {err}", config.PLATFORM_VK)
            for index in refs
        }
    return {
        index: LinkResult(
            links[index],
            isinstance(result.outcome, AddOutcome),
            result.outcome.value,
            config.PLATFORM_VK,
            result.title,
        )
        for index, result in zip(refs, added, strict=True)
    }
