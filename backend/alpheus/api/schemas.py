"""Request and response models of the HTTP API."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from alpheus import config


class FeedView(StrEnum):
    """Feed views a client can ask for."""

    ALL = config.FEED_VIEW_ALL
    UNREAD = config.FEED_VIEW_UNREAD
    SAVED = config.FEED_VIEW_SAVED


class EventInfo(BaseModel):
    """The event a feed item belongs to, shown on the item's card in the grouped feed."""

    id: int
    title: str
    item_count: int
    source_count: int
    # Titles of the event's sources, newest post first.
    source_titles: list[str]
    # All posts of the event, newest first (also those the current filters hide).
    item_ids: list[int]


class FeedItemOut(BaseModel):
    """One feed item as the frontend shows it."""

    id: int
    source_id: int
    source_title: str
    platform: str
    author: str | None
    text: str
    url: str
    content_type: str
    published_at: datetime
    attachments: list[dict[str, Any]]
    is_read: bool
    is_saved: bool
    folder_ids: list[int] = Field(default_factory=list)
    is_ad: bool = False
    # Name of the ad rule that matched, if any (the reader's verdict can overrule it).
    ad_rule: str | None = None
    # Image URLs: full links for VK, paths under the API's media prefix for Telegram.
    previews: list[str] = Field(default_factory=list)
    # The large picture of each preview, same length and order; None when there is none.
    large_previews: list[str | None] = Field(default_factory=list)
    # Set only in the feed grouped by events, for an item that stands for its event.
    event: EventInfo | None = None
    # The muted word or phrase the item contains, if any (shown with "Show muted").
    muted_by: str | None = None


class FeedPage(BaseModel):
    """One page of the feed; ``next_cursor`` is ``None`` on the last page."""

    items: list[FeedItemOut]
    next_cursor: str | None


class ItemStateIn(BaseModel):
    """Change of an item's state; an omitted field is left unchanged."""

    is_read: bool | None = None
    is_saved: bool | None = None


class ItemStateOut(BaseModel):
    """State of an item after a change."""

    item_id: int
    is_read: bool
    is_saved: bool


class MarkReadIn(BaseModel):
    """Ids of the items to mark as read."""

    ids: list[int] = Field(min_length=1, max_length=config.MARK_READ_MAX_IDS)


class MarkReadOut(BaseModel):
    """Result of a "mark as read" request."""

    updated: int


class SourceOut(BaseModel):
    """One source with its unread count."""

    id: int
    platform: str
    title: str
    handle: str | None
    url: str | None
    is_active: bool
    unread_count: int
    last_collected_at: datetime | None
    last_error: str | None
    # Folders that hold this whole source.
    folder_ids: list[int] = []
    # False when the reader keeps the source's posts out of events.
    group_events: bool = True
    # State of the latest request for older posts (``config.OLDER_STATUS_*``), if any.
    older_status: str | None = None


class SourceStatsOut(BaseModel):
    """Post counts of one source for its channel page; ads and muted posts are counted."""

    source_id: int
    post_count: int
    # Posts of the last ``config.SOURCE_STATS_RECENT_DAYS`` days.
    recent_post_count: int
    recent_days: int
    last_post_at: datetime | None


class SourcePatch(BaseModel):
    """Change of a source."""

    is_active: bool


class SourceLinksIn(BaseModel):
    """Links of Telegram channels or VK communities to add, as the reader pasted them."""

    links: list[str] = Field(min_length=1, max_length=config.ADD_SOURCE_MAX_LINKS)


class SourceLinkOut(BaseModel):
    """What was done with one pasted link."""

    link: str
    ok: bool
    # "added", "switched on", "already on", or the reason of a failure.
    message: str
    platform: str | None
    title: str | None


class MutedWordIn(BaseModel):
    """A word or phrase to mute."""

    phrase: str = Field(min_length=1, max_length=config.MUTED_PHRASE_MAX_LENGTH)


class MutedWordOut(BaseModel):
    """A muted word with the number of stored posts it hides."""

    id: int
    phrase: str
    hidden_count: int


class StatusOut(BaseModel):
    """Latest runs of one part of the collector: a platform or the events update."""

    name: str
    last_success_at: datetime | None
    last_failure_at: datetime | None
    last_error: str | None
    interval_seconds: int
    # The last run failed, or no run succeeded for too long.
    is_failing: bool
    # No successful run for more than two intervals: the collector may be stopped.
    is_stale: bool


class EventCandidateOut(BaseModel):
    """An event a post could be added to, or a post in no event it could start one with."""

    # Id of the event; ``None`` for a post in no event.
    event_id: int | None
    # Id of the post in no event; ``None`` for an event.
    item_id: int | None
    title: str
    item_count: int
    source_titles: list[str]
    # Similarity of the post to the event's centre or to the other post.
    similarity: float


class EventExclusionIn(BaseModel):
    """Whether a post is kept out of events."""

    excluded: bool


class EventLinkIn(BaseModel):
    """The event a post is added to, or the post in no event it starts an event with."""

    event_id: int | None = None
    item_id: int | None = None

    @model_validator(mode="after")
    def _one_target(self) -> EventLinkIn:
        """Require exactly one of the two ids.

        :return: The checked model.
        :raises ValueError: If both ids or none are given.
        """
        if (self.event_id is None) == (self.item_id is None):
            raise ValueError("Give either event_id or item_id")
        return self


class SourceEventsIn(BaseModel):
    """Whether a source's posts may be grouped into events."""

    enabled: bool


class AdVerdictIn(BaseModel):
    """The reader's verdict on one item."""

    is_ad: bool


class AdStateOut(BaseModel):
    """Ad status of an item after a change."""

    item_id: int
    is_ad: bool
    rule: str | None


class FolderIn(BaseModel):
    """Name of a new or renamed folder; outer spaces are removed before the checks."""

    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=config.FOLDER_NAME_MAX_LENGTH)


class FolderOut(BaseModel):
    """One folder with its counts."""

    id: int
    name: str
    # Posts put into the folder one by one.
    item_count: int
    # Whole sources in the folder.
    source_count: int = 0
    # Unread posts of both kinds, ads not counted.
    unread_count: int = 0
