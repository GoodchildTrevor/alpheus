"""Cleanup of old posts and of switched-off sources left without posts.

Posts are kept for ``ALPHEUS_KEEP_DAYS`` days after their collection. The collection date is
used, not the publication date, so older posts the reader loaded by hand stay as long as new
ones. Saved posts and posts filed in a folder by hand are never deleted. A switched-off
source that has no posts left is deleted too; switched-on sources always stay. A switched-off
source that was never collected (for example one ``sync-sources`` just added) stays for the
same number of days after it was added, so the reader can switch it on.

SQLite does not enforce the foreign-key cascades, so the rows that refer to a deleted post
or source are deleted here as well, and so are the downloaded Telegram previews.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, exists, or_, select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.collection.loop_timing import wait_interval
from alpheus.db.models import (
    AdFlag,
    Event,
    EventExcludedItem,
    EventItem,
    EventLink,
    EventsOffSource,
    FeedItem,
    FeedItemState,
    FolderItem,
    FolderSource,
    ItemEmbedding,
    ItemSearchText,
    MutedItem,
    OlderPostsRequest,
    Source,
)
from alpheus.db.types import utc_now
from alpheus.events.grouping import settle_event
from alpheus.settings import Settings

logger = logging.getLogger(__name__)

# Tables whose rows belong to one post, by their post id column.
_ITEM_ROWS = (
    FeedItemState.item_id,
    AdFlag.item_id,
    FolderItem.item_id,
    ItemEmbedding.item_id,
    EventItem.item_id,
    EventExcludedItem.item_id,
    ItemSearchText.item_id,
    MutedItem.item_id,
)
# Tables whose rows belong to one source, by their source id column.
_SOURCE_ROWS = (FolderSource.source_id, EventsOffSource.source_id, OlderPostsRequest.source_id)


@dataclass
class CleanupResult:
    """What a cleanup deleted, or would delete in a dry run."""

    posts: int = 0
    previews: int = 0
    # Titles of the deleted sources.
    sources: list[str] = field(default_factory=list)


def old_item_ids(session: Session, cutoff: datetime) -> list[int]:
    """List the posts collected before the cutoff that the reader did not keep.

    :param session: Open database session.
    :param cutoff: Posts collected before this moment are old.
    :return: Ids of the posts to delete.
    """
    saved = select(FeedItemState.item_id).where(FeedItemState.is_saved.is_(True))
    filed = select(FolderItem.item_id)
    return list(
        session.scalars(
            select(FeedItem.id).where(
                FeedItem.collected_at < cutoff,
                FeedItem.id.not_in(saved),
                FeedItem.id.not_in(filed),
            )
        )
    )


def _preview_paths(session: Session, item_ids: Sequence[int]) -> list[str]:
    """Collect the downloaded previews of the given posts.

    :param session: Open database session.
    :param item_ids: Ids of the posts.
    :return: Paths relative to the media folder.
    """
    paths = []
    for attachments in session.scalars(
        select(FeedItem.attachments).where(FeedItem.id.in_(item_ids))
    ):
        for attachment in attachments or []:
            preview = attachment.get("preview") if isinstance(attachment, dict) else None
            if isinstance(preview, str):
                paths.append(preview)
    return paths


def _delete_items(session: Session, item_ids: Sequence[int]) -> None:
    """Delete posts with every row that refers to them.

    :param session: Open database session.
    :param item_ids: Ids of the posts.
    """
    for column in _ITEM_ROWS:
        session.execute(delete(column.class_).where(column.in_(item_ids)))
    session.execute(
        delete(EventLink).where(
            or_(EventLink.item_id.in_(item_ids), EventLink.anchor_item_id.in_(item_ids))
        )
    )
    session.execute(delete(FeedItem).where(FeedItem.id.in_(item_ids)))


def _delete_empty_switched_off_sources(session: Session, cutoff: datetime) -> list[str]:
    """Delete the switched-off sources that have no posts left.

    A never-collected source added on or after the cutoff stays.

    :param session: Open database session.
    :param cutoff: Never-collected sources added before this moment are old.
    :return: Titles of the deleted sources.
    """
    has_posts = exists().where(FeedItem.source_id == Source.id)
    new_and_never_collected = Source.last_collected_at.is_(None) & (Source.created_at >= cutoff)
    sources = list(
        session.execute(
            select(Source.id, Source.title).where(
                Source.is_active.is_(False), ~has_posts, ~new_and_never_collected
            )
        )
    )
    source_ids = [source_id for source_id, _ in sources]
    if source_ids:
        for column in _SOURCE_ROWS:
            session.execute(delete(column.class_).where(column.in_(source_ids)))
        session.execute(delete(Source).where(Source.id.in_(source_ids)))
    return [title for _, title in sources]


def _move_feed_starts(session: Session, cutoff: datetime) -> None:
    """Make site feeds skip entries published before the cutoff.

    A site feed can keep an entry for months. Without this, a deleted entry that is still
    in the feed would come back as a new unread post. The RSS collector takes only entries
    published on or after ``collect_cursor`` (see ``alpheus.rss.collector``); a deleted
    post was collected, and so published, before the cutoff.

    :param session: Open database session.
    :param cutoff: Posts collected before this moment were deleted.
    """
    feeds = session.scalars(select(Source).where(Source.platform == config.PLATFORM_RSS))
    for feed in feeds:
        start = datetime.fromisoformat(feed.collect_cursor) if feed.collect_cursor else None
        if start is None or start < cutoff:
            feed.collect_cursor = cutoff.isoformat()


def _vk_image_files(media_dir: Path, item_ids: Sequence[int]) -> list[Path]:
    """Find the cached VK pictures of the given posts (``vk/<post id>_<number>.jpg``).

    :param media_dir: Folder of the downloaded previews.
    :param item_ids: Ids of the posts.
    :return: Files of those posts.
    """
    folder = media_dir / config.VK_MEDIA_SUBDIR
    if not item_ids or not folder.is_dir():
        return []
    wanted = {str(item_id) for item_id in item_ids}
    return [
        path
        for path in folder.iterdir()
        if path.suffix == config.VK_IMAGE_SUFFIX and path.name.split("_", 1)[0] in wanted
    ]


def _remove_previews(media_dir: Path, paths: Sequence[str]) -> int:
    """Delete preview files; a missing file is skipped.

    :param media_dir: Folder of the downloaded previews.
    :param paths: Paths relative to the media folder.
    :return: Number of files deleted.
    """
    root = media_dir.resolve()
    removed = 0
    for relative in paths:
        target = (root / relative).resolve()
        # The paths come from the database; a path that leads out of the folder is ignored.
        if not target.is_relative_to(root):
            logger.warning("Preview path outside the media folder is skipped: %s", relative)
            continue
        try:
            target.unlink()
        except FileNotFoundError:
            continue
        removed += 1
    return removed


def clean_up(
    session_factory: sessionmaker[Session],
    keep_days: int,
    media_dir: Path,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
) -> CleanupResult:
    """Delete old posts, their previews and the switched-off sources left without posts.

    :param session_factory: Factory of database sessions.
    :param keep_days: Days posts are kept after their collection.
    :param media_dir: Folder of the downloaded previews.
    :param now: Current time; the real time when omitted.
    :param dry_run: Count what would go, change nothing.
    :return: What was deleted, or would be in a dry run.
    """
    cutoff = (now or utc_now()) - timedelta(days=keep_days)
    result = CleanupResult()
    previews: list[str] = []
    with session_factory() as session:
        item_ids = old_item_ids(session, cutoff)
        touched_events: set[int] = set()
        for start in range(0, len(item_ids), config.CLEANUP_BATCH_SIZE):
            batch = item_ids[start : start + config.CLEANUP_BATCH_SIZE]
            previews.extend(_preview_paths(session, batch))
            touched_events.update(
                session.scalars(select(EventItem.event_id).where(EventItem.item_id.in_(batch)))
            )
            _delete_items(session, batch)
        # An event that keeps a saved post must not count the deleted ones.
        for event_id in touched_events:
            settle_event(session, event_id)
        session.execute(delete(Event).where(~exists().where(EventItem.event_id == Event.id)))
        result.posts = len(item_ids)
        result.sources = _delete_empty_switched_off_sources(session, cutoff)
        _move_feed_starts(session, cutoff)
        vk_images = _vk_image_files(media_dir, item_ids)
        if dry_run:
            session.rollback()
            result.previews = len(previews) + len(vk_images)
            return result
        session.commit()
    root = media_dir.resolve()
    relative_vk = [path.resolve().relative_to(root).as_posix() for path in vk_images]
    result.previews = _remove_previews(media_dir, previews + relative_vk)
    return result


async def run_cleanup_loop(settings: Settings, session_factory: sessionmaker[Session]) -> None:
    """Clean up once a day until the task is cancelled; a failed run is logged.

    :param settings: Runtime settings with the number of days to keep.
    :param session_factory: Factory of database sessions.
    """
    keep_days = settings.keep_days
    if keep_days is None:
        return

    async def no_check() -> None:
        """Nothing runs between two cleanups."""

    while True:
        try:
            result = clean_up(session_factory, keep_days, settings.media_dir)
            logger.info(
                "Cleanup: %d posts older than %d days deleted, %d previews, %d sources%s",
                result.posts,
                keep_days,
                result.previews,
                len(result.sources),
                f" ({', '.join(result.sources)})" if result.sources else "",
            )
        except Exception:
            # Worker-loop boundary: a failed cleanup must not stop the collectors; the next
            # one tries again.
            logger.exception("Cleanup failed; the next one runs in a day")
        await wait_interval(
            config.CLEANUP_INTERVAL_SECONDS, config.CLEANUP_CHECK_SECONDS, no_check
        )

