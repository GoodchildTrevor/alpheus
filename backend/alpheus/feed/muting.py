"""Muted words: posts that contain a word or phrase the reader muted are hidden like ads.

A phrase matches a post when its lemmas follow each other in the post's lemma text (see
:mod:`alpheus.feed.search`), so every form of the words is muted: «розыгрыш» also hides
«розыгрыша» and «розыгрыши». Posts not indexed yet are never muted. The matches are kept in
the ``muted_items`` table, so the feed only checks a list of ids.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import ColumnElement, delete, func, select
from sqlalchemy.orm import Session

from alpheus.db.models import FeedItem, MutedItem, MutedWord
from alpheus.exceptions import AlpheusError
from alpheus.feed.search import lemma_text, match_muted


class MutedWordError(AlpheusError):
    """A muted word cannot be added: it has no words, or it is muted already."""


def not_muted_condition() -> ColumnElement[bool]:
    """Build the SQL condition "this feed item contains no muted phrase".

    :return: Condition for a ``WHERE`` clause.
    """
    return FeedItem.id.not_in(select(MutedItem.item_id))


def refresh_muted_items(session: Session) -> None:
    """Match every indexed post against every muted phrase again; the caller commits.

    Run at the API's start, so matches are complete also for a database written by an
    older version.

    :param session: Open database session.
    """
    match_muted(session)


def list_muted(session: Session) -> list[tuple[MutedWord, int]]:
    """List the muted words with the number of stored posts each one hides.

    :param session: Open database session.
    :return: Pairs of word and count, in the order they were added.
    """
    hidden = (
        select(MutedItem.word_id, func.count(MutedItem.item_id).label("hidden"))
        .group_by(MutedItem.word_id)
        .subquery()
    )
    statement = (
        select(MutedWord, func.coalesce(hidden.c.hidden, 0))
        .outerjoin(hidden, hidden.c.word_id == MutedWord.id)
        .order_by(MutedWord.id)
    )
    return [(word, count) for word, count in session.execute(statement)]


def add_muted(session: Session, phrase: str) -> MutedWord:
    """Mute a word or phrase. The caller commits the session.

    :param session: Open database session.
    :param phrase: Word or phrase as the reader typed it.
    :return: The stored entry.
    :raises MutedWordError: If the phrase has no words, or the same words are muted already.
    :raises ConfigError: If pymorphy3 is not installed.
    """
    cleaned = " ".join(phrase.split())
    lemmas = lemma_text(cleaned)
    if not lemmas.strip():
        raise MutedWordError("Type a word of at least two letters")
    if session.scalar(select(MutedWord.id).where(MutedWord.lemmas == lemmas)) is not None:
        raise MutedWordError(f"«{cleaned}» is muted already")
    word = MutedWord(phrase=cleaned, lemmas=lemmas)
    session.add(word)
    session.flush()
    match_muted(session, word_ids=[word.id])
    return word


def remove_muted(session: Session, word_id: int) -> None:
    """Unmute a word. The caller commits the session.

    :param session: Open database session.
    :param word_id: Id of the entry.
    :raises LookupError: If the entry does not exist.
    """
    word = session.get(MutedWord, word_id)
    if word is None:
        raise LookupError(f"Muted word {word_id} not found")
    session.execute(delete(MutedItem).where(MutedItem.word_id == word_id))
    session.delete(word)
    session.flush()


def muted_by(session: Session, item_ids: Iterable[int]) -> dict[int, str]:
    """Find which muted phrase hides each of the given posts.

    :param session: Open database session.
    :param item_ids: Ids of the posts.
    :return: Map from post id to the first muted phrase it contains; others are absent.
    """
    ids = list(item_ids)
    if not ids:
        return {}
    statement = (
        select(MutedItem.item_id, MutedWord.phrase)
        .join(MutedWord, MutedWord.id == MutedItem.word_id)
        .where(MutedItem.item_id.in_(ids))
        .order_by(MutedWord.id)
    )
    found: dict[int, str] = {}
    for item_id, phrase in session.execute(statement):
        found.setdefault(item_id, phrase)
    return found
