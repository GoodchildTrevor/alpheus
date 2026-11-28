"""Feed queries: filters, keyset pagination and cursor encoding."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import ColumnElement, Select, and_, func, or_, select
from sqlalchemy.orm import Session

from alpheus import config
from alpheus.db.models import AdFlag, EventItem, FeedItem, FeedItemState, ItemSearchText, Source
from alpheus.exceptions import ConfigError
from alpheus.feed.ads import not_ad_condition
from alpheus.feed.folders import folder_condition
from alpheus.feed.item_state import unread_condition
from alpheus.feed.muting import not_muted_condition
from alpheus.feed.search import plain_text
from alpheus.feed.text_norm import lemmatize


@dataclass(frozen=True)
class FeedFilters:
    """Filters of one feed request; ``None`` means "do not filter by this field"."""

    view: str = config.FEED_VIEW_ALL
    platform: str | None = None
    source_id: int | None = None
    content_type: str | None = None
    query: str | None = None
    folder_id: int | None = None
    # Ads are left out unless asked for; Saved and posts put in a folder by hand always
    # show them.
    show_ads: bool = False
    # Show one card per event (its newest post that passes the filters) instead of every
    # post of it. A single source's feed is never grouped.
    group_events: bool = False
    # Keep only posts that belong to an event (the "Events" list); such a feed is grouped.
    events_only: bool = False
    # Posts with a muted word are left out unless asked for; Saved and posts put in a folder
    # by hand always show them.
    show_muted: bool = False


@dataclass(frozen=True)
class FeedRow:
    """One feed item with its source, the reader's state and its ad flag.

    ``state`` and ``ad`` are ``None`` when the item has no such row.
    """

    item: FeedItem
    source: Source
    state: FeedItemState | None
    ad: AdFlag | None = None


def _epoch() -> datetime:
    """Return the Unix epoch as a timezone-aware UTC datetime.

    :return: 1970-01-01 00:00 UTC.
    """
    return datetime.fromtimestamp(0, UTC)


def encode_cursor(published_at: datetime, item_id: int) -> str:
    """Encode the position of a feed item as an opaque cursor.

    The cursor holds only digits and a separator, so it needs no URL escaping. The time
    is stored in whole microseconds, computed with integer arithmetic to stay exact.

    :param published_at: Publication time of the last item of a page (timezone-aware).
    :param item_id: Id of that item.
    :return: Cursor text for the next page request.
    """
    microseconds = (published_at - _epoch()) // timedelta(microseconds=1)
    return f"{microseconds}{config.FEED_CURSOR_SEPARATOR}{item_id}"


def decode_cursor(cursor: str) -> tuple[datetime, int]:
    """Decode a cursor made by :func:`encode_cursor`.

    :param cursor: Cursor text from the client.
    :return: Publication time and item id of the last item of the previous page.
    :raises ValueError: If the text is not a valid cursor.
    """
    microseconds_text, _, item_id_text = cursor.partition(config.FEED_CURSOR_SEPARATOR)
    # int() alone is too tolerant: it also accepts signs, spaces and "1_000".
    if not all(part.isascii() and part.isdigit() for part in (microseconds_text, item_id_text)):
        raise ValueError("Invalid feed cursor")
    try:
        published_at = _epoch() + timedelta(microseconds=int(microseconds_text))
    except OverflowError as err:
        raise ValueError("Invalid feed cursor") from err
    return published_at, int(item_id_text)


def _escape_like(text: str) -> str:
    """Escape LIKE wildcards in user text, so it is searched literally.

    :param text: Search text from the user.
    :return: Text that is safe inside a LIKE pattern with ``config.LIKE_ESCAPE_CHAR``.
    """
    escape = config.LIKE_ESCAPE_CHAR
    return text.replace(escape, escape * 2).replace("%", f"{escape}%").replace("_", f"{escape}_")


def _apply_filters(statement: Select, filters: FeedFilters) -> Select:
    """Add the ``WHERE`` conditions of the filters to a feed statement.

    :param statement: Statement that joins feed items, sources and item states.
    :param filters: Filters of the request.
    :return: The statement with the conditions added.
    """
    if filters.view == config.FEED_VIEW_UNREAD:
        statement = statement.where(unread_condition())
    elif filters.view == config.FEED_VIEW_SAVED:
        statement = statement.where(FeedItemState.is_saved.is_(True))

    if filters.folder_id is not None:
        # The folder decides about ads itself: posts put in by hand always stay. Saved
        # shows saved ads and muted posts, inside a folder too.
        saved = filters.view == config.FEED_VIEW_SAVED
        statement = statement.where(
            folder_condition(
                filters.folder_id,
                show_ads=filters.show_ads or saved,
                show_muted=filters.show_muted or saved,
            )
        )
    elif filters.view != config.FEED_VIEW_SAVED:
        if not filters.show_ads:
            statement = statement.where(not_ad_condition())
        if not filters.show_muted:
            statement = statement.where(not_muted_condition())

    if filters.source_id is not None:
        statement = statement.where(FeedItem.source_id == filters.source_id)
    elif filters.view != config.FEED_VIEW_SAVED and filters.folder_id is None:
        # A switched-off source leaves the common feed, but its saved items and the items
        # in folders stay reachable, and the source can still be opened directly.
        statement = statement.where(Source.is_active.is_(True))

    if filters.platform is not None:
        statement = statement.where(Source.platform == filters.platform)
    if filters.content_type is not None:
        statement = statement.where(FeedItem.content_type == filters.content_type)
    if filters.query:
        statement = statement.where(_search_condition(filters.query))
    if filters.events_only:
        statement = statement.where(FeedItem.id.in_(select(EventItem.item_id)))
    return statement


def _term_condition(term: str) -> ColumnElement[bool]:
    """Match one search word: as a piece of the text, or by its dictionary form.

    :param term: One word of the search text, as the reader typed it.
    :return: Condition on :class:`ItemSearchText`.
    """
    piece = ItemSearchText.plain.like(
        f"%{_escape_like(plain_text(term))}%", escape=config.LIKE_ESCAPE_CHAR
    )
    try:
        lemmas = lemmatize(term)
    except ConfigError:
        # Without pymorphy3 only the piece of text is matched.
        lemmas = []
    if not lemmas:
        return piece
    # Lemmas hold letters and hyphens only, so they need no escaping.
    by_form = and_(*(ItemSearchText.lemmas.like(f"% {lemma} %") for lemma in lemmas))
    return or_(piece, by_form)


def _search_condition(query: str) -> ColumnElement[bool]:
    """Match posts that contain every word of the search text in any form.

    A post not indexed yet (see :mod:`alpheus.feed.search`) is matched by its raw text.

    :param query: Search text, stripped and not empty.
    :return: Condition for a ``WHERE`` clause.
    """
    indexed = select(ItemSearchText.item_id).where(
        and_(*(_term_condition(term) for term in query.split()))
    )
    raw = FeedItem.text.ilike(f"%{_escape_like(query)}%", escape=config.LIKE_ESCAPE_CHAR)
    return or_(
        FeedItem.id.in_(indexed),
        and_(FeedItem.id.not_in(select(ItemSearchText.item_id)), raw),
    )


def fetch_rows_by_ids(session: Session, item_ids: list[int]) -> list[FeedRow]:
    """Load feed items by id, newest first, with no filters.

    :param session: Open database session.
    :param item_ids: Ids of the items; unknown ids are ignored.
    :return: The rows.
    """
    statement = (
        select(FeedItem, Source, FeedItemState, AdFlag)
        .join(Source, Source.id == FeedItem.source_id)
        .outerjoin(FeedItemState, FeedItemState.item_id == FeedItem.id)
        .outerjoin(AdFlag, AdFlag.item_id == FeedItem.id)
        .where(FeedItem.id.in_(item_ids))
        .order_by(FeedItem.published_at.desc(), FeedItem.id.desc())
    )
    return [
        FeedRow(item, source, state, ad) for item, source, state, ad in session.execute(statement)
    ]


def _after_condition(
    published_at_column: ColumnElement[datetime],
    id_column: ColumnElement[int],
    after: tuple[datetime, int],
) -> ColumnElement[bool]:
    """Build the keyset condition "older than the last row of the previous page".

    :param published_at_column: Column with the publication time.
    :param id_column: Column with the item id.
    :param after: Decoded cursor of the previous page.
    :return: Condition for a ``WHERE`` clause.
    """
    published_at, item_id = after
    return or_(
        published_at_column < published_at,
        and_(published_at_column == published_at, id_column < item_id),
    )


def _event_leader_ids(
    filters: FeedFilters, after: tuple[datetime, int] | None, limit: int
) -> Select:
    """Select the ids of one page of the grouped feed.

    Each event is shown by its newest post that passes the filters; a post in no event
    stands for itself. The window function runs over all filtered posts before the
    keyset condition, so an event never comes back on a later page with an older post.

    :param filters: Filters of the request.
    :param after: Decoded cursor of the previous page; ``None`` for the first page.
    :param limit: Largest number of rows in the page.
    :return: Statement that selects up to ``limit + 1`` item ids.
    """
    rank = (
        func.row_number()
        .over(
            # Event ids are positive and post ids negative, so the groups never collide.
            partition_by=func.coalesce(EventItem.event_id, -FeedItem.id),
            order_by=(FeedItem.published_at.desc(), FeedItem.id.desc()),
        )
        .label("rank")
    )
    ranked = _apply_filters(
        select(FeedItem.id.label("id"), FeedItem.published_at.label("published_at"), rank)
        .join(Source, Source.id == FeedItem.source_id)
        .outerjoin(FeedItemState, FeedItemState.item_id == FeedItem.id)
        .outerjoin(AdFlag, AdFlag.item_id == FeedItem.id)
        .outerjoin(EventItem, EventItem.item_id == FeedItem.id),
        filters,
    ).subquery()
    statement = select(ranked.c.id).where(ranked.c.rank == 1)
    if after is not None:
        statement = statement.where(_after_condition(ranked.c.published_at, ranked.c.id, after))
    return statement.order_by(ranked.c.published_at.desc(), ranked.c.id.desc()).limit(limit + 1)


def fetch_feed_page(
    session: Session,
    filters: FeedFilters,
    *,
    after: tuple[datetime, int] | None = None,
    limit: int = config.FEED_PAGE_SIZE_DEFAULT,
) -> tuple[list[FeedRow], str | None]:
    """Load one page of the feed, newest first.

    Pagination is keyset-based on ``(published_at, id)``, so new items that arrive
    between two requests do not shift the pages.

    :param session: Open database session.
    :param filters: Filters of the request.
    :param after: Decoded cursor of the previous page; ``None`` for the first page.
    :param limit: Largest number of rows in the page.
    :return: The rows of the page and the cursor of the next page (``None`` at the end).
    """
    statement = (
        select(FeedItem, Source, FeedItemState, AdFlag)
        .join(Source, Source.id == FeedItem.source_id)
        .outerjoin(FeedItemState, FeedItemState.item_id == FeedItem.id)
        .outerjoin(AdFlag, AdFlag.item_id == FeedItem.id)
    )
    if filters.group_events and filters.source_id is None:
        statement = statement.where(FeedItem.id.in_(_event_leader_ids(filters, after, limit)))
    else:
        statement = _apply_filters(statement, filters)
        if after is not None:
            statement = statement.where(
                _after_condition(FeedItem.published_at, FeedItem.id, after)
            )

    # One extra row tells whether a next page exists without a second query.
    statement = statement.order_by(FeedItem.published_at.desc(), FeedItem.id.desc()).limit(
        limit + 1
    )
    rows = [
        FeedRow(item, source, state, ad) for item, source, state, ad in session.execute(statement)
    ]

    next_cursor = None
    if len(rows) > limit:
        rows = rows[:limit]
        last_item = rows[-1].item
        next_cursor = encode_cursor(last_item.published_at, last_item.id)
    return rows, next_cursor
