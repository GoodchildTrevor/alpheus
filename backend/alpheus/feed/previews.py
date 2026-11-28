"""Image previews of feed items: VK images through the API, downloaded files for Telegram."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from alpheus import config
from alpheus.vk.images import vk_image_url


def _pick_vk_size(sizes: Sequence[dict[str, Any]] | None) -> str | None:
    """Choose the smallest VK image size that is wide enough for a card.

    :param sizes: VK size entries with ``url`` and ``width``.
    :return: Link to the chosen size, or ``None`` when no entry has both fields.
    """
    sized = [size for size in sizes or [] if size.get("url") and size.get("width")]
    if not sized:
        return None
    wide = [size for size in sized if size["width"] >= config.VK_PREVIEW_MIN_WIDTH]
    chosen = (
        min(wide, key=lambda size: size["width"])
        if wide
        else max(sized, key=lambda size: size["width"])
    )
    return chosen["url"]


def vk_previews(raw: dict[str, Any] | None) -> list[str]:
    """Find image links in a stored VK post: photos, video frames and link pictures.

    The post a repost quotes is searched too, after the post itself.

    :param raw: The post as the VK API returned it.
    :return: At most ``config.PREVIEWS_PER_POST`` links.
    """
    if not raw:
        return []
    links: list[str] = []
    for entry in [raw, *(raw.get("copy_history") or [])]:
        for attachment in entry.get("attachments") or []:
            kind = attachment.get("type")
            body = attachment.get(kind) or {}
            if kind == "photo":
                sizes = body.get("sizes")
            elif kind == "video":
                sizes = body.get("image")
            elif kind == "link":
                sizes = (body.get("photo") or {}).get("sizes")
            else:
                continue
            link = _pick_vk_size(sizes)
            if link:
                links.append(link)
            if len(links) >= config.PREVIEWS_PER_POST:
                return links
    return links


def telegram_previews(attachments: Sequence[dict[str, Any]]) -> list[str]:
    """Build the URLs of the downloaded previews of a Telegram item.

    :param attachments: Attachment entries; a downloaded one has a ``preview`` path.
    :return: At most ``config.PREVIEWS_PER_POST`` URL paths under the media prefix.
    """
    paths = [entry["preview"] for entry in attachments if entry.get("preview")]
    return [f"{config.MEDIA_URL_PREFIX}/{path}" for path in paths[: config.PREVIEWS_PER_POST]]


def item_previews(
    platform: str,
    attachments: Sequence[dict[str, Any]],
    raw: dict[str, Any] | None,
    item_id: int,
) -> list[str]:
    """Return the preview URLs of one feed item.

    VK images go through the API (see :mod:`alpheus.vk.images`), not straight to VK.

    :param platform: Platform of the item's source.
    :param attachments: The item's attachment entries.
    :param raw: The item's original payload.
    :param item_id: Id of the item.
    :return: Preview URLs; empty for platforms without previews.
    """
    if platform == config.PLATFORM_VK:
        return [vk_image_url(item_id, index) for index in range(len(vk_previews(raw)))]
    if platform == config.PLATFORM_TELEGRAM:
        return telegram_previews(attachments)
    if platform == config.PLATFORM_RSS:
        # The feed's own picture, loaded by the browser from the site.
        image = (raw or {}).get("image")
        return [image] if isinstance(image, str) and image.startswith(("https://", "http://")) else []
    return []
