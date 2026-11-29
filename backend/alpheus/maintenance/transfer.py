"""Export and import of the reader's settings, for a move to a new database.

The file holds what the reader set up by hand: switched-on sources, folders and their
channels, muted words, sources with events switched off, and saved or hand-filed posts with
their Telegram previews. Read marks, collection positions and ordinary posts are left out:
the new database collects fresh posts.

Import only adds what is missing, so running it twice changes nothing. Sources are matched
by platform and external id, folders by name, posts by source and external id.
"""

from __future__ import annotations

import base64
import binascii
import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, sessionmaker

from alpheus import config
from alpheus.collection.ingest import NormalizedItem, store_items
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
from alpheus.db.types import utc_now
from alpheus.exceptions import SettingsTransferError
from alpheus.feed.item_state import set_item_state
from alpheus.feed.muting import MutedWordError, add_muted

logger = logging.getLogger(__name__)

# A source in the file: [platform, external id].
SourceKey = tuple[str, str]


@dataclass
class ImportResult:
    """What an import added; things that were there already are not counted."""

    sources: int = 0
    folders: int = 0
    folder_sources: int = 0
    muted: int = 0
    events_off: int = 0
    posts: int = 0
    previews: int = 0
    skipped: list[str] = field(default_factory=list)


def _iso(value: datetime | None) -> str | None:
    """Write a date for the file.

    :param value: Date or ``None``.
    :return: ISO text with the time zone, or ``None``.
    """
    return value.isoformat() if value is not None else None


def _date(value: str | None) -> datetime | None:
    """Read a date from the file; a date without a zone counts as UTC.

    :param value: ISO text or ``None``.
    :return: The date, or ``None``.
    """
    if not value:
        return None
    parsed = datetime.fromisoformat(value)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _kept_item_ids(session: Session) -> list[int]:
    """List the posts the reader saved or filed in a folder by hand.

    :param session: Open database session.
    :return: Their ids, oldest first.
    """
    saved = select(FeedItemState.item_id).where(FeedItemState.is_saved.is_(True))
    filed = select(FolderItem.item_id)
    return list(
        session.scalars(
            select(FeedItem.id)
            .where(or_(FeedItem.id.in_(saved), FeedItem.id.in_(filed)))
            .order_by(FeedItem.id)
        )
    )


def _read_previews(item: FeedItem, media_dir: Path | None) -> dict[str, str]:
    """Read the downloaded Telegram previews of one post.

    :param item: The post.
    :param media_dir: Media folder; ``None`` leaves the previews out.
    :return: Base64 file contents by path relative to the media folder; missing files are
        left out.
    """
    if media_dir is None:
        return {}
    base = (media_dir / config.TELEGRAM_MEDIA_SUBDIR).resolve()
    previews = {}
    for attachment in item.attachments or []:
        path = attachment.get("preview") if isinstance(attachment, dict) else None
        if not isinstance(path, str):
            continue
        file = (media_dir / path).resolve()
        # Attachments can come from an imported file; a path outside the preview folder
        # (for example "../telegram.session") must never be read into an export.
        if file.is_relative_to(base) and file.is_file():
            previews[path] = base64.b64encode(file.read_bytes()).decode("ascii")
    return previews


def export_settings(
    session_factory: sessionmaker[Session], media_dir: Path | None
) -> dict[str, Any]:
    """Collect the reader's settings into one JSON-ready dictionary.

    :param session_factory: Factory of database sessions.
    :param media_dir: Media folder with the Telegram previews; ``None`` leaves them out.
    :return: The file contents.
    """
    with session_factory() as session:
        kept_ids = _kept_item_ids(session)
        kept_source_ids = set(
            session.scalars(select(FeedItem.source_id).where(FeedItem.id.in_(kept_ids)))
        )
        events_off = set(session.scalars(select(EventsOffSource.source_id)))
        sources = list(session.scalars(select(Source).order_by(Source.id)))
        # A switched-off source would arrive without posts, and the cleanup deletes such
        # sources; it is kept only when a saved or filed post belongs to it.
        exported = [s for s in sources if s.is_active or s.id in kept_source_ids]
        key_by_id: dict[int, list[str]] = {s.id: [s.platform, s.external_id] for s in exported}

        folder_names: dict[int, str] = {}
        folders = []
        for folder in session.scalars(select(Folder).order_by(Folder.id)):
            folder_names[folder.id] = folder.name
            source_ids = session.scalars(
                select(FolderSource.source_id)
                .where(FolderSource.folder_id == folder.id)
                .order_by(FolderSource.added_at)
            )
            folders.append(
                {
                    "name": folder.name,
                    "sources": [key_by_id[sid] for sid in source_ids if sid in key_by_id],
                }
            )

        posts = []
        for item_id in kept_ids:
            item = session.get(FeedItem, item_id)
            state = session.get(FeedItemState, item_id)
            filed = session.execute(
                select(FolderItem.folder_id, FolderItem.added_at).where(
                    FolderItem.item_id == item_id
                )
            ).all()
            posts.append(
                {
                    "source": key_by_id[item.source_id],
                    "external_id": item.external_id,
                    "author": item.author,
                    "text": item.text,
                    "url": item.url,
                    "content_type": item.content_type,
                    "published_at": _iso(item.published_at),
                    "attachments": item.attachments or [],
                    "raw": item.raw,
                    "is_read": bool(state and state.is_read),
                    "is_saved": bool(state and state.is_saved),
                    "saved_at": _iso(state.saved_at if state else None),
                    "folders": [
                        {"name": folder_names[folder_id], "added_at": _iso(added_at)}
                        for folder_id, added_at in filed
                    ],
                    "previews": _read_previews(item, media_dir),
                }
            )

        return {
            "format": config.TRANSFER_FORMAT,
            "version": config.TRANSFER_FORMAT_VERSION,
            "exported_at": _iso(utc_now()),
            "sources": [
                {
                    "platform": s.platform,
                    "external_id": s.external_id,
                    "handle": s.handle,
                    "title": s.title,
                    "url": s.url,
                    "is_active": s.is_active,
                    "events_off": s.id in events_off,
                }
                for s in exported
            ],
            "folders": folders,
            "muted": list(session.scalars(select(MutedWord.phrase).order_by(MutedWord.id))),
            "posts": posts,
        }


def write_settings_file(data: dict[str, Any], path: Path) -> None:
    """Write the exported settings as UTF-8 JSON.

    :param data: Result of :func:`export_settings`.
    :param path: File to write; an existing file is replaced.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")


def read_settings_file(path: Path) -> dict[str, Any]:
    """Read and check a settings file.

    :param path: File written by :func:`write_settings_file`.
    :return: Its contents.
    :raises SettingsTransferError: If the file cannot be read, is not JSON, is not an
        Alpheus settings file or comes from a newer version.
    """
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise SettingsTransferError(f"Cannot read {path}: {err}") from err
    if not isinstance(data, dict) or data.get("format") != config.TRANSFER_FORMAT:
        raise SettingsTransferError(f"{path} is not an Alpheus settings file")
    version = data.get("version")
    if not isinstance(version, int) or version > config.TRANSFER_FORMAT_VERSION:
        raise SettingsTransferError(
            f"{path} has format version {version}; this Alpheus reads up to "
            f"{config.TRANSFER_FORMAT_VERSION}"
        )
    return data


def _import_sources(
    session: Session, entries: list[dict[str, Any]], result: ImportResult
) -> dict[SourceKey, Source]:
    """Add the missing sources and their events-off marks.

    :param session: Open database session.
    :param entries: The ``sources`` list of the file.
    :param result: Counters to update.
    :return: Every source of the file by its key, new and old.
    """
    by_key: dict[SourceKey, Source] = {}
    for entry in entries:
        key = (entry["platform"], entry["external_id"])
        source = session.scalar(
            select(Source).where(Source.platform == key[0], Source.external_id == key[1])
        )
        if source is None:
            source = Source(
                platform=key[0],
                external_id=key[1],
                handle=entry.get("handle"),
                title=entry["title"],
                url=entry.get("url"),
                is_active=bool(entry.get("is_active", True)),
            )
            session.add(source)
            session.flush()
            result.sources += 1
        by_key[key] = source
        if entry.get("events_off") and session.get(EventsOffSource, source.id) is None:
            session.add(EventsOffSource(source_id=source.id))
            result.events_off += 1
    return by_key


def _folder_by_name(session: Session, name: str, result: ImportResult) -> Folder:
    """Find a folder by name, or create it.

    :param session: Open database session.
    :param name: Folder name.
    :param result: Counters to update.
    :return: The folder.
    """
    folder = session.scalar(select(Folder).where(Folder.name == name))
    if folder is None:
        folder = Folder(name=name)
        session.add(folder)
        session.flush()
        result.folders += 1
    return folder


def _import_folders(
    session: Session,
    entries: list[dict[str, Any]],
    sources: dict[SourceKey, Source],
    result: ImportResult,
) -> None:
    """Add the missing folders and the missing channels in them.

    :param session: Open database session.
    :param entries: The ``folders`` list of the file.
    :param sources: Sources by key.
    :param result: Counters to update.
    """
    for entry in entries:
        folder = _folder_by_name(session, entry["name"], result)
        for platform, external_id in entry.get("sources", []):
            source = sources.get((platform, external_id))
            if source is None or session.get(FolderSource, (folder.id, source.id)):
                continue
            session.add(FolderSource(folder_id=folder.id, source_id=source.id))
            result.folder_sources += 1


def _import_muted(session: Session, phrases: list[str], result: ImportResult) -> None:
    """Mute the phrases that are not muted yet.

    :param session: Open database session.
    :param phrases: The ``muted`` list of the file.
    :param result: Counters to update.
    """
    for phrase in phrases:
        try:
            add_muted(session, phrase)
        except MutedWordError:
            # Muted already (or no words left after cleaning): nothing to add.
            continue
        result.muted += 1


def _write_previews(previews: dict[str, str], media_dir: Path, result: ImportResult) -> None:
    """Write the previews of one post that are not on disk yet.

    :param previews: Base64 contents by path relative to the media folder.
    :param media_dir: Media folder.
    :param result: Counters to update.
    :raises SettingsTransferError: If a path points outside the Telegram preview folder or
        a content is not base64.
    """
    base = (media_dir / config.TELEGRAM_MEDIA_SUBDIR).resolve()
    for path, content in previews.items():
        file = (media_dir / path).resolve()
        # The file comes from outside; its paths must stay inside the preview folder.
        if not file.is_relative_to(base):
            raise SettingsTransferError(f"Preview path {path!r} is outside the media folder")
        if file.exists():
            continue
        try:
            data = base64.b64decode(content, validate=True)
        except (binascii.Error, ValueError) as err:
            raise SettingsTransferError(f"Preview {path!r} is damaged") from err
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
        result.previews += 1


def _import_posts(
    session: Session,
    entries: list[dict[str, Any]],
    sources: dict[SourceKey, Source],
    media_dir: Path | None,
    result: ImportResult,
) -> None:
    """Add the missing saved and filed posts with their marks and previews.

    :param session: Open database session.
    :param entries: The ``posts`` list of the file.
    :param sources: Sources by key.
    :param media_dir: Media folder for the previews; ``None`` leaves them out.
    :param result: Counters to update.
    """
    for entry in entries:
        source = sources.get(tuple(entry["source"]))
        if source is None:
            result.skipped.append(f"post {entry['external_id']}: its source is not in the file")
            continue
        item = NormalizedItem(
            external_id=entry["external_id"],
            text=entry.get("text") or "",
            url=entry["url"],
            published_at=_date(entry["published_at"]),
            author=entry.get("author"),
            content_type=entry.get("content_type") or config.CONTENT_TYPE_POST,
            attachments=entry.get("attachments") or [],
            raw=entry.get("raw"),
        )
        result.posts += store_items(session, source, [item])
        item_id = session.scalar(
            select(FeedItem.id).where(
                FeedItem.source_id == source.id, FeedItem.external_id == item.external_id
            )
        )
        # The file can set a mark but never clears one: a post read or saved in this
        # database after an earlier import keeps its mark (``None`` leaves it unchanged).
        state = set_item_state(
            session,
            item_id,
            is_read=True if entry.get("is_read") else None,
            is_saved=True if entry.get("is_saved") else None,
        )
        if state.is_saved and entry.get("saved_at"):
            state.saved_at = _date(entry["saved_at"])
        for filed in entry.get("folders", []):
            folder = _folder_by_name(session, filed["name"], result)
            if session.get(FolderItem, (folder.id, item_id)) is None:
                session.add(
                    FolderItem(
                        folder_id=folder.id,
                        item_id=item_id,
                        added_at=_date(filed.get("added_at")) or utc_now(),
                    )
                )
        if media_dir is not None:
            _write_previews(entry.get("previews") or {}, media_dir, result)


def import_settings(
    session_factory: sessionmaker[Session], data: dict[str, Any], media_dir: Path | None
) -> ImportResult:
    """Add the settings of a file to the database in one transaction.

    :param session_factory: Factory of database sessions.
    :param data: Result of :func:`read_settings_file`.
    :param media_dir: Media folder for the previews; ``None`` leaves them out.
    :return: What was added.
    :raises SettingsTransferError: If a preview in the file is unsafe or damaged.
    :raises KeyError: If a required field is missing in the file.
    """
    result = ImportResult()
    with session_factory() as session:
        sources = _import_sources(session, data.get("sources", []), result)
        _import_folders(session, data.get("folders", []), sources, result)
        _import_muted(session, data.get("muted", []), result)
        _import_posts(session, data.get("posts", []), sources, media_dir, result)
        session.commit()
    logger.info("Settings imported: %s", result)
    return result
