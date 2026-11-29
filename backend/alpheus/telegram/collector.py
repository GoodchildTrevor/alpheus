"""Collection of posts from public Telegram channels the reader added by link.

The account does not have to follow the channels: the reader adds them in the sidebar, and
Alpheus does not look at the account's subscriptions at all. The collector polls. Every
cycle it first learns the numeric id of channels added since the last cycle, then loads the
messages that are newer than the stored position of each active channel. Between cycles it
checks every minute for new channels and collects them at once.

Database calls here are synchronous and run inside the event loop. They take
milliseconds and this process serves one user, so they do not need a thread.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import ColumnElement, select
from sqlalchemy.orm import Session, sessionmaker
from telethon import TelegramClient
from telethon.errors import FloodWaitError, UnauthorizedError
from telethon.tl.types import PeerChannel

from alpheus import config
from alpheus.collection.ingest import store_items
from alpheus.collection.loop_timing import wait_interval
from alpheus.collection.status import recorded_run
from alpheus.db.models import Source
from alpheus.db.types import utc_now
from alpheus.exceptions import AlpheusError, TelegramNotAuthorizedError
from alpheus.settings import Settings
from alpheus.sources.older_posts import finish_request, oldest_stored_id, pending_source_ids
from alpheus.sources.sync import RemoteSource, record_source_error
from alpheus.telegram.client import authorized_client
from alpheus.telegram.media import download_previews
from alpheus.telegram.normalize import normalize_messages

logger = logging.getLogger(__name__)


class ChannelLinkError(AlpheusError):
    """A link added by the reader does not lead to a public broadcast channel."""


class TelegramCycleError(AlpheusError):
    """No channel was collected in a cycle although some are switched on."""


def _channel_handle(entity: Any) -> str | None:
    """Return the public username of a channel.

    A channel with several usernames keeps them in ``usernames`` and leaves ``username``
    empty, so both places are checked.

    :param entity: Telethon channel entity.
    :return: The username, or ``None`` for a channel without one.
    """
    username = getattr(entity, "username", None)
    if username:
        return username
    for candidate in getattr(entity, "usernames", None) or []:
        if getattr(candidate, "active", False):
            return candidate.username
    return None


def _to_remote_source(entity: Any) -> RemoteSource:
    """Describe a channel in the platform-independent shape.

    :param entity: Telethon channel entity.
    :return: The channel as a remote source.
    """
    handle = _channel_handle(entity)
    return RemoteSource(
        external_id=str(entity.id),
        title=entity.title,
        handle=handle,
        url=config.TELEGRAM_CHANNEL_URL_TEMPLATE.format(handle=handle) if handle else None,
    )


def pending_condition() -> ColumnElement[bool]:
    """Build the SQL condition "this Telegram channel was added by link and not looked up".

    :return: Condition for a ``WHERE`` clause.
    """
    return Source.external_id.startswith(config.TELEGRAM_PENDING_ID_PREFIX)


async def resolve_source(
    client: TelegramClient, session_factory: sessionmaker[Session], source_id: int
) -> None:
    """Look up a channel added by link and store its numeric id, title and username.

    If the channel is stored already under its id (for example, switched off long ago),
    that source is switched on and the entry made from the link is deleted.

    :param client: Connected, signed-in Telethon client.
    :param session_factory: Factory of database sessions.
    :param source_id: Id of the source made from the link.
    :raises ChannelLinkError: If the username belongs to a group or a person.
    :raises ValueError: If Telegram knows no such username.
    """
    with session_factory() as session:
        handle = session.get(Source, source_id).handle

    entity = await client.get_entity(handle)
    if not getattr(entity, "broadcast", False):
        raise ChannelLinkError(f"@{handle} is not a channel; groups and people are not collected")
    remote = _to_remote_source(entity)

    with session_factory() as session:
        source = session.get(Source, source_id)
        known = session.scalars(
            select(Source).where(
                Source.platform == config.PLATFORM_TELEGRAM,
                Source.external_id == remote.external_id,
            )
        ).one_or_none()
        target = source
        if known is not None:
            session.delete(source)
            session.flush()
            target = known
        target.external_id = remote.external_id
        target.title = remote.title
        target.handle = remote.handle or handle
        target.url = remote.url
        target.is_active = True
        target.last_error = None
        session.commit()
    logger.info("Telegram channel @%s found: %s", handle, remote.title)


async def resolve_pending(
    client: TelegramClient,
    session_factory: sessionmaker[Session],
    *,
    retry_failed: bool = True,
) -> None:
    """Look up every active channel added by link; a failed lookup is stored on the source.

    :param client: Connected, signed-in Telethon client.
    :param session_factory: Factory of database sessions.
    :param retry_failed: Also try the channels whose earlier lookup failed.
    """
    condition = [
        Source.platform == config.PLATFORM_TELEGRAM,
        Source.is_active.is_(True),
        pending_condition(),
    ]
    if not retry_failed:
        condition.append(Source.last_error.is_(None))
    with session_factory() as session:
        source_ids = list(session.scalars(select(Source.id).where(*condition).order_by(Source.id)))
    for source_id in source_ids:
        try:
            await resolve_source(client, session_factory, source_id)
        except Exception as err:
            # Worker-loop boundary: one wrong link must not stop the others; the reader
            # sees the reason on the source.
            logger.warning("Lookup of Telegram source %d failed: %s", source_id, err)
            record_source_error(session_factory, source_id, err)


async def collect_source(
    client: TelegramClient,
    session_factory: sessionmaker[Session],
    source_id: int,
    media_dir: Path | None = None,
    backfill_limit: int | None = None,
) -> int:
    """Load the new messages of one channel and store them.

    The first run takes the latest ``backfill_limit`` messages
    (``config.TELEGRAM_BACKFILL_LIMIT`` when it is ``None``). Later runs
    take the messages after the stored position, oldest first and at most
    ``config.TELEGRAM_BATCH_LIMIT`` of them, so a long gap is closed over several cycles
    without skipping anything.

    :param client: Connected, signed-in Telethon client.
    :param session_factory: Factory of database sessions.
    :param source_id: Id of the Telegram source.
    :param media_dir: Folder for image previews; ``None`` stores the posts without them.
    :param backfill_limit: Messages taken at the first run; ``None`` = the default.
    :return: Number of feed items added.
    :raises LookupError: If the source does not exist.
    """
    with session_factory() as session:
        source = session.get(Source, source_id)
        if source is None:
            raise LookupError(f"Source {source_id} does not exist")
        channel_id = source.external_id
        handle = source.handle
        title = source.title
        position = source.collect_cursor

    peer = await _input_peer(client, channel_id, handle)
    if position is None:
        messages = await client.get_messages(
            peer, limit=backfill_limit or config.TELEGRAM_BACKFILL_LIMIT
        )
    else:
        messages = await client.get_messages(
            peer, limit=config.TELEGRAM_BATCH_LIMIT, min_id=int(position), reverse=True
        )

    previews = (
        await download_previews(client, messages, channel_id, media_dir)
        if media_dir is not None
        else {}
    )
    items = normalize_messages(
        messages, channel_id=channel_id, handle=handle, channel_title=title, previews=previews
    )
    # Skipped messages (service ones, empty ones) also move the position forward.
    newest_id = max((message.id for message in messages), default=None)

    with session_factory() as session:
        source = session.get(Source, source_id)
        added = store_items(session, source, items)
        if newest_id is not None:
            source.collect_cursor = str(max(newest_id, int(source.collect_cursor or 0)))
        source.last_collected_at = utc_now()
        source.last_error = None
        session.commit()
    return added


async def collect_older(
    client: TelegramClient,
    session_factory: sessionmaker[Session],
    source_id: int,
    media_dir: Path | None = None,
) -> tuple[int, bool]:
    """Load posts older than the oldest stored one of a channel and store them.

    The position of the regular collection (the newest seen message) does not change.

    :param client: Connected, signed-in Telethon client.
    :param session_factory: Factory of database sessions.
    :param source_id: Id of a looked-up Telegram source with stored posts.
    :param media_dir: Folder for image previews; ``None`` stores the posts without them.
    :return: Number of posts added, and whether the channel has no older posts left.
    :raises LookupError: If the source does not exist or has no stored posts.
    """
    with session_factory() as session:
        source = session.get(Source, source_id)
        if source is None:
            raise LookupError(f"Source {source_id} does not exist")
        oldest_id = oldest_stored_id(session, source_id)
        if oldest_id is None:
            raise LookupError(f"Source {source_id} has no stored posts")
        channel_id = source.external_id
        handle = source.handle
        title = source.title

    peer = await _input_peer(client, channel_id, handle)
    # ``offset_id`` returns the messages before that id, newest first.
    messages = await client.get_messages(
        peer, limit=config.OLDER_POSTS_LIMIT, offset_id=oldest_id
    )
    previews = (
        await download_previews(client, messages, channel_id, media_dir)
        if media_dir is not None
        else {}
    )
    items = normalize_messages(
        messages, channel_id=channel_id, handle=handle, channel_title=title, previews=previews
    )
    with session_factory() as session:
        added = store_items(session, session.get(Source, source_id), items)
        session.commit()
    return added, len(messages) < config.OLDER_POSTS_LIMIT


async def _collect_older_sources(
    client: TelegramClient,
    session_factory: sessionmaker[Session],
    source_ids: list[int],
    media_dir: Path | None,
) -> int:
    """Handle the given older-post requests; a failure is stored on its request.

    :param client: Connected, signed-in Telethon client.
    :param session_factory: Factory of database sessions.
    :param source_ids: Ids of the sources that wait for older posts.
    :param media_dir: Folder for image previews; ``None`` stores the posts without them.
    :return: Number of posts added.
    :raises UnauthorizedError: If Telegram signed the session out.
    """
    added_total = 0
    for source_id in source_ids:
        try:
            added, exhausted = await collect_older(client, session_factory, source_id, media_dir)
        except UnauthorizedError:
            raise
        except Exception as err:
            # Worker-loop boundary: one broken channel must not stop the other requests;
            # the reader sees the failure and can ask again.
            logger.exception("Older posts of source %d failed", source_id)
            finish_request(session_factory, source_id, error=err)
        else:
            finish_request(session_factory, source_id, added=added, exhausted=exhausted)
            added_total += added
        await asyncio.sleep(config.TELEGRAM_CHANNEL_PAUSE_SECONDS)
    return added_total


async def collect_older_requests(
    settings: Settings, session_factory: sessionmaker[Session]
) -> int:
    """Handle the reader's requests for older posts of Telegram channels.

    Telegram is connected only when there is such a request.

    :param settings: Runtime settings with the Telegram credentials.
    :param session_factory: Factory of database sessions.
    :return: Number of posts added.
    :raises TelegramNotAuthorizedError: If the session is missing or signed out.
    """
    source_ids = pending_source_ids(session_factory, config.PLATFORM_TELEGRAM)
    if not source_ids:
        return 0
    async with authorized_client(settings) as client:
        added = await _collect_older_sources(
            client, session_factory, source_ids, settings.media_dir
        )
    logger.info("Older posts of %d Telegram channels: %d items", len(source_ids), added)
    return added


async def _input_peer(client: TelegramClient, channel_id: str, handle: str | None) -> Any:
    """Return the peer to read a channel with.

    Telethon reads a channel by id only when its session remembers the channel's access
    key. It learns the key when the account follows the channel or looks it up; after the
    reader unfollows a channel, a new session file would not know it, so the username is
    looked up instead.

    :param client: Connected, signed-in Telethon client.
    :param channel_id: Numeric id of the channel.
    :param handle: Username of the channel, if it has one.
    :return: Input peer for ``get_messages``.
    :raises ValueError: If the session does not know the channel and it has no username.
    """
    try:
        return await client.get_input_entity(PeerChannel(int(channel_id)))
    except ValueError:
        if not handle:
            raise
        return await client.get_input_entity(handle)


async def run_cycle(
    client: TelegramClient,
    session_factory: sessionmaker[Session],
    media_dir: Path | None = None,
    backfill_limit: int | None = None,
) -> int:
    """Run one collection cycle over all active Telegram sources.

    Channels added by link are looked up first, also those whose lookup failed before.

    :param client: Connected, signed-in Telethon client.
    :param session_factory: Factory of database sessions.
    :param media_dir: Folder for image previews; ``None`` stores the posts without them.
    :param backfill_limit: Messages taken from a never collected channel; ``None`` = the
        default.
    :return: Number of feed items added in the cycle.
    :raises TelegramCycleError: If no channel was collected although some are switched on
        (for example, every request failed after the proxy stopped), so the sidebar does
        not show Telegram as healthy.
    """
    await resolve_pending(client, session_factory)

    with session_factory() as session:
        source_ids = list(
            session.scalars(
                select(Source.id)
                .where(
                    Source.platform == config.PLATFORM_TELEGRAM,
                    Source.is_active.is_(True),
                    ~pending_condition(),
                )
                .order_by(Source.id)
            )
        )

    added_total, collected = await _collect_sources(
        client, session_factory, source_ids, media_dir, backfill_limit
    )
    if source_ids and not collected:
        raise TelegramCycleError(
            f"No Telegram channel was collected in this cycle ({len(source_ids)} tried)"
        )
    logger.info(
        "Telegram cycle finished: %d sources, %d new items", len(source_ids), added_total
    )
    return added_total


async def _collect_sources(
    client: TelegramClient,
    session_factory: sessionmaker[Session],
    source_ids: list[int],
    media_dir: Path | None,
    backfill_limit: int | None = None,
) -> tuple[int, int]:
    """Collect the given sources one after another; a failure is stored on its source.

    :param client: Connected, signed-in Telethon client.
    :param session_factory: Factory of database sessions.
    :param source_ids: Ids of looked-up Telegram sources.
    :param media_dir: Folder for image previews; ``None`` stores the posts without them.
    :param backfill_limit: Messages taken from a never collected channel; ``None`` = the
        default.
    :return: Number of feed items added and number of sources collected without an error.
    """
    added_total = 0
    collected = 0
    for source_id in source_ids:
        try:
            added_total += await collect_source(
                client, session_factory, source_id, media_dir, backfill_limit
            )
            collected += 1
        except FloodWaitError as err:
            # Telegram asked for a pause longer than Telethon waits by itself. Obey it;
            # the channel is collected again in the next cycle.
            logger.warning("Flood wait of %d s at source %d", err.seconds, source_id)
            record_source_error(session_factory, source_id, err)
            await asyncio.sleep(err.seconds)
        except Exception as err:
            # Worker-loop boundary: one broken channel (left, banned, network error)
            # must not stop the collection of the others.
            logger.exception("Collection of source %d failed", source_id)
            record_source_error(session_factory, source_id, err)
        await asyncio.sleep(config.TELEGRAM_CHANNEL_PAUSE_SECONDS)
    return added_total, collected


async def run_collector(
    settings: Settings, session_factory: sessionmaker[Session], *, once: bool = False
) -> None:
    """Collect Telegram posts until the process is stopped.

    In the endless mode a failed cycle (for example, a lost proxy) is logged and the next
    cycle tries again, first connecting again when the connection was lost. A signed-out
    session still stops the collector, because no later cycle can work. A single run
    (``once``) raises every error.

    :param settings: Runtime settings with the Telegram credentials.
    :param session_factory: Factory of database sessions.
    :param once: Run a single cycle and return.
    :raises TelegramNotAuthorizedError: If the session is missing or signed out.
    :raises UnauthorizedError: If Telegram signs the session out while the collector runs.
    :raises ConfigError: If the credentials or the proxy URL are invalid.
    """
    interval_seconds = settings.poll_interval_seconds
    if once:
        with recorded_run(session_factory, config.PLATFORM_TELEGRAM, interval_seconds):
            async with authorized_client(settings) as client:
                await run_cycle(
                    client, session_factory, settings.media_dir, settings.backfill_limit
                )
        return
    while True:
        try:
            # A new connection each cycle: the first connection gets the same retries as
            # the others, and a proxy that moved to another port is found again.
            with recorded_run(session_factory, config.PLATFORM_TELEGRAM, interval_seconds):
                async with authorized_client(settings) as client:
                    await run_cycle(
                        client, session_factory, settings.media_dir, settings.backfill_limit
                    )
        except (UnauthorizedError, TelegramNotAuthorizedError):
            raise
        except Exception:
            # Worker-loop boundary: a lost connection, a stopped proxy or a failed request
            # for the channel list must not end the collector; the next cycle tries again.
            logger.exception(
                "Telegram cycle failed; the next one starts in %d s", interval_seconds
            )
        async def check_new_sources() -> None:
            """Collect new channels and older posts the reader asked for; log a failure.

            :raises UnauthorizedError: If Telegram signed the session out.
            :raises TelegramNotAuthorizedError: If the session is not signed in.
            """
            for step, name in (
                (collect_new_sources, "new-source check"),
                (collect_older_requests, "older-posts check"),
            ):
                try:
                    await step(settings, session_factory)
                except (UnauthorizedError, TelegramNotAuthorizedError):
                    raise
                except Exception:
                    # Worker-loop boundary: the next check or cycle tries again.
                    logger.exception("Telegram %s failed; the collector goes on", name)

        await wait_interval(
            interval_seconds, config.TELEGRAM_NEW_SOURCE_CHECK_SECONDS, check_new_sources
        )


def _new_source_ids(session_factory: sessionmaker[Session]) -> list[int]:
    """List the active channels that were never collected and have no stored error.

    Channels added by link are among them until they are looked up and collected. A
    channel whose first try failed is left to the full cycles.

    :param session_factory: Factory of database sessions.
    :return: Ids of the sources.
    """
    with session_factory() as session:
        return list(
            session.scalars(
                select(Source.id)
                .where(
                    Source.platform == config.PLATFORM_TELEGRAM,
                    Source.is_active.is_(True),
                    Source.last_collected_at.is_(None),
                    Source.last_error.is_(None),
                )
                .order_by(Source.id)
            )
        )


async def collect_new_sources(settings: Settings, session_factory: sessionmaker[Session]) -> int:
    """Look up and collect the channels added since the last cycle.

    Telegram is connected only when there is such a channel.

    :param settings: Runtime settings with the Telegram credentials.
    :param session_factory: Factory of database sessions.
    :return: Number of feed items added.
    :raises TelegramNotAuthorizedError: If the session is missing or signed out.
    """
    if not _new_source_ids(session_factory):
        return 0
    async with authorized_client(settings) as client:
        await resolve_pending(client, session_factory, retry_failed=False)
        with session_factory() as session:
            source_ids = list(
                session.scalars(
                    select(Source.id).where(
                        Source.id.in_(_new_source_ids(session_factory)), ~pending_condition()
                    )
                )
            )
        added, _ = await _collect_sources(
            client, session_factory, source_ids, settings.media_dir, settings.backfill_limit
        )
    logger.info("Collected %d new Telegram sources: %d items", len(source_ids), added)
    return added
