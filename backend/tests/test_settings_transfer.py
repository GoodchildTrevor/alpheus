"""Tests of the settings export and import used to move to a new database."""

from __future__ import annotations

import base64
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from alpheus import config
from alpheus.db.engine import create_session_factory, init_db
from alpheus.db.models import (
    EventsOffSource,
    FeedItem,
    FeedItemState,
    Folder,
    FolderItem,
    FolderSource,
    MutedWord,
    Source,
)
from alpheus.exceptions import SettingsTransferError
from alpheus.maintenance.transfer import (
    export_settings,
    import_settings,
    read_settings_file,
    write_settings_file,
)

PUBLISHED = datetime(2026, 11, 1, 9, 0, tzinfo=UTC)
SAVED_AT = datetime(2026, 11, 2, 10, 0, tzinfo=UTC)
PREVIEW_PATH = f"{config.TELEGRAM_MEDIA_SUBDIR}/100/5.jpg"
PREVIEW_BYTES = b"\xff\xd8 fake jpeg"


@pytest.fixture()
def target_factory() -> Iterator[sessionmaker[Session]]:
    """Provide a second, empty in-memory database: the one the settings move to.

    :return: Iterator that yields its session factory.
    """
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    init_db(engine)
    yield create_session_factory(engine)
    engine.dispose()


def _source(session: Session, external_id: str, **fields) -> Source:
    """Store a source.

    :param session: Open database session.
    :param external_id: Platform id, also used as the title.
    :param fields: Other columns.
    :return: The source.
    """
    fields.setdefault("platform", config.PLATFORM_TELEGRAM)
    source = Source(external_id=external_id, title=external_id, **fields)
    session.add(source)
    session.flush()
    return source


def _post(session: Session, source: Source, external_id: str, **fields) -> FeedItem:
    """Store a post.

    :param session: Open database session.
    :param source: Its source.
    :param external_id: Platform id of the post.
    :param fields: Other columns.
    :return: The post.
    """
    item = FeedItem(
        source_id=source.id,
        external_id=external_id,
        text=f"post {external_id}",
        url=f"https://example.org/{external_id}",
        published_at=PUBLISHED,
        **fields,
    )
    session.add(item)
    session.flush()
    return item


def _fill(session_factory: sessionmaker[Session], media_dir: Path) -> None:
    """Build the old database: what is exported and what must stay behind.

    :param session_factory: Factory of the old database.
    :param media_dir: Its media folder; one preview is written there.
    """
    with session_factory() as session:
        news = _source(session, "100", handle="news", collect_cursor="900")
        blog = _source(session, "https://blog.example/feed", platform=config.PLATFORM_RSS)
        _source(session, "300", is_active=False)
        archive = _source(session, "400", is_active=False)
        folder = Folder(name="Новости")
        session.add(folder)
        session.flush()
        session.add(FolderSource(folder_id=folder.id, source_id=news.id))
        session.add(EventsOffSource(source_id=news.id))
        session.add(MutedWord(phrase="реклама", lemmas="реклама"))

        saved = _post(session, news, "5", attachments=[{"type": "photo", "preview": PREVIEW_PATH}])
        session.add(FeedItemState(item_id=saved.id, is_read=True, is_saved=True, saved_at=SAVED_AT))
        filed = _post(session, blog, "entry-1")
        session.add(FolderItem(folder_id=folder.id, item_id=filed.id, added_at=SAVED_AT))
        old_saved = _post(session, archive, "7")
        session.add(FeedItemState(item_id=old_saved.id, is_saved=True, saved_at=SAVED_AT))
        _post(session, news, "6")  # An ordinary post: not exported.
        session.commit()
    preview = media_dir / PREVIEW_PATH
    preview.parent.mkdir(parents=True)
    preview.write_bytes(PREVIEW_BYTES)


def _move(
    session_factory: sessionmaker[Session], target_factory: sessionmaker[Session], tmp_path: Path
):
    """Export from the old database through a file and import into the new one.

    :param session_factory: Factory of the old database.
    :param target_factory: Factory of the new database.
    :param tmp_path: Folder of the test.
    :return: Result of the import.
    """
    file = tmp_path / "settings.json"
    write_settings_file(export_settings(session_factory, tmp_path / "old_media"), file)
    return import_settings(target_factory, read_settings_file(file), tmp_path / "new_media")


def test_settings_move_to_an_empty_database(
    session_factory: sessionmaker[Session], target_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Carry sources, folders, muted words, saved and filed posts with previews; nothing else.

    :param session_factory: Session factory of the old database.
    :param target_factory: Session factory of the new database.
    :param tmp_path: Folder for the file and both media folders.
    """
    _fill(session_factory, tmp_path / "old_media")

    result = _move(session_factory, target_factory, tmp_path)

    assert (result.sources, result.folders, result.folder_sources) == (3, 1, 1)
    assert (result.muted, result.events_off, result.posts, result.previews) == (1, 1, 3, 1)
    with target_factory() as session:
        sources = {s.external_id: s for s in session.scalars(select(Source))}
        # The switched-off source without kept posts stays behind; the one with a saved
        # post comes along. Collection positions start empty.
        assert sorted(sources) == ["100", "400", "https://blog.example/feed"]
        assert all(s.collect_cursor is None for s in sources.values())
        news = sources["100"]
        assert session.get(EventsOffSource, news.id) is not None
        folder = session.scalar(select(Folder))
        assert folder.name == "Новости"
        assert session.get(FolderSource, (folder.id, news.id)) is not None
        assert list(session.scalars(select(MutedWord.phrase))) == ["реклама"]

        posts = {p.external_id: p for p in session.scalars(select(FeedItem))}
        assert sorted(posts) == ["5", "7", "entry-1"]
        state = session.get(FeedItemState, posts["5"].id)
        assert (state.is_read, state.is_saved, state.saved_at) == (True, True, SAVED_AT)
        assert session.get(FolderItem, (folder.id, posts["entry-1"].id)) is not None
    assert (tmp_path / "new_media" / PREVIEW_PATH).read_bytes() == PREVIEW_BYTES


def test_second_import_adds_nothing(
    session_factory: sessionmaker[Session], target_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Running the import again changes nothing.

    :param session_factory: Session factory of the old database.
    :param target_factory: Session factory of the new database.
    :param tmp_path: Folder for the file and both media folders.
    """
    _fill(session_factory, tmp_path / "old_media")
    _move(session_factory, target_factory, tmp_path)

    again = _move(session_factory, target_factory, tmp_path)

    assert (again.sources, again.folders, again.folder_sources, again.muted) == (0, 0, 0, 0)
    assert (again.events_off, again.posts, again.previews) == (0, 0, 0)


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("not json", "Cannot read"),
        ('{"format": "other", "version": 1}', "not an Alpheus settings file"),
        (f'{{"format": "{config.TRANSFER_FORMAT}", "version": 99}}', "format version 99"),
    ],
)
def test_read_rejects_foreign_files(tmp_path: Path, content: str, message: str) -> None:
    """Refuse a file that is not JSON, not ours, or from a newer version.

    :param tmp_path: Folder for the file.
    :param content: File contents.
    :param message: Expected part of the error.
    """
    file = tmp_path / "settings.json"
    file.write_text(content, encoding="utf-8")
    with pytest.raises(SettingsTransferError, match=message):
        read_settings_file(file)


def test_import_refuses_a_preview_outside_the_media_folder(
    target_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Never write a file outside the preview folder, whatever the file says.

    :param target_factory: Session factory of the new database.
    :param tmp_path: Folder of the test.
    """
    data = {
        "format": config.TRANSFER_FORMAT,
        "version": config.TRANSFER_FORMAT_VERSION,
        "sources": [{"platform": "telegram", "external_id": "100", "title": "News"}],
        "posts": [
            {
                "source": ["telegram", "100"],
                "external_id": "5",
                "url": "https://t.me/news/5",
                "published_at": PUBLISHED.isoformat(),
                "previews": {"../../evil.txt": base64.b64encode(b"x").decode()},
            }
        ],
    }

    with pytest.raises(SettingsTransferError, match="outside the media folder"):
        import_settings(target_factory, data, tmp_path / "media")
    assert not (tmp_path / "evil.txt").exists()


def test_second_import_keeps_marks_set_in_the_new_database(
    session_factory: sessionmaker[Session], target_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """The file sets marks but never clears a mark set after the first import.

    :param session_factory: Session factory of the old database.
    :param target_factory: Session factory of the new database.
    :param tmp_path: Folder for the file and both media folders.
    """
    _fill(session_factory, tmp_path / "old_media")
    _move(session_factory, target_factory, tmp_path)
    with target_factory() as session:
        item_id = session.scalar(select(FeedItem.id).where(FeedItem.external_id == "entry-1"))
        state = session.get(FeedItemState, item_id)
        state.is_read, state.is_saved = True, True
        session.commit()

    _move(session_factory, target_factory, tmp_path)

    with target_factory() as session:
        state = session.get(FeedItemState, item_id)
        assert (state.is_read, state.is_saved) == (True, True)


def test_export_reads_no_preview_outside_the_preview_folder(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """A preview path from an imported file must not pull another file into an export.

    :param session_factory: Session factory of the old database.
    :param tmp_path: Folder of the test.
    """
    media = tmp_path / "media"
    media.mkdir()
    (tmp_path / "telegram.session").write_bytes(b"secret login")
    with session_factory() as session:
        source = _source(session, "100")
        saved = _post(session, source, "5", attachments=[{"preview": "../telegram.session"}])
        session.add(FeedItemState(item_id=saved.id, is_saved=True))
        session.commit()

    data = export_settings(session_factory, media)

    assert data["posts"][0]["previews"] == {}
