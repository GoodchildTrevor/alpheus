"""Convert VK wall posts into normalized feed items.

The functions work on the plain dicts of the API answer and make no network calls.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from alpheus import config
from alpheus.collection.ingest import NormalizedItem


def build_post_url(owner_id: int, post_id: int) -> str:
    """Build the web address of a wall post.

    :param owner_id: Id of the wall owner; negative for a community.
    :param post_id: Id of the post on that wall.
    :return: Address of the post.
    """
    return config.VK_POST_URL_TEMPLATE.format(owner_id=owner_id, post_id=post_id)


def _with_originals(post: dict[str, Any]) -> list[dict[str, Any]]:
    """Return a post followed by the posts it reposts.

    :param post: Wall post from the API.
    :return: The post itself, then the entries of its repost chain.
    """
    return [post, *(post.get("copy_history") or [])]


def _post_text(post: dict[str, Any]) -> str:
    """Join the own text of a post with the texts of the posts it reposts.

    :param post: Wall post from the API.
    :return: The combined text; empty when there is none.
    """
    texts = [(entry.get("text") or "").strip() for entry in _with_originals(post)]
    return config.VK_REPOST_SEPARATOR.join(text for text in texts if text)


def detect_attachments(post: dict[str, Any]) -> list[dict[str, str]]:
    """Describe the attachments of a post and of the posts it reposts.

    :param post: Wall post from the API.
    :return: One ``{"type": ...}`` entry per attachment; files are not downloaded.
    """
    attachments = []
    for entry in _with_originals(post):
        for attachment in entry.get("attachments") or []:
            vk_type = attachment.get("type", "")
            if vk_type == "doc" and attachment.get("doc", {}).get("ext") == config.VK_GIF_EXTENSION:
                attachments.append({"type": "gif"})
            elif vk_type:
                attachments.append({"type": config.VK_ATTACHMENT_TYPES.get(vk_type, vk_type)})
    return attachments


def normalize_posts(
    posts: Iterable[dict[str, Any]], *, community_title: str
) -> list[NormalizedItem]:
    """Convert the wall posts of one community into feed items.

    Advertising posts are skipped when ``config.VK_SKIP_ADS`` is set, and so are posts
    with neither text nor attachments. A repost keeps the text and the attachments of
    the original.

    :param posts: Wall posts from the API, in any order.
    :param community_title: Title of the community; used as the author.
    :return: Feed items ordered from the oldest to the newest.
    """
    items = []
    for post in sorted(posts, key=lambda candidate: candidate["id"]):
        if config.VK_SKIP_ADS and post.get("marked_as_ads"):
            continue
        text = _post_text(post)
        attachments = detect_attachments(post)
        if not text and not attachments:
            continue
        items.append(
            NormalizedItem(
                external_id=str(post["id"]),
                text=text,
                url=build_post_url(post["owner_id"], post["id"]),
                published_at=datetime.fromtimestamp(post["date"], UTC),
                author=community_title,
                attachments=attachments,
                raw=post,
            )
        )
    return items
