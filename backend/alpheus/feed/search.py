"""Search by word forms: a lowercase copy of each post's text and the lemmas of its words.

SQLite's ``lower()`` and ``LIKE`` fold the case of Latin letters only, so the copy is made in
Python. The lemmas let «кошка» find «кошек» and «люди» find «человек». New posts are indexed
when they are stored; older posts are indexed by :func:`index_missing`.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from sqlalchemy import delete, insert, select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.db.models import FeedItem, ItemSearchText, MutedItem, MutedWord
from alpheus.exceptions import ConfigError
from alpheus.feed.text_norm import lemmatize

logger = logging.getLogger(__name__)


def plain_text(text: str) -> str:
    """Return the form of a text that search compares: lowercase, "ё" as "е", single spaces.

    :param text: Post text or search text.
    :return: The search form.
    """
    return " ".join(text.lower().replace("ё", "е").split())


def lemma_text(text: str) -> str:
    """Return the lemmas of a text separated by spaces, with a space at both ends.

    The outer spaces let a ``LIKE '% lemma %'`` pattern match whole lemmas only.

    :param text: Post text.
    :return: Lemma text such as ``" налог платить "``.
    :raises ConfigError: If pymorphy3 is not installed.
    """
    return f" {' '.join(lemmatize(text))} "


def index_items(session: Session, items: Iterable[FeedItem]) -> None:
    """Store the search form of items that have ids (flushed); the caller commits.

    The items are also checked against the muted phrases (see :func:`match_muted`).

    :param session: Open database session.
    :param items: The items.
    :raises ConfigError: If pymorphy3 is not installed.
    """
    item_ids = []
    for item in items:
        session.merge(
            ItemSearchText(item_id=item.id, plain=plain_text(item.text), lemmas=lemma_text(item.text))
        )
        item_ids.append(item.id)
    if item_ids:
        session.flush()
        match_muted(session, item_ids=item_ids)


def match_muted(
    session: Session, *, item_ids: list[int] | None = None, word_ids: list[int] | None = None
) -> None:
    """Store which indexed posts contain which muted phrase; the caller commits.

    A phrase matches a post when its lemmas follow each other in the post's lemma text.
    Without arguments every pair is checked again.

    :param session: Open database session.
    :param item_ids: Check only these posts.
    :param word_ids: Check only these muted phrases.
    """
    match = select(ItemSearchText.item_id, MutedWord.id).join(
        MutedWord, ItemSearchText.lemmas.contains(MutedWord.lemmas)
    )
    stale = delete(MutedItem)
    if item_ids is not None:
        match = match.where(ItemSearchText.item_id.in_(item_ids))
        stale = stale.where(MutedItem.item_id.in_(item_ids))
    if word_ids is not None:
        match = match.where(MutedWord.id.in_(word_ids))
        stale = stale.where(MutedItem.word_id.in_(word_ids))
    session.execute(stale)
    session.execute(insert(MutedItem).from_select(["item_id", "word_id"], match))


def index_missing(session_factory: sessionmaker[Session]) -> int:
    """Index every stored post that has no search form yet, one batch per transaction.

    Errors are logged, not raised: until a post is indexed, search falls back to its raw
    text, so the feed keeps working.

    :param session_factory: Factory of database sessions.
    :return: Number of posts indexed.
    """
    indexed = 0
    try:
        while True:
            with session_factory() as session:
                items = session.scalars(
                    select(FeedItem)
                    .outerjoin(ItemSearchText, ItemSearchText.item_id == FeedItem.id)
                    .where(ItemSearchText.item_id.is_(None))
                    .limit(config.SEARCH_INDEX_BATCH_SIZE)
                ).all()
                if not items:
                    break
                index_items(session, items)
                session.commit()
                indexed += len(items)
    except ConfigError as err:
        logger.error("Search by word forms is off: %s", err)
    except Exception:
        # Worker boundary of a background thread: search still works on the raw text.
        logger.exception("Indexing posts for search failed after %d posts", indexed)
    if indexed:
        logger.info("Indexed %d posts for search", indexed)
    return indexed
