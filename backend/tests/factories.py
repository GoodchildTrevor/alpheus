"""Helpers that create test rows, fake Telegram objects and a fake credential store."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

from keyring.backend import KeyringBackend
from keyring.errors import PasswordDeleteError
from sqlalchemy.orm import Session

from alpheus import config
from alpheus.db.models import FeedItem, Source

# Fixed "now" of the test data, so the tests do not depend on the clock.
BASE_TIME = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)


class MemoryKeyring(KeyringBackend):
    """Credential store kept in a dict, so tests never read or write the real one."""

    priority = 1

    def __init__(self) -> None:
        """Start with an empty store."""
        super().__init__()
        self.values: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        """Return a stored value.

        :param service: Entry name.
        :param username: Key name.
        :return: The value, or ``None`` when nothing is stored.
        """
        return self.values.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        """Store a value.

        :param service: Entry name.
        :param username: Key name.
        :param password: The value.
        """
        self.values[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        """Delete a value, like the real store does.

        :param service: Entry name.
        :param username: Key name.
        :raises PasswordDeleteError: If nothing is stored.
        """
        try:
            del self.values[(service, username)]
        except KeyError as err:
            raise PasswordDeleteError(username) from err


def add_source(
    session: Session,
    *,
    external_id: str = "100",
    title: str = "News",
    handle: str | None = "news",
    is_active: bool = True,
) -> Source:
    """Create and commit a Telegram source.

    :param session: Open database session.
    :param external_id: Channel id on the platform.
    :param title: Title of the source.
    :param handle: Username of the channel, or ``None``.
    :param is_active: Whether the source is collected.
    :return: The stored source.
    """
    source = Source(
        platform=config.PLATFORM_TELEGRAM,
        external_id=external_id,
        handle=handle,
        title=title,
        is_active=is_active,
    )
    session.add(source)
    session.commit()
    return source


def add_item(
    session: Session,
    source: Source,
    external_id: str,
    *,
    minutes_ago: int = 0,
    text: str = "text",
) -> FeedItem:
    """Create and commit a feed item.

    :param session: Open database session.
    :param source: Source of the item.
    :param external_id: Message id on the platform.
    :param minutes_ago: Age of the item relative to ``BASE_TIME``.
    :param text: Text of the item.
    :return: The stored item.
    """
    item = FeedItem(
        source_id=source.id,
        external_id=external_id,
        text=text,
        url=f"https://t.me/{source.handle}/{external_id}",
        published_at=BASE_TIME - timedelta(minutes=minutes_ago),
        attachments=[],
    )
    session.add(item)
    session.commit()
    return item


def vk_post(post_id: int, text: str = "hello", **fields: Any) -> dict[str, Any]:
    """Build a wall post like the VK API returns it.

    :param post_id: Id of the post on the wall.
    :param text: Text of the post.
    :param fields: Extra or replaced fields of the post, for example ``owner_id``.
    :return: The post; newer ids get later dates.
    """
    post = {
        "id": post_id,
        "owner_id": -10,
        "date": int((BASE_TIME + timedelta(minutes=post_id)).timestamp()),
        "text": text,
    }
    post.update(fields)
    return post


def fake_message(message_id: int, text: str | None = "hello", **attributes: Any) -> SimpleNamespace:
    """Build an object that looks like a Telethon message to the normalizer.

    :param message_id: Id of the message.
    :param text: Raw text of the message.
    :param attributes: Extra attributes such as ``photo``, ``grouped_id`` or ``action``.
    :return: The fake message; newer ids get later dates.
    """
    values = {
        "id": message_id,
        "message": text,
        "date": BASE_TIME + timedelta(minutes=message_id),
        "grouped_id": None,
    }
    values.update(attributes)
    return SimpleNamespace(**values)
