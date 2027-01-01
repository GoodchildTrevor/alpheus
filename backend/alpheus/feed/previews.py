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


def _pick_vk_large(sizes: Sequence[dict[str, Any]]) -> str:
    """Choose the VK image size the viewer shows, measured by the longest side.

    Some sizes have no height or a height of 0; then the width counts.

    :param sizes: VK size entries; at least one has both ``url`` and ``width``.
    :return: Link to the chosen size.
    """

    def side(size: dict[str, Any]) -> int:
        """Return the longest side of a size."""
        return max(size["width"], size.get("height") or 0)

    sized = [size for size in sizes if size.get("url") and size.get("width")]
    big = [size for size in sized if side(size) >= config.VK_LARGE_MIN_SIDE]
    chosen = min(big, key=side) if big else max(sized, key=side)
    return chosen["url"]


def _vk_pictures(raw: dict[str, Any] | None) -> list[tuple[str, str | None]]:
    """Find the pictures of a stored VK post: photos, video frames and link pictures.

    The post a repost quotes is searched too, after the post itself.

    :param raw: The post as the VK API returned it.
    :return: At most ``config.PREVIEWS_PER_POST`` pairs of preview link and large link;
        the large link is ``None`` for a video frame.
    """
    if not raw:
        return []
    pictures: list[tuple[str, str | None]] = []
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
                pictures.append((link, None if kind == "video" else _pick_vk_large(sizes)))
            if len(pictures) >= config.PREVIEWS_PER_POST:
                return pictures
    return pictures


def vk_previews(raw: dict[str, Any] | None) -> list[str]:
    """Find the preview links of a stored VK post.

    :param raw: The post as the VK API returned it.
    :return: At most ``config.PREVIEWS_PER_POST`` links.
    """
    return [preview for preview, _ in _vk_pictures(raw)]


def vk_large_previews(raw: dict[str, Any] | None) -> list[str | None]:
    """Find the links to the large pictures of a stored VK post.

    :param raw: The post as the VK API returned it.
    :return: One entry per link of :func:`vk_previews`; ``None`` for a video frame.
    """
    return [large for _, large in _vk_pictures(raw)]


def telegram_previews(attachments: Sequence[dict[str, Any]]) -> list[str]:
    """Build the URLs of the downloaded previews of a Telegram item.

    :param attachments: Attachment entries; a downloaded one has a ``preview`` path.
    :return: At most ``config.PREVIEWS_PER_POST`` URL paths under the media prefix.
    """
    return [
        f"{config.MEDIA_URL_PREFIX}/{entry['preview']}" for entry in _with_preview(attachments)
    ]


def _with_preview(attachments: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return the attachments whose pictures a card shows.

    :param attachments: Attachment entries of a Telegram item.
    :return: At most ``config.PREVIEWS_PER_POST`` entries with a ``preview`` path.
    """
    return [entry for entry in attachments if entry.get("preview")][: config.PREVIEWS_PER_POST]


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


def item_large_previews(
    platform: str,
    attachments: Sequence[dict[str, Any]],
    raw: dict[str, Any] | None,
    item_id: int,
) -> list[str | None]:
    """Return the addresses of the large pictures of one feed item.

    :param platform: Platform of the item's source.
    :param attachments: The item's attachment entries.
    :param raw: The item's original payload.
    :param item_id: Id of the item.
    :return: One entry per URL of :func:`item_previews`, in the same order; ``None`` where
        there is nothing larger to show (a video frame or a thumbnail).
    """
    previews = item_previews(platform, attachments, raw, item_id)
    if platform == config.PLATFORM_VK:
        addresses: list[str | None] = []
        for index, (preview, large) in enumerate(_vk_pictures(raw)):
            if large is None:
                addresses.append(None)
            else:
                # The same link twice would only be downloaded and stored twice.
                addresses.append(vk_image_url(item_id, index, large=large != preview))
        return addresses
    if platform == config.PLATFORM_TELEGRAM:
        return [
            url if entry.get("type") in config.TELEGRAM_LARGE_ATTACHMENT_TYPES else None
            for url, entry in zip(previews, _with_preview(attachments), strict=True)
        ]
    # A site's feed has one picture; it is shown as it is.
    return list(previews)
