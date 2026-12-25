"""ORM models: sources, feed items and the reader's state of each item."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from alpheus import config
from alpheus.db.types import UtcDateTime, utc_now


class Base(DeclarativeBase):
    """Declarative base of all ORM models."""


def _json_type() -> JSON:
    """Return the JSON column type: JSONB on PostgreSQL, plain JSON elsewhere.

    :return: Column type for JSON payloads.
    """
    return JSON().with_variant(JSONB(), "postgresql")


class Source(Base):
    """A followed channel, community or page on one platform."""

    __tablename__ = "sources"
    __table_args__ = (
        UniqueConstraint("platform", "external_id", name="uq_sources_platform_external_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    platform: Mapped[str] = mapped_column(String(32))
    # Stable id of the source on its platform (for Telegram, the numeric channel id).
    external_id: Mapped[str] = mapped_column(String(255))
    # Public short name (Telegram username); it can change or be absent.
    handle: Mapped[str | None] = mapped_column(String(255))
    title: Mapped[str] = mapped_column(String(512))
    url: Mapped[str | None] = mapped_column(String(1024))
    # Only active sources are collected and shown in the common feed.
    is_active: Mapped[bool] = mapped_column(default=True)
    # Position of the collector in this source (for Telegram, the last seen message id).
    collect_cursor: Mapped[str | None] = mapped_column(String(255))
    last_collected_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)


class FeedItem(Base):
    """One normalized publication from a source."""

    __tablename__ = "feed_items"
    __table_args__ = (
        # Makes repeated collection safe: the same publication is never stored twice.
        UniqueConstraint("source_id", "external_id", name="uq_feed_items_source_external_id"),
        # Serves the feed order and its keyset pagination.
        Index("ix_feed_items_published_at_id", "published_at", "id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    source_id: Mapped[int] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), index=True
    )
    external_id: Mapped[str] = mapped_column(String(255))
    author: Mapped[str | None] = mapped_column(String(512))
    text: Mapped[str] = mapped_column(Text, default="")
    url: Mapped[str] = mapped_column(String(1024))
    content_type: Mapped[str] = mapped_column(
        String(32), default=config.CONTENT_TYPE_POST, index=True
    )
    published_at: Mapped[datetime] = mapped_column(UtcDateTime())
    collected_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)
    # List of ``{"type": ...}`` entries; the files themselves are not downloaded.
    attachments: Mapped[list[dict[str, Any]]] = mapped_column(_json_type(), default=list)
    # Original payload from the platform, kept so items can be reprocessed later.
    raw: Mapped[dict[str, Any] | None] = mapped_column(_json_type())


class FeedItemState(Base):
    """The reader's state of one feed item; a missing row means unread and not saved."""

    __tablename__ = "feed_item_state"

    item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE"), primary_key=True
    )
    is_read: Mapped[bool] = mapped_column(default=False)
    is_saved: Mapped[bool] = mapped_column(default=False)
    read_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    saved_at: Mapped[datetime | None] = mapped_column(UtcDateTime())


class AdFlag(Base):
    """Ad status of one feed item: the rule that matched and the reader's own verdict.

    An item without a row is not an ad. The reader's verdict wins over the rule.
    """

    __tablename__ = "ad_flags"

    item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE"), primary_key=True
    )
    # Name of the rule that marked the item (see config.AD_RULES); None if none matched.
    rule: Mapped[str | None] = mapped_column(String(64))
    # The reader's verdict: True = an ad, False = not an ad, None = follow the rule.
    user_verdict: Mapped[bool | None] = mapped_column()
    updated_at: Mapped[datetime] = mapped_column(
        UtcDateTime(), default=utc_now, onupdate=utc_now
    )


class Folder(Base):
    """A folder the reader made to group feed items and whole sources.

    One item or source can be in several folders.
    """

    __tablename__ = "folders"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(config.FOLDER_NAME_MAX_LENGTH), unique=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)


class FolderItem(Base):
    """Link between a folder and a feed item in it."""

    __tablename__ = "folder_items"
    __table_args__ = (Index("ix_folder_items_item_id", "item_id"),)

    folder_id: Mapped[int] = mapped_column(
        ForeignKey("folders.id", ondelete="CASCADE"), primary_key=True
    )
    item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE"), primary_key=True
    )
    added_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)


class FolderSource(Base):
    """Link between a folder and a whole source: every post of the source is in the folder.

    Unlike :class:`FolderItem`, this link does not keep the posts from a future cleanup.
    """

    __tablename__ = "folder_sources"
    __table_args__ = (Index("ix_folder_sources_source_id", "source_id"),)

    folder_id: Mapped[int] = mapped_column(
        ForeignKey("folders.id", ondelete="CASCADE"), primary_key=True
    )
    source_id: Mapped[int] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), primary_key=True
    )
    added_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)


class ItemEmbedding(Base):
    """Vector of one feed item from the embeddings API, used to group items into events."""

    __tablename__ = "item_embeddings"

    item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE"), primary_key=True
    )
    # Model and text version (config.EVENTS_EMBEDDING_VERSION); another key means "stale".
    model_key: Mapped[str] = mapped_column(String(128))
    # Unit-length float32 vector as raw bytes.
    vector: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)


class Event(Base):
    """Posts of several sources about one event, shown as one card when the reader asks."""

    __tablename__ = "events"
    # A rebuild deletes the events whose posts changed; without AUTOINCREMENT SQLite would
    # give their ids to new events, and a page holding an old id would reach a different event.
    __table_args__ = {"sqlite_autoincrement": True}

    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(Text)
    first_published_at: Mapped[datetime] = mapped_column(UtcDateTime())
    last_published_at: Mapped[datetime] = mapped_column(UtcDateTime(), index=True)
    item_count: Mapped[int] = mapped_column()
    source_count: Mapped[int] = mapped_column()
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)


class EventItem(Base):
    """Link between an event and a feed item; an item is in at most one event."""

    __tablename__ = "event_items"
    __table_args__ = (Index("ix_event_items_event_id", "event_id"),)

    item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE"), primary_key=True
    )
    event_id: Mapped[int] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))


class CollectorStatus(Base):
    """Result of the latest runs of one part of the collector (a platform or the events)."""

    __tablename__ = "collector_status"

    # config.PLATFORM_TELEGRAM, config.PLATFORM_VK or config.STATUS_EVENTS.
    name: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_success_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    last_failure_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    last_error: Mapped[str | None] = mapped_column(Text)
    # Pause between runs; the API uses it to tell a stopped collector from a waiting one.
    interval_seconds: Mapped[int] = mapped_column()


class ItemSearchText(Base):
    """Search form of a feed item's text: lowercase text and the lemmas of its words."""

    __tablename__ = "item_search"

    item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE"), primary_key=True
    )
    # Lowercase text, "ё" written as "е", spaces collapsed.
    plain: Mapped[str] = mapped_column(Text)
    # Lemmas separated by single spaces, with a space at both ends: " налог платить ".
    lemmas: Mapped[str] = mapped_column(Text)


class EventExcludedItem(Base):
    """A post the reader took out of its event: it never joins an event again."""

    __tablename__ = "event_excluded_items"

    item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)


class EventLink(Base):
    """A post the reader added to an event: it joins the event of the anchor post.

    The anchor is a post of the chosen event, because an event gets a new id when a
    rebuild changes its posts.
    """

    __tablename__ = "event_links"

    item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE"), primary_key=True
    )
    anchor_item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE")
    )
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)


class OlderPostsRequest(Base):
    """The reader's latest request to load older posts of one source, and its result.

    One row per source: a new request replaces the old one. SQLite does not enforce the
    cascade; the only source the application deletes is a channel added by link that
    turns out to be known already, and it has no posts, so it has no request either.
    """

    __tablename__ = "older_posts_requests"

    source_id: Mapped[int] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(config.OLDER_STATUS_MAX_LENGTH))
    requested_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    added_count: Mapped[int | None] = mapped_column()
    error: Mapped[str | None] = mapped_column(Text)


class MutedWord(Base):
    """A word or phrase the reader muted: posts with it are hidden like ads."""

    __tablename__ = "muted_words"

    id: Mapped[int] = mapped_column(primary_key=True)
    # As the reader typed it.
    phrase: Mapped[str] = mapped_column(String(config.MUTED_PHRASE_MAX_LENGTH))
    # Lemmas of the phrase in word order, with a space at both ends (" на право реклама "),
    # matched against ItemSearchText.lemmas, so every form of the words is muted.
    lemmas: Mapped[str] = mapped_column(String(config.MUTED_PHRASE_MAX_LENGTH * 4), unique=True)
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)


class MutedItem(Base):
    """A post that contains a muted phrase.

    Kept up to date when a phrase is added or removed and when posts are indexed, so the
    feed and the counts check a list of ids instead of matching every text each time.
    SQLite does not enforce the cascades: code that deletes words or posts deletes these
    rows itself.
    """

    __tablename__ = "muted_items"

    item_id: Mapped[int] = mapped_column(
        ForeignKey("feed_items.id", ondelete="CASCADE"), primary_key=True
    )
    word_id: Mapped[int] = mapped_column(
        ForeignKey("muted_words.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class EventsOffSource(Base):
    """A source the reader keeps out of events: its posts are never grouped."""

    __tablename__ = "events_off_sources"

    source_id: Mapped[int] = mapped_column(
        ForeignKey("sources.id", ondelete="CASCADE"), primary_key=True
    )
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utc_now)
