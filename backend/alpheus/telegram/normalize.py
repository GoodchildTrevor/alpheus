"""Convert Telegram messages into normalized feed items.

The functions read message attributes by name only. They therefore work with Telethon
messages and with simple test doubles, and this module does not import Telethon.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from typing import Any

from alpheus import config
from alpheus.collection.ingest import NormalizedItem


def build_post_url(channel_id: str, handle: str | None, message_id: int) -> str:
    """Build the web address of a channel post.

    :param channel_id: Numeric id of the channel, as text.
    :param handle: Username of the channel, or ``None`` for a channel without one.
    :param message_id: Id of the message inside the channel.
    :return: Public address when the channel has a username, else the members-only one.
    """
    if handle:
        return config.TELEGRAM_PUBLIC_POST_URL_TEMPLATE.format(
            handle=handle, message_id=message_id
        )
    return config.TELEGRAM_PRIVATE_POST_URL_TEMPLATE.format(
        channel_id=channel_id, message_id=message_id
    )


def detect_attachments(message: Any) -> list[dict[str, str]]:
    """Describe the attachment of a message, without downloading it.

    :param message: Telegram message.
    :return: A list with one ``{"type": ...}`` entry, or an empty list.
    """
    for attribute, attachment_type in config.TELEGRAM_ATTACHMENT_ATTRIBUTES:
        if getattr(message, attribute, None) is not None:
            return [{"type": attachment_type}]
    return []


def _raw_payload(message: Any) -> dict[str, Any] | None:
    """Return the original message as a JSON-compatible dict.

    :param message: Telegram message.
    :return: The payload, or ``None`` when the object cannot serialize itself.
    """
    to_json = getattr(message, "to_json", None)
    if to_json is None:
        return None
    return json.loads(to_json())


def normalize_messages(
    messages: Iterable[Any],
    *,
    channel_id: str,
    handle: str | None,
    channel_title: str,
    previews: Mapping[int, str] | None = None,
) -> list[NormalizedItem]:
    """Convert the messages of one channel into feed items.

    Service messages (pins, title changes) and messages with neither text nor a known
    attachment are skipped. The messages of one album become one item: it takes the id of
    the album's first message, the first text found and all attachments. An album that is
    split between two calls yields a second item with the remaining attachments.

    :param messages: Messages of the channel, in any order.
    :param channel_id: Numeric id of the channel, as text.
    :param handle: Username of the channel, or ``None``.
    :param channel_title: Title of the channel; used as author when the post is unsigned.
    :param previews: Downloaded preview paths by message id; they go into the attachments.
    :return: Feed items ordered from the oldest to the newest.
    """
    previews = previews or {}
    drafts: list[dict[str, Any]] = []
    albums: dict[int, dict[str, Any]] = {}

    for message in sorted(messages, key=lambda candidate: candidate.id):
        if getattr(message, "action", None) is not None:
            continue

        text = (getattr(message, "message", None) or "").strip()
        attachments = detect_attachments(message)
        if attachments and message.id in previews:
            attachments[0]["preview"] = previews[message.id]
        grouped_id = getattr(message, "grouped_id", None)

        album = albums.get(grouped_id) if grouped_id is not None else None
        if album is not None:
            album["attachments"].extend(attachments)
            if not album["text"]:
                album["text"] = text
            continue

        if not text and not attachments:
            continue

        draft = {
            "external_id": str(message.id),
            "text": text,
            "url": build_post_url(channel_id, handle, message.id),
            "published_at": message.date,
            "author": getattr(message, "post_author", None) or channel_title,
            "attachments": attachments,
            "raw": _raw_payload(message),
        }
        drafts.append(draft)
        if grouped_id is not None:
            albums[grouped_id] = draft

    return [NormalizedItem(**draft) for draft in drafts]
