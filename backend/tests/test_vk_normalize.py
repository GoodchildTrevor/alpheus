"""Tests of the conversion of VK wall posts into feed items."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from factories import vk_post

from alpheus.vk.normalize import build_post_url, detect_attachments, normalize_posts


def _normalize(posts: list[dict[str, Any]]) -> list:
    """Normalize posts of the test community.

    :param posts: Wall posts.
    :return: Normalized items.
    """
    return normalize_posts(posts, community_title="News")


def test_build_post_url() -> None:
    """Build the address from the owner id and the post id."""
    assert build_post_url(-10, 7) == "https://vk.com/wall-10_7"


def test_text_post_becomes_item() -> None:
    """Map the fields of a plain text post."""
    post = vk_post(7, "  Hello, world  ")

    (item,) = _normalize([post])

    assert item.external_id == "7"
    assert item.text == "Hello, world"
    assert item.url == "https://vk.com/wall-10_7"
    assert item.published_at == datetime.fromtimestamp(post["date"], UTC)
    assert item.published_at.tzinfo is not None
    assert item.author == "News"
    assert item.attachments == []
    assert item.raw == post


def test_items_are_ordered_oldest_first() -> None:
    """Return items by ascending post id, whatever the input order."""
    items = _normalize([vk_post(3), vk_post(1), vk_post(2)])

    assert [item.external_id for item in items] == ["1", "2", "3"]


def test_repost_keeps_text_and_attachments_of_the_original() -> None:
    """Join the own text with the reposted text and collect all attachments."""
    original = {"text": "Original text", "attachments": [{"type": "photo", "photo": {}}]}
    post = vk_post(1, "My comment", copy_history=[original], attachments=[{"type": "link"}])

    (item,) = _normalize([post])

    assert item.text == "My comment\n\nOriginal text"
    assert item.attachments == [{"type": "link"}, {"type": "photo"}]


def test_repost_without_own_text_uses_the_original() -> None:
    """Keep a bare repost, which has no text of its own."""
    (item,) = _normalize([vk_post(1, "", copy_history=[{"text": "Original text"}])])

    assert item.text == "Original text"


def test_advertising_and_empty_posts_are_skipped() -> None:
    """Drop posts marked as advertising and posts with nothing to show."""
    posts = [
        vk_post(1, "Buy now", marked_as_ads=1),
        vk_post(2, ""),
        vk_post(3, "kept", marked_as_ads=0),
        vk_post(4, "", attachments=[{"type": "photo", "photo": {}}]),
    ]

    items = _normalize(posts)

    assert [item.external_id for item in items] == ["3", "4"]


def test_attachment_types_are_mapped() -> None:
    """Translate VK attachment types, keep unknown ones and detect GIF documents."""
    post = vk_post(
        1,
        attachments=[
            {"type": "photo", "photo": {}},
            {"type": "doc", "doc": {"ext": "pdf"}},
            {"type": "doc", "doc": {"ext": "gif"}},
            {"type": "market", "market": {}},
            {"type": "poll", "poll": {}},
        ],
    )

    assert detect_attachments(post) == [
        {"type": "photo"},
        {"type": "file"},
        {"type": "gif"},
        {"type": "market"},
        {"type": "poll"},
    ]
