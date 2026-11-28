"""Read and saved state of feed items."""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import ColumnElement, or_, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import Session

from alpheus.db.models import FeedItem, FeedItemState
from alpheus.db.types import utc_now


def unread_condition() -> ColumnElement[bool]:
    """Build the SQL condition "this feed item is unread".

    The query must outer-join :class:`FeedItemState`: an item without a state row is
    unread.

    :return: Condition for a ``WHERE`` clause.
    """
    return or_(FeedItemState.item_id.is_(None), FeedItemState.is_read.is_(False))


def set_item_state(
    session: Session,
    item_id: int,
    *,
    is_read: bool | None = None,
    is_saved: bool | None = None,
) -> FeedItemState:
    """Change the read and saved flags of one item.

    The caller commits the session.

    :param session: Open database session.
    :param item_id: Id of the feed item.
    :param is_read: New read flag; ``None`` leaves it unchanged.
    :param is_saved: New saved flag; ``None`` leaves it unchanged.
    :return: The state after the change.
    :raises LookupError: If the feed item does not exist.
    """
    if session.get(FeedItem, item_id) is None:
        raise LookupError(f"Feed item {item_id} does not exist")

    _ensure_state_rows(session, [item_id])
    state = session.get(FeedItemState, item_id)

    now = utc_now()
    if is_read is not None:
        state.is_read = is_read
        state.read_at = now if is_read else None
    if is_saved is not None:
        state.is_saved = is_saved
        state.saved_at = now if is_saved else None

    session.flush()
    return state


def mark_items_read(session: Session, item_ids: Sequence[int]) -> int:
    """Mark several items as read.

    Unknown ids are ignored. The caller commits the session.

    :param session: Open database session.
    :param item_ids: Ids of the feed items.
    :return: Number of items whose state changed.
    """
    existing_ids = sorted(set(session.scalars(select(FeedItem.id).where(FeedItem.id.in_(item_ids)))))
    if not existing_ids:
        return 0

    _ensure_state_rows(session, existing_ids)
    result = session.execute(
        update(FeedItemState)
        .where(FeedItemState.item_id.in_(existing_ids), FeedItemState.is_read.is_(False))
        .values(is_read=True, read_at=utc_now())
    )
    session.flush()
    return result.rowcount


# "Insert, or skip if the row exists" of the supported databases.
_INSERT_BY_DIALECT = {"sqlite": sqlite.insert, "postgresql": postgresql.insert}


def _ensure_state_rows(session: Session, item_ids: Sequence[int]) -> None:
    """Make sure each item has a state row, in one statement that cannot collide.

    Reading first and inserting after would let a parallel request (a scroll batch and a
    click on Save) insert the same row in between and fail.

    :param session: Open database session.
    :param item_ids: Ids of existing feed items.
    """
    insert = _INSERT_BY_DIALECT[session.get_bind().dialect.name]
    session.execute(
        insert(FeedItemState)
        .values([{"item_id": item_id, "is_read": False, "is_saved": False} for item_id in item_ids])
        .on_conflict_do_nothing(index_elements=[FeedItemState.item_id])
    )
