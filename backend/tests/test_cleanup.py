"""Tests of the cleanup of old posts and of switched-off sources left without posts."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.db.models import (
    Event,
    EventItem,
    FeedItem,
    FeedItemState,
    Folder,
    FolderItem,
    FolderSource,
    ItemSearchText,
    OlderPostsRequest,
    Source,
)
from alpheus.exceptions import ConfigError
from alpheus.maintenance.cleanup import clean_up
from alpheus.settings import load_settings
from alpheus.vk.images import vk_image_path

NOW = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
KEEP_DAYS = 30
OLD = NOW - timedelta(days=KEEP_DAYS + 1)
RECENT = NOW - timedelta(days=1)


def _source(
    session: Session, title: str, *, platform: str = config.PLATFORM_TELEGRAM, **fields
) -> Source:
    """Store a source.

    :param session: Open database session.
    :param title: Title, also used as its platform id.
    :param platform: Platform of the source.
    :param fields: Other columns; ``created_at`` is ``OLD`` unless given.
    :return: The source.
    """
    fields.setdefault("created_at", OLD)
    source = Source(platform=platform, external_id=title, title=title, **fields)
    session.add(source)
    session.flush()
    return source


def _post(
    session: Session, source: Source, number: int, collected_at: datetime, **fields
) -> FeedItem:
    """Store a post with a search row.

    :param session: Open database session.
    :param source: Its source.
    :param number: Platform id of the post.
    :param collected_at: When it was collected.
    :param fields: Other columns.
    :return: The post.
    """
    item = FeedItem(
        source_id=source.id,
        external_id=str(number),
        url=f"https://example.org/{number}",
        published_at=collected_at,
        collected_at=collected_at,
        **fields,
    )
    session.add(item)
    session.flush()
    session.add(ItemSearchText(item_id=item.id, plain="text", lemmas=" text "))
    return item


def _count(session_factory: sessionmaker[Session], model: type) -> int:
    """Count the rows of a table.

    :param session_factory: Session factory of the test database.
    :param model: Model of the table.
    :return: Number of rows.
    """
    with session_factory() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_old_posts_go_and_kept_posts_stay(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Delete old posts with their rows and previews; keep recent, saved and filed posts.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary folder used as the media folder.
    """
    preview = tmp_path / "telegram" / "chan" / "1.jpg"
    preview.parent.mkdir(parents=True)
    preview.write_bytes(b"jpg")
    vk_folder = tmp_path / config.VK_MEDIA_SUBDIR
    vk_folder.mkdir()
    with session_factory() as session:
        channel = _source(session, "chan")
        old = _post(
            session,
            channel,
            1,
            OLD,
            attachments=[{"type": "photo", "preview": "telegram/chan/1.jpg"}],
        )
        recent = _post(session, channel, 2, RECENT)
        saved = _post(session, channel, 3, OLD)
        filed = _post(session, channel, 4, OLD)
        folder = Folder(name="Keep")
        session.add(folder)
        session.flush()
        session.add_all(
            [
                FeedItemState(item_id=old.id, is_read=True),
                FeedItemState(item_id=saved.id, is_saved=True),
                FolderItem(folder_id=folder.id, item_id=filed.id),
            ]
        )
        event = Event(
            title="Old event",
            first_published_at=OLD,
            last_published_at=OLD,
            item_count=1,
            source_count=1,
        )
        session.add(event)
        session.flush()
        session.add(EventItem(event_id=event.id, item_id=old.id))
        session.commit()
        kept_ids = {recent.id, saved.id, filed.id}
    # Cached VK pictures are named "<post id>_<number>.jpg".
    old_vk = vk_folder / f"{old.id}_0{config.VK_IMAGE_SUFFIX}"
    kept_vk = vk_folder / f"{recent.id}_0{config.VK_IMAGE_SUFFIX}"
    old_vk.write_bytes(b"jpg")
    kept_vk.write_bytes(b"jpg")
    old_large = vk_image_path(tmp_path, old.id, 0, large=True)
    kept_large = vk_image_path(tmp_path, recent.id, 0, large=True)
    old_large.write_bytes(b"jpg")
    kept_large.write_bytes(b"jpg")

    result = clean_up(session_factory, KEEP_DAYS, tmp_path, now=NOW)

    assert (result.posts, result.previews, result.sources) == (1, 3, [])
    assert not preview.exists()
    assert not old_vk.exists()
    assert not old_large.exists()
    assert kept_vk.exists()
    assert kept_large.exists()
    with session_factory() as session:
        assert set(session.scalars(select(FeedItem.id))) == kept_ids
        assert set(session.scalars(select(ItemSearchText.item_id))) == kept_ids
        assert set(session.scalars(select(FeedItemState.item_id))) == {saved.id}
    assert _count(session_factory, EventItem) == 0
    assert _count(session_factory, Event) == 0


def test_events_that_keep_saved_posts_are_fixed(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Delete an event left with one source; recount an event that still has two.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary folder used as the media folder.
    """
    with session_factory() as session:
        first, second, third = (_source(session, title) for title in ("a", "b", "c"))
        lone_saved = _post(session, first, 1, OLD)
        gone = _post(session, second, 2, OLD)
        kept = [_post(session, first, 3, OLD), _post(session, second, 4, RECENT)]
        gone_too = _post(session, third, 5, OLD)
        session.add_all(
            FeedItemState(item_id=item.id, is_saved=True) for item in (lone_saved, kept[0])
        )
        events = []
        for members in ([lone_saved, gone], [*kept, gone_too]):
            event = Event(
                title="Event",
                first_published_at=OLD,
                last_published_at=OLD,
                item_count=len(members),
                source_count=len(members),
            )
            session.add(event)
            session.flush()
            session.add_all(EventItem(event_id=event.id, item_id=item.id) for item in members)
            events.append(event.id)
        session.commit()

    clean_up(session_factory, KEEP_DAYS, tmp_path, now=NOW)

    with session_factory() as session:
        assert session.get(Event, events[0]) is None
        assert session.scalar(select(EventItem).where(EventItem.item_id == lone_saved.id)) is None
        rest = session.get(Event, events[1])
        assert (rest.item_count, rest.source_count) == (2, 2)


def test_dry_run_changes_nothing(session_factory: sessionmaker[Session], tmp_path: Path) -> None:
    """Count what would go and keep everything.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary folder used as the media folder.
    """
    with session_factory() as session:
        channel = _source(session, "chan", is_active=False)
        _post(session, channel, 1, OLD)
        session.commit()

    result = clean_up(session_factory, KEEP_DAYS, tmp_path, now=NOW, dry_run=True)

    assert (result.posts, result.sources) == (1, ["chan"])
    assert _count(session_factory, FeedItem) == 1
    assert _count(session_factory, Source) == 1


def test_only_switched_off_sources_without_posts_go(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Delete a switched-off source left empty, with its folder and request rows.

    A switched-on empty source and a switched-off source with a saved post stay.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary folder used as the media folder.
    """
    with session_factory() as session:
        gone = _source(session, "gone", is_active=False)
        _post(session, gone, 1, OLD)
        quiet = _source(session, "quiet")
        _post(session, quiet, 1, OLD)
        kept = _source(session, "kept", is_active=False)
        saved = _post(session, kept, 1, OLD)
        session.add(FeedItemState(item_id=saved.id, is_saved=True))
        folder = Folder(name="Folder")
        session.add(folder)
        session.flush()
        session.add_all(
            [
                FolderSource(folder_id=folder.id, source_id=gone.id),
                OlderPostsRequest(source_id=gone.id, status=config.OLDER_STATUS_DONE),
            ]
        )
        session.commit()

    result = clean_up(session_factory, KEEP_DAYS, tmp_path, now=NOW)

    assert result.sources == ["gone"]
    with session_factory() as session:
        assert set(session.scalars(select(Source.title))) == {"quiet", "kept"}
    assert _count(session_factory, FolderSource) == 0
    assert _count(session_factory, OlderPostsRequest) == 0


def test_new_never_collected_switched_off_source_stays(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Keep a switched-off source added recently and never collected; delete the others.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary folder used as the media folder.
    """
    with session_factory() as session:
        _source(session, "new", is_active=False, created_at=RECENT)
        _source(session, "old", is_active=False)
        _source(session, "collected", is_active=False, created_at=RECENT, last_collected_at=RECENT)
        session.commit()

    result = clean_up(session_factory, KEEP_DAYS, tmp_path, now=NOW)

    assert sorted(result.sources) == ["collected", "old"]
    with session_factory() as session:
        assert list(session.scalars(select(Source.title))) == ["new"]


def test_site_feeds_skip_deleted_entries(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Move a feed's start date to the cutoff, so deleted entries are not taken again.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary folder used as the media folder.
    """
    early = NOW - timedelta(days=200)
    late = NOW - timedelta(days=2)
    with session_factory() as session:
        _source(session, "early", platform=config.PLATFORM_RSS, collect_cursor=early.isoformat())
        _source(session, "late", platform=config.PLATFORM_RSS, collect_cursor=late.isoformat())
        session.commit()

    clean_up(session_factory, KEEP_DAYS, tmp_path, now=NOW)

    with session_factory() as session:
        rows = session.execute(select(Source.title, Source.collect_cursor))
        cursors = {title: cursor for title, cursor in rows}
    assert cursors["early"] == (NOW - timedelta(days=KEEP_DAYS)).isoformat()
    assert cursors["late"] == late.isoformat()


def test_preview_outside_the_media_folder_is_left(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Leave a file that a stored path points to outside the media folder.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary folder; the media folder is inside it.
    """
    outside = tmp_path / "secret.txt"
    outside.write_text("keep")
    media = tmp_path / "media"
    media.mkdir()
    with session_factory() as session:
        channel = _source(session, "chan")
        _post(session, channel, 1, OLD, attachments=[{"preview": "../secret.txt"}])
        session.commit()

    result = clean_up(session_factory, KEEP_DAYS, media, now=NOW)

    assert result.posts == 1
    assert result.previews == 0
    assert outside.exists()


def test_keep_days_setting() -> None:
    """Read the number of days; refuse a value below the minimum."""
    base = {config.ENV_DATABASE_URL: "sqlite://"}
    assert load_settings(base).keep_days is None
    assert load_settings({**base, config.ENV_KEEP_DAYS: "90"}).keep_days == 90
    with pytest.raises(ConfigError, match="at least"):
        load_settings({**base, config.ENV_KEEP_DAYS: "3"})
