"""Tests of the conversion of Telegram messages into feed items."""

from __future__ import annotations

from factories import fake_message

from alpheus.telegram.normalize import build_post_url, detect_attachments, normalize_messages


def _normalize(messages: list, handle: str | None = "news") -> list:
    """Normalize messages of the test channel.

    :param messages: Fake messages.
    :param handle: Username of the channel, or ``None``.
    :return: Normalized items.
    """
    return normalize_messages(messages, channel_id="100", handle=handle, channel_title="News")


def test_build_post_url_for_public_and_private_channels() -> None:
    """Use the username when there is one, else the members-only address."""
    assert build_post_url("100", "news", 7) == "https://t.me/news/7"
    assert build_post_url("100", None, 7) == "https://t.me/c/100/7"


def test_text_post_becomes_item() -> None:
    """Map the fields of a plain text post."""
    message = fake_message(7, "  Hello, world  ")

    (item,) = _normalize([message])

    assert item.external_id == "7"
    assert item.text == "Hello, world"
    assert item.url == "https://t.me/news/7"
    assert item.published_at == message.date
    assert item.author == "News"
    assert item.attachments == []
    assert item.raw is None


def test_signed_post_uses_signature_as_author() -> None:
    """Prefer the post signature over the channel title."""
    (item,) = _normalize([fake_message(1, post_author="Anna")])

    assert item.author == "Anna"


def test_items_are_ordered_oldest_first() -> None:
    """Return items by ascending message id, whatever the input order."""
    items = _normalize([fake_message(3), fake_message(1), fake_message(2)])

    assert [item.external_id for item in items] == ["1", "2", "3"]


def test_service_and_empty_messages_are_skipped() -> None:
    """Drop service messages and messages without text or attachment."""
    messages = [
        fake_message(1, None, action=object()),
        fake_message(2, None),
        fake_message(3, "   "),
        fake_message(4, "kept"),
    ]

    items = _normalize(messages)

    assert [item.external_id for item in items] == ["4"]


def test_media_only_post_is_kept() -> None:
    """Keep a post that has a photo but no text."""
    (item,) = _normalize([fake_message(1, None, photo=object())])

    assert item.text == ""
    assert item.attachments == [{"type": "photo"}]


def test_gif_is_not_reported_as_video() -> None:
    """Pick the most specific attachment type."""
    media = object()
    message = fake_message(1, gif=media, video=media, document=media)

    assert detect_attachments(message) == [{"type": "gif"}]


def test_album_becomes_one_item() -> None:
    """Fold the messages of an album into the first one."""
    messages = [
        fake_message(10, None, grouped_id=555, photo=object()),
        fake_message(11, "Album caption", grouped_id=555, photo=object()),
        fake_message(12, None, grouped_id=555, video=object()),
        fake_message(13, "Next post"),
    ]

    album, following = _normalize(messages)

    assert album.external_id == "10"
    assert album.text == "Album caption"
    assert album.attachments == [{"type": "photo"}, {"type": "photo"}, {"type": "video"}]
    assert following.external_id == "13"


def test_raw_payload_is_kept_when_available() -> None:
    """Store the original message when the object can serialize itself."""
    message = fake_message(1, to_json=lambda: '{"id": 1, "views": 42}')

    (item,) = _normalize([message])

    assert item.raw == {"id": 1, "views": 42}
