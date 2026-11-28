"""Queries and changes for the reader's folders of feed items and whole sources.

A folder holds posts in two ways: posts the reader put there one by one, and every post of
the sources (channels, communities) the reader put there.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass

from sqlalchemy import ColumnElement, and_, delete, func, or_, select
from sqlalchemy.orm import Session

from alpheus.db.models import (
    AdFlag,
    FeedItem,
    FeedItemState,
    Folder,
    FolderItem,
    FolderSource,
    Source,
)
from alpheus.feed.ads import not_ad_condition
from alpheus.feed.item_state import unread_condition
from alpheus.feed.muting import not_muted_condition


class FolderNameTakenError(ValueError):
    """Another folder already has this name (letter case is ignored)."""


@dataclass(frozen=True)
class FolderSummary:
    """A folder with its counts.

    ``item_count`` counts the posts put in one by one, ``source_count`` the whole sources,
    ``unread_count`` the unread posts of both kinds that are not ads.
    """

    folder: Folder
    item_count: int
    source_count: int
    unread_count: int


def folder_condition(
    folder_id: int, *, show_ads: bool = False, show_muted: bool = False
) -> ColumnElement[bool]:
    """Build the SQL condition "this feed item is in the folder".

    Posts put in one by one are always in. Posts of a source in the folder are in unless
    they are ads (with ``show_ads`` off) or contain a muted word (with ``show_muted`` off).
    The query must outer-join :class:`AdFlag`.

    :param folder_id: Id of the folder.
    :param show_ads: Keep the ads of the folder's sources.
    :param show_muted: Keep the posts of the folder's sources that contain a muted word.
    :return: Condition for a ``WHERE`` clause.
    """
    by_hand = FeedItem.id.in_(select(FolderItem.item_id).where(FolderItem.folder_id == folder_id))
    by_source = FeedItem.source_id.in_(
        select(FolderSource.source_id).where(FolderSource.folder_id == folder_id)
    )
    if not show_ads:
        by_source = and_(by_source, not_ad_condition())
    if not show_muted:
        by_source = and_(by_source, not_muted_condition())
    return or_(by_hand, by_source)


def _get_folder(session: Session, folder_id: int) -> Folder:
    """Load one folder.

    :param session: Open database session.
    :param folder_id: Id of the folder.
    :return: The folder.
    :raises LookupError: If the folder does not exist.
    """
    folder = session.get(Folder, folder_id)
    if folder is None:
        raise LookupError(f"Folder {folder_id} not found")
    return folder


def _check_name_free(session: Session, name: str, folder_id: int | None = None) -> None:
    """Make sure no other folder has the name, ignoring letter case.

    The check is done in Python: SQLite compares Cyrillic text with case.

    :param session: Open database session.
    :param name: Folder name to check.
    :param folder_id: Id of the folder being renamed; ``None`` for a new folder.
    :raises FolderNameTakenError: If another folder has the same name.
    """
    wanted = name.casefold()
    for other_id, other_name in session.execute(select(Folder.id, Folder.name)):
        if other_id != folder_id and other_name.casefold() == wanted:
            raise FolderNameTakenError(f"A folder named {other_name!r} already exists")


def summarize_folder(session: Session, folder: Folder) -> FolderSummary:
    """Count the posts, sources and unread posts of one folder.

    :param session: Open database session.
    :param folder: The folder.
    :return: The folder with its counts.
    """
    item_count = session.scalar(
        select(func.count()).where(FolderItem.folder_id == folder.id)
    )
    source_count = session.scalar(
        select(func.count()).where(FolderSource.folder_id == folder.id)
    )
    unread_count = session.scalar(
        select(func.count(FeedItem.id))
        .outerjoin(FeedItemState, FeedItemState.item_id == FeedItem.id)
        .outerjoin(AdFlag, AdFlag.item_id == FeedItem.id)
        .where(unread_condition(), folder_condition(folder.id))
    )
    return FolderSummary(folder, item_count or 0, source_count or 0, unread_count or 0)


def list_folder_summaries(session: Session) -> list[FolderSummary]:
    """List all folders with their counts.

    One count query per folder is fine: a reader has a handful of folders.

    :param session: Open database session.
    :return: Folders with counts, ordered by name without regard to case.
    """
    folders = sorted(
        session.scalars(select(Folder)), key=lambda folder: (folder.name.casefold(), folder.id)
    )
    return [summarize_folder(session, folder) for folder in folders]


def create_folder(session: Session, name: str) -> Folder:
    """Create an empty folder.

    :param session: Open database session.
    :param name: Name of the folder, already stripped of outer spaces.
    :return: The new folder (flushed, so it has an id).
    :raises FolderNameTakenError: If another folder has the same name.
    """
    _check_name_free(session, name)
    folder = Folder(name=name)
    session.add(folder)
    session.flush()
    return folder


def rename_folder(session: Session, folder_id: int, name: str) -> Folder:
    """Give a folder a new name.

    :param session: Open database session.
    :param folder_id: Id of the folder.
    :param name: New name, already stripped of outer spaces.
    :return: The renamed folder.
    :raises LookupError: If the folder does not exist.
    :raises FolderNameTakenError: If another folder has the same name.
    """
    folder = _get_folder(session, folder_id)
    _check_name_free(session, name, folder_id)
    folder.name = name
    return folder


def delete_folder(session: Session, folder_id: int) -> None:
    """Delete a folder; its items and sources stay in the feed.

    The links are deleted explicitly, because SQLite does not enforce ``ON DELETE CASCADE``
    unless foreign keys are switched on for the connection.

    :param session: Open database session.
    :param folder_id: Id of the folder.
    :raises LookupError: If the folder does not exist.
    """
    folder = _get_folder(session, folder_id)
    session.execute(delete(FolderItem).where(FolderItem.folder_id == folder_id))
    session.execute(delete(FolderSource).where(FolderSource.folder_id == folder_id))
    session.delete(folder)


def add_item_to_folder(session: Session, folder_id: int, item_id: int) -> None:
    """Put an item into a folder; an item already there is left as it is.

    :param session: Open database session.
    :param folder_id: Id of the folder.
    :param item_id: Id of the feed item.
    :raises LookupError: If the folder or the item does not exist.
    """
    _get_folder(session, folder_id)
    if session.get(FeedItem, item_id) is None:
        raise LookupError(f"Feed item {item_id} not found")
    if session.get(FolderItem, (folder_id, item_id)) is None:
        session.add(FolderItem(folder_id=folder_id, item_id=item_id))
        session.flush()


def remove_item_from_folder(session: Session, folder_id: int, item_id: int) -> None:
    """Take an item out of a folder; an item not in the folder is ignored.

    :param session: Open database session.
    :param folder_id: Id of the folder.
    :param item_id: Id of the feed item.
    :raises LookupError: If the folder does not exist.
    """
    _get_folder(session, folder_id)
    session.execute(
        delete(FolderItem).where(
            FolderItem.folder_id == folder_id, FolderItem.item_id == item_id
        )
    )


def add_source_to_folder(session: Session, folder_id: int, source_id: int) -> None:
    """Put a whole source into a folder; a source already there is left as it is.

    :param session: Open database session.
    :param folder_id: Id of the folder.
    :param source_id: Id of the source.
    :raises LookupError: If the folder or the source does not exist.
    """
    _get_folder(session, folder_id)
    if session.get(Source, source_id) is None:
        raise LookupError(f"Source {source_id} not found")
    if session.get(FolderSource, (folder_id, source_id)) is None:
        session.add(FolderSource(folder_id=folder_id, source_id=source_id))
        session.flush()


def remove_source_from_folder(session: Session, folder_id: int, source_id: int) -> None:
    """Take a source out of a folder; posts put in one by one stay there.

    A source not in the folder is ignored.

    :param session: Open database session.
    :param folder_id: Id of the folder.
    :param source_id: Id of the source.
    :raises LookupError: If the folder does not exist.
    """
    _get_folder(session, folder_id)
    session.execute(
        delete(FolderSource).where(
            FolderSource.folder_id == folder_id, FolderSource.source_id == source_id
        )
    )


def folder_ids_by_item(session: Session, item_ids: Iterable[int]) -> dict[int, list[int]]:
    """Find the folders several items were put in one by one.

    :param session: Open database session.
    :param item_ids: Ids of the feed items.
    :return: Map from item id to the sorted ids of its folders; items in no folder are absent.
    """
    ids = list(item_ids)
    result: dict[int, list[int]] = defaultdict(list)
    if not ids:
        return result
    statement = (
        select(FolderItem.item_id, FolderItem.folder_id)
        .where(FolderItem.item_id.in_(ids))
        .order_by(FolderItem.folder_id)
    )
    for item_id, folder_id in session.execute(statement):
        result[item_id].append(folder_id)
    return result


def folder_ids_by_source(session: Session) -> dict[int, list[int]]:
    """Find the folders of every source that is in a folder.

    :param session: Open database session.
    :return: Map from source id to the sorted ids of its folders.
    """
    result: dict[int, list[int]] = defaultdict(list)
    statement = select(FolderSource.source_id, FolderSource.folder_id).order_by(
        FolderSource.folder_id
    )
    for source_id, folder_id in session.execute(statement):
        result[source_id].append(folder_id)
    return result
