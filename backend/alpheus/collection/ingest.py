"""Platform-independent storage of collected items.

Every collector converts its platform's publications into :class:`NormalizedItem`
objects and passes them to :func:`store_items`.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from alpheus import config
from alpheus.db.models import FeedItem, Source
from alpheus.exceptions import ConfigError
from alpheus.feed.ads import flag_new_items
from alpheus.feed.search import index_items

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class NormalizedItem:
    """One publication in the common shape shared by all platforms."""

    external_id: str
    text: str
    url: str
    published_at: datetime
    author: str | None = None
    content_type: str = config.CONTENT_TYPE_POST
    attachments: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] | None = None


def store_items(session: Session, source: Source, items: Sequence[NormalizedItem]) -> int:
    """Store the items of one source that are not stored yet.

    The check is done in Python and not with ``ON CONFLICT``, so it works on every
    database. This is safe because one collector process writes a source at a time; the
    unique constraint on ``(source_id, external_id)`` still guards against duplicates.
    The caller commits the session.

    :param session: Open database session.
    :param source: Source the items belong to.
    :param items: Normalized items; repeated ``external_id`` values are stored once.
    :return: Number of items added.
    """
    if not items:
        return 0

    external_ids = [item.external_id for item in items]
    known_ids = set(
        session.scalars(
            select(FeedItem.external_id).where(
                FeedItem.source_id == source.id,
                FeedItem.external_id.in_(external_ids),
            )
        )
    )

    new_items = []
    for item in items:
        if item.external_id in known_ids:
            continue
        known_ids.add(item.external_id)
        feed_item = FeedItem(
            source_id=source.id,
            external_id=item.external_id,
            author=item.author,
            text=item.text,
            url=item.url,
            content_type=item.content_type,
            published_at=item.published_at,
            attachments=list(item.attachments),
            raw=item.raw,
        )
        session.add(feed_item)
        new_items.append(feed_item)

    session.flush()
    # After the flush the new items have ids, which the ad flags refer to.
    flag_new_items(session, new_items)
    try:
        index_items(session, new_items)
    except ConfigError as err:
        # Without pymorphy3 search falls back to the raw text; collection goes on.
        logger.warning("New posts are not indexed for search: %s", err)
    return len(new_items)
