"""Queries and changes for sources."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from alpheus import config
from alpheus.db.models import AdFlag, FeedItem, FeedItemState, Source
from alpheus.feed.ads import not_ad_condition
from alpheus.feed.item_state import unread_condition
from alpheus.feed.muting import not_muted_condition


def list_sources_with_unread(session: Session) -> list[tuple[Source, int]]:
    """List all sources with the number of unread items in each; ads are not counted.

    :param session: Open database session.
    :return: Pairs of source and unread count, ordered by title without regard to case.
    """
    unread = (
        select(FeedItem.source_id, func.count(FeedItem.id).label("unread_count"))
        .outerjoin(FeedItemState, FeedItemState.item_id == FeedItem.id)
        .outerjoin(AdFlag, AdFlag.item_id == FeedItem.id)
        .where(unread_condition(), not_ad_condition(), not_muted_condition())
        .group_by(FeedItem.source_id)
        .subquery()
    )
    statement = select(Source, func.coalesce(unread.c.unread_count, 0)).outerjoin(
        unread, unread.c.source_id == Source.id
    )
    rows = [(source, unread_count) for source, unread_count in session.execute(statement)]
    # Sorted here, not in SQL: SQLite's lower() folds only ASCII letters, so Cyrillic
    # titles with a capital would come before every lowercase one.
    rows.sort(key=lambda row: (row[0].title.casefold(), row[0].id))
    return rows


def count_unread(session: Session, source_id: int) -> int:
    """Count the unread items of one source; ads are not counted.

    :param session: Open database session.
    :param source_id: Id of the source.
    :return: Number of unread items.
    """
    statement = (
        select(func.count(FeedItem.id))
        .outerjoin(FeedItemState, FeedItemState.item_id == FeedItem.id)
        .outerjoin(AdFlag, AdFlag.item_id == FeedItem.id)
        .where(
            FeedItem.source_id == source_id,
            unread_condition(),
            not_ad_condition(),
            not_muted_condition(),
        )
    )
    return session.scalar(statement) or 0


@dataclass(frozen=True)
class SourceStats:
    """Post counts of one source for its channel page.

    Every stored post is counted, ads and muted posts too.
    """

    post_count: int
    recent_post_count: int
    last_post_at: datetime | None


def source_stats(session: Session, source_id: int, now: datetime) -> SourceStats:
    """Count the stored posts of a source and find its newest post.

    :param session: Open database session.
    :param source_id: Id of the source.
    :param now: Current time (timezone-aware).
    :return: The counts.
    :raises LookupError: If the source does not exist.
    """
    if session.get(Source, source_id) is None:
        raise LookupError(f"Source {source_id} does not exist")
    since = now - timedelta(days=config.SOURCE_STATS_RECENT_DAYS)
    post_count, recent_post_count, last_post_at = session.execute(
        select(
            func.count(FeedItem.id),
            func.count(FeedItem.id).filter(FeedItem.published_at >= since),
            func.max(FeedItem.published_at),
        ).where(FeedItem.source_id == source_id)
    ).one()
    return SourceStats(post_count or 0, recent_post_count or 0, last_post_at)


def set_source_active(session: Session, source_id: int, is_active: bool) -> Source:
    """Switch the collection of a source on or off.

    The caller commits the session.

    :param session: Open database session.
    :param source_id: Id of the source.
    :param is_active: New value of the flag.
    :return: The changed source.
    :raises LookupError: If the source does not exist.
    """
    source = session.get(Source, source_id)
    if source is None:
        raise LookupError(f"Source {source_id} does not exist")
    source.is_active = is_active
    session.flush()
    return source
