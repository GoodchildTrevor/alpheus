"""Collection of posts from VK communities.

Communities get into the sources table in two ways. ``vk-add`` adds the communities the
reader names and switches them on; it works with any token. ``sync-sources`` imports the
account's whole list switched off; it needs a user token with the ``groups`` right, so it
is never run by the collection cycle itself.

Every cycle reads the walls of the switched-on communities. Between two cycles the
collector looks, once a minute, for communities that were just switched on, so their posts
appear soon after the pick.

Database calls here are synchronous and run inside the event loop. They take
milliseconds and this process serves one user, so they do not need a thread.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.collection.ingest import NormalizedItem, store_items
from alpheus.collection.loop_timing import wait_interval
from alpheus.collection.status import recorded_run
from alpheus.db.models import Source
from alpheus.db.types import utc_now
from alpheus.exceptions import AlpheusError, VkApiError
from alpheus.settings import Settings
from alpheus.sources.older_posts import finish_request, pending_source_ids, stored_post_ids
from alpheus.sources.sync import (
    AddOutcome,
    RemoteSource,
    add_platform_source,
    record_source_error,
    sync_platform_sources,
)
from alpheus.vk.client import VkClient, open_client
from alpheus.vk.normalize import normalize_posts

logger = logging.getLogger(__name__)


class VkCycleError(AlpheusError):
    """No VK source could be collected in a cycle; the endless loop logs it and goes on."""


class SkipReason(StrEnum):
    """Why ``vk-add`` did not store a community."""

    NOT_FOUND = "not found"
    CLOSED = "closed, cannot be read"
    BLOCKED = "blocked or deleted"


@dataclass(frozen=True)
class AddResult:
    """What ``vk-add`` did with one community the reader named.

    :ivar ref: The community as the reader wrote it.
    :ivar outcome: What was done, or why the community was skipped.
    :ivar title: Name of the community, when VK knows it.
    """

    ref: str
    outcome: AddOutcome | SkipReason
    title: str | None = None


def _to_remote_source(group: dict[str, Any]) -> RemoteSource:
    """Describe a VK community in the platform-independent shape.

    :param group: Community object from ``groups.get``.
    :return: The community as a remote source; its id is stored without the minus sign.
    """
    group_id = group["id"]
    handle = group.get("screen_name") or None
    if handle:
        url = config.VK_COMMUNITY_URL_TEMPLATE.format(handle=handle)
    else:
        url = config.VK_COMMUNITY_ID_URL_TEMPLATE.format(group_id=group_id)
    return RemoteSource(
        external_id=str(group_id),
        title=group.get("name") or url,
        handle=handle,
        url=url,
    )


async def sync_sources(client: VkClient, session_factory: sessionmaker[Session]) -> int:
    """Bring the stored VK sources in line with the account's communities.

    A new community is stored switched off. Deleted and blocked communities are left
    out. See :func:`alpheus.sources.sync.sync_platform_sources` for the other rules.

    :param client: VK API client.
    :param session_factory: Factory of database sessions.
    :return: Number of sources created.
    :raises VkApiError: If VK answers with an error.
    """
    groups = await client.get_groups()
    communities = [_to_remote_source(group) for group in groups if not group.get("deactivated")]

    with session_factory() as session:
        created = sync_platform_sources(
            session, config.PLATFORM_VK, communities, activate_new=False
        )
        session.commit()

    logger.info("Synced VK sources: %d communities, %d new", len(communities), created)
    return created


def normalize_ref(text: str) -> str:
    """Turn a community address, short name or id into what ``groups.getById`` accepts.

    ``https://vk.com/name?x=1`` and ``vk.com/name`` become ``name``; ``-123`` (an owner id
    of a wall) becomes ``123``. ``club123`` and ``public123`` stay as they are, because VK
    resolves them itself.

    :param text: The community as the reader wrote it.
    :return: The short name or id, or an empty string when nothing is left.
    """
    ref = re.sub(config.VK_ADDRESS_PREFIX_PATTERN, "", text.strip(), flags=re.IGNORECASE)
    ref = ref.split("?", 1)[0].split("#", 1)[0].strip("/")
    if ref.startswith("-") and ref[1:].isdigit():
        ref = ref[1:]
    return ref


async def add_sources(
    client: VkClient, session_factory: sessionmaker[Session], refs: Sequence[str]
) -> list[AddResult]:
    """Add the communities the reader named and switch them on.

    Each community is looked up with its own call, because VK silently drops unknown names
    from a batch and follows old short names, so a batch answer cannot be matched back to
    what was asked. A closed community is skipped: a service key cannot read its wall.

    :param client: VK API client.
    :param session_factory: Factory of database sessions.
    :param refs: Ids, short names or addresses of communities.
    :return: One result per name, in the given order.
    :raises VkApiError: If VK answers with an error other than "not found".
    """
    results = []
    for text in refs:
        ref = normalize_ref(text)
        group = await client.get_group(ref) if ref else None
        if group is None:
            results.append(AddResult(text, SkipReason.NOT_FOUND))
            continue
        title = group.get("name")
        if group.get("deactivated"):
            results.append(AddResult(text, SkipReason.BLOCKED, title))
            continue
        if group.get("is_closed"):
            results.append(AddResult(text, SkipReason.CLOSED, title))
            continue
        with session_factory() as session:
            outcome = add_platform_source(session, config.PLATFORM_VK, _to_remote_source(group))
            session.commit()
        results.append(AddResult(text, outcome, title))

    logger.info(
        "vk-add: %d named, %d stored",
        len(results),
        sum(isinstance(result.outcome, AddOutcome) for result in results),
    )
    return results


async def collect_source(
    client: VkClient,
    session_factory: sessionmaker[Session],
    source_id: int,
    backfill_limit: int | None = None,
) -> int:
    """Load the new posts of one community and store them.

    The first run takes one page of the newest posts, ``backfill_limit`` posts long
    (``config.VK_WALL_PAGE_SIZE`` when it is ``None``). Later runs read pages, newest
    first, until they reach a post that is not newer than the stored position, at most
    ``config.VK_WALL_MAX_PAGES`` pages.

    :param client: VK API client.
    :param session_factory: Factory of database sessions.
    :param source_id: Id of the VK source.
    :param backfill_limit: Posts taken at the first run; ``None`` = the default.
    :return: Number of feed items added.
    :raises LookupError: If the source does not exist.
    :raises VkApiError: If VK answers with an error.
    """
    with session_factory() as session:
        source = session.get(Source, source_id)
        if source is None:
            raise LookupError(f"Source {source_id} does not exist")
        owner_id = -int(source.external_id)
        title = source.title
        last_seen_id = int(source.collect_cursor) if source.collect_cursor else None

    page_size = config.VK_WALL_PAGE_SIZE
    if last_seen_id is None and backfill_limit:
        page_size = min(backfill_limit, config.VK_WALL_PAGE_SIZE)
    posts: list[dict[str, Any]] = []
    for page_number in range(1 if last_seen_id is None else config.VK_WALL_MAX_PAGES):
        page = await client.get_wall(owner_id, count=page_size, offset=page_number * page_size)
        posts.extend(page)
        # A pinned post comes first and can be old, so it does not prove that the
        # stored position is reached.
        reached_known = last_seen_id is not None and any(
            post["id"] <= last_seen_id for post in page if not post.get("is_pinned")
        )
        if len(page) < page_size or reached_known:
            break
    else:
        if last_seen_id is not None:
            logger.warning(
                "VK source %d (%s): more than %d new posts since the last run; "
                "the older ones are skipped",
                source_id,
                title,
                config.VK_WALL_MAX_PAGES * page_size,
            )

    new_posts = [post for post in posts if last_seen_id is None or post["id"] > last_seen_id]
    items = normalize_posts(new_posts, community_title=title)
    # Skipped posts (advertising, empty ones) also move the position forward.
    newest_id = max((post["id"] for post in posts), default=None)

    with session_factory() as session:
        source = session.get(Source, source_id)
        added = store_items(session, source, items)
        if newest_id is not None:
            source.collect_cursor = str(max(newest_id, last_seen_id or 0))
        source.last_collected_at = utc_now()
        source.last_error = None
        session.commit()
    return added


async def collect_older(
    client: VkClient, session_factory: sessionmaker[Session], source_id: int
) -> tuple[int, bool]:
    """Load the posts of a community below its collected block and store them.

    wall.get has no "older than this id" filter, so the wall is read from about the end of
    the block the regular collection stored: its size minus ``config.VK_OLDER_OFFSET_MARGIN``,
    at most ``config.VK_WALL_MAX_PAGES`` pages. Saved and hand-filed posts do not count for
    that position, because they can be far older than the block (kept by the cleanup or
    imported). Every post that is not stored yet and that the feed keeps (not an ad, not
    empty) is taken, so a gap inside the read pages is closed too. When the first page lies
    wholly below the block (more posts than the margin were deleted from the wall), reading
    starts one page higher. Pages overlap by ``config.VK_OLDER_PAGE_OVERLAP`` posts, so a
    post deleted above between two calls does not push a post past a page border unseen.
    Only posts older than the newest stored one are taken, saved posts included: if the
    reader saved the recent posts, the block alone could leave only an old pinned post as
    the upper bound. The position of the regular collection does not change.

    :param client: VK API client.
    :param session_factory: Factory of database sessions.
    :param source_id: Id of a VK source with stored posts.
    :return: Number of posts added, and whether the wall has no older posts left.
    :raises LookupError: If the source does not exist or has no stored posts.
    :raises VkApiError: If VK answers with an error.
    """
    with session_factory() as session:
        source = session.get(Source, source_id)
        if source is None:
            raise LookupError(f"Source {source_id} does not exist")
        stored = stored_post_ids(session, source_id, collected_only=False)
        if not stored:
            raise LookupError(f"Source {source_id} has no stored posts")
        block = stored_post_ids(session, source_id, collected_only=True) or stored
        owner_id = -int(source.external_id)
        title = source.title

    page_size = config.VK_WALL_PAGE_SIZE
    offset = max(0, len(block) - config.VK_OLDER_OFFSET_MARGIN)
    block_start, newest_stored = min(block), max(stored)
    older: dict[int, NormalizedItem] = {}
    wall_ended = False
    for page_number in range(config.VK_WALL_MAX_PAGES):
        page = await client.get_wall(owner_id, count=page_size, offset=offset)
        # A pinned post can be old, but it is shown at the top, not in the history.
        history = [post for post in page if not post.get("is_pinned")]
        if (
            page_number == 0
            and offset > 0
            and history
            and max(post["id"] for post in history) < block_start
        ):
            # Below the block already: the posts between it and this page would be skipped.
            offset = max(0, offset - page_size)
            continue
        # Posts newer than the stored ones belong to the regular collection. Posts the feed
        # skips (ads, empty posts) are never stored, so they must not take places in the batch.
        candidates = [
            post for post in history if post["id"] not in stored and post["id"] < newest_stored
        ]
        older.update(
            (int(item.external_id), item)
            for item in normalize_posts(candidates, community_title=title)
        )
        if len(page) < page_size:
            wall_ended = True
            break
        if len(older) >= config.OLDER_POSTS_LIMIT:
            break
        offset += page_size - config.VK_OLDER_PAGE_OVERLAP

    # Newest first: a gap right below the block is closed before deeper posts are taken.
    taken = sorted(older.values(), key=lambda item: int(item.external_id), reverse=True)
    taken = taken[: config.OLDER_POSTS_LIMIT]
    # Stored from the oldest to the newest, as ``normalize_posts`` orders them.
    taken.reverse()
    with session_factory() as session:
        added = store_items(session, session.get(Source, source_id), taken)
        session.commit()
    return added, wall_ended and len(taken) == len(older)


async def collect_older_requests(client: VkClient, session_factory: sessionmaker[Session]) -> int:
    """Handle the reader's requests for older posts of VK communities.

    :param client: VK API client.
    :param session_factory: Factory of database sessions.
    :return: Number of posts added.
    :raises VkApiError: If VK rejects the token.
    """
    source_ids = pending_source_ids(session_factory, config.PLATFORM_VK)
    added_total = 0
    for source_id in source_ids:
        try:
            added, exhausted = await collect_older(client, session_factory, source_id)
        except VkApiError as err:
            finish_request(session_factory, source_id, error=err)
            # A rejected token stops the collector, as in the regular cycle.
            if err.code == config.VK_ERROR_AUTH_FAILED:
                raise
        except Exception as err:
            # Worker-loop boundary: one broken community must not stop the other
            # requests; the reader sees the failure and can ask again.
            logger.exception("Older posts of source %d failed", source_id)
            finish_request(session_factory, source_id, error=err)
        else:
            finish_request(session_factory, source_id, added=added, exhausted=exhausted)
            added_total += added
    if source_ids:
        logger.info("Older posts of %d VK communities: %d items", len(source_ids), added_total)
    return added_total


async def _minute_check(
    client: VkClient, session_factory: sessionmaker[Session], backfill_limit: int | None
) -> int:
    """Collect new communities, then older posts the reader asked for.

    :param client: VK API client.
    :param session_factory: Factory of database sessions.
    :param backfill_limit: Posts taken from a new community; ``None`` = the default.
    :return: Number of posts added.
    :raises VkApiError: If VK rejects the token.
    """
    added = await collect_new_sources(client, session_factory, backfill_limit)
    return added + await collect_older_requests(client, session_factory)


async def _collect_sources(
    client: VkClient,
    session_factory: sessionmaker[Session],
    source_ids: list[int],
    backfill_limit: int | None = None,
) -> tuple[int, int]:
    """Collect several sources one after another.

    An error of one community is stored and the others go on. Two errors end the batch:
    a used-up daily limit (the rest waits for the next cycle) and a rejected token (the
    error is raised, because no further call can work).

    :param client: VK API client.
    :param session_factory: Factory of database sessions.
    :param source_ids: Ids of the VK sources to collect.
    :param backfill_limit: Posts taken from a never collected community; ``None`` = the
        default.
    :return: Number of feed items added and number of sources collected without an error.
    :raises VkApiError: If VK rejects the token.
    """
    added_total = 0
    collected = 0
    for source_id in source_ids:
        try:
            added_total += await collect_source(
                client, session_factory, source_id, backfill_limit
            )
            collected += 1
        except VkApiError as err:
            record_source_error(session_factory, source_id, err)
            if err.code == config.VK_ERROR_AUTH_FAILED:
                raise
            if err.code == config.VK_ERROR_RATE_LIMIT_REACHED:
                logger.warning("VK daily request limit is used up; the rest waits for later")
                break
            logger.warning("Collection of VK source %d failed: %s", source_id, err)
        except Exception as err:
            # Worker-loop boundary: one broken community (network error, unexpected
            # answer) must not stop the collection of the others.
            logger.exception("Collection of VK source %d failed", source_id)
            record_source_error(session_factory, source_id, err)
    return added_total, collected


def _warn_if_over_budget(active_sources: int, interval_seconds: int) -> None:
    """Warn when the planned number of wall.get calls per day looks too high.

    :param active_sources: Number of switched-on VK sources.
    :param interval_seconds: Pause between two full cycles.
    """
    calls_per_day = active_sources * (24 * 60 * 60 // interval_seconds)
    if calls_per_day > config.VK_WALL_DAILY_BUDGET:
        logger.warning(
            "About %d wall.get calls per day are planned (%d sources every %d s), more than "
            "the budget of %d. Raise %s or switch off some sources.",
            calls_per_day,
            active_sources,
            interval_seconds,
            config.VK_WALL_DAILY_BUDGET,
            config.ENV_VK_POLL_INTERVAL_SECONDS,
        )


async def run_cycle(
    client: VkClient,
    session_factory: sessionmaker[Session],
    interval_seconds: int,
    backfill_limit: int | None = None,
) -> int:
    """Run one full cycle: collect every switched-on community.

    The list of communities is not imported here: ``groups.get`` needs a user token, and
    with any other token it would fail every cycle.

    :param client: VK API client.
    :param session_factory: Factory of database sessions.
    :param interval_seconds: Pause between two full cycles; used for the budget warning.
    :param backfill_limit: Posts taken from a never collected community; ``None`` = the
        default.
    :return: Number of feed items added.
    :raises VkApiError: If VK rejects the token.
    :raises VkCycleError: If no source was collected although some are switched on.
    """
    with session_factory() as session:
        source_ids = list(
            session.scalars(
                select(Source.id)
                .where(Source.platform == config.PLATFORM_VK, Source.is_active.is_(True))
                .order_by(Source.id)
            )
        )
    _warn_if_over_budget(len(source_ids), interval_seconds)

    added_total, collected = await _collect_sources(
        client, session_factory, source_ids, backfill_limit
    )
    if source_ids and not collected:
        # Every community failed (VK unreachable, daily limit at the first call): the
        # cycle is a failure, so the sidebar does not show VK as healthy.
        raise VkCycleError(f"No VK source was collected in this cycle ({len(source_ids)} tried)")
    logger.info("VK cycle finished: %d sources, %d new items", len(source_ids), added_total)
    return added_total


async def collect_new_sources(
    client: VkClient,
    session_factory: sessionmaker[Session],
    backfill_limit: int | None = None,
) -> int:
    """Collect the sources that are switched on but were never collected.

    A source whose first collection failed is left to the full cycles, so a broken
    community is not asked again every minute.

    :param client: VK API client.
    :param session_factory: Factory of database sessions.
    :param backfill_limit: Posts taken from each community; ``None`` = the default.
    :return: Number of feed items added.
    :raises VkApiError: If VK rejects the token.
    """
    with session_factory() as session:
        source_ids = list(
            session.scalars(
                select(Source.id)
                .where(
                    Source.platform == config.PLATFORM_VK,
                    Source.is_active.is_(True),
                    Source.last_collected_at.is_(None),
                    Source.last_error.is_(None),
                )
                .order_by(Source.id)
            )
        )
    if not source_ids:
        return 0
    added, _ = await _collect_sources(client, session_factory, source_ids, backfill_limit)
    logger.info("Collected %d newly switched-on VK sources: %d items", len(source_ids), added)
    return added


async def run_collector(
    settings: Settings, session_factory: sessionmaker[Session], *, once: bool = False
) -> None:
    """Collect VK posts until the process is stopped.

    In the endless mode a failed cycle is logged and the next one tries again; a rejected
    token still stops the collector. A single run (``once``) raises every error.

    :param settings: Runtime settings with the VK token.
    :param session_factory: Factory of database sessions.
    :param once: Run a single full cycle and return.
    :raises ConfigError: If the token is missing.
    :raises VkApiError: If VK rejects the token.
    """
    interval_seconds = settings.vk_poll_interval_seconds

    async def recorded_cycle(client: VkClient) -> int:
        """Run one cycle and store its result for the sidebar.

        :param client: Open VK client.
        :return: Number of new posts.
        """
        with recorded_run(session_factory, config.PLATFORM_VK, interval_seconds):
            return await run_cycle(
                client, session_factory, interval_seconds, settings.backfill_limit
            )

    async with open_client(settings) as client:
        if once:
            await recorded_cycle(client)
            return
        while True:
            await _run_loop_step(recorded_cycle(client), "VK cycle")
            await wait_interval(
                interval_seconds,
                config.VK_NEW_SOURCE_CHECK_SECONDS,
                lambda: _run_loop_step(
                    _minute_check(client, session_factory, settings.backfill_limit),
                    "VK new-source check",
                ),
            )


async def _run_loop_step(step: Awaitable[int], name: str) -> None:
    """Await one step of the endless VK loop; log its failure instead of stopping.

    :param step: The step to await.
    :param name: Name of the step for the log.
    :raises VkApiError: If VK rejects the token; no later call can work then.
    """
    try:
        await step
    except VkApiError:
        raise
    except Exception:
        # Worker-loop boundary: an unexpected error (database, network) must not end the
        # collector; the next step tries again.
        logger.exception("%s failed; the collector goes on", name)


async def run_sync(settings: Settings, session_factory: sessionmaker[Session]) -> int:
    """Import the list of VK communities once, without collecting posts.

    :param settings: Runtime settings with the VK token.
    :param session_factory: Factory of database sessions.
    :return: Number of sources created.
    :raises ConfigError: If the token is missing.
    :raises VkApiError: If VK answers with an error.
    """
    async with open_client(settings) as client:
        return await sync_sources(client, session_factory)


async def run_add(
    settings: Settings, session_factory: sessionmaker[Session], refs: Sequence[str]
) -> list[AddResult]:
    """Add communities by id, short name or address, and switch them on.

    :param settings: Runtime settings with the VK token.
    :param session_factory: Factory of database sessions.
    :param refs: The communities as the reader wrote them.
    :return: One result per community.
    :raises ConfigError: If the token is missing.
    :raises VkApiError: If VK rejects the token.
    """
    async with open_client(settings) as client:
        return await add_sources(client, session_factory, refs)
