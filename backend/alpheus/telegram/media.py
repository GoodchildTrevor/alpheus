"""Image previews of Telegram messages, downloaded to the media folder."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from telethon import TelegramClient
from telethon.errors import FloodWaitError, RPCError

from alpheus import config

logger = logging.getLogger(__name__)


def preview_candidates(message: Any) -> list[Any]:
    """Return the image sizes a preview can be taken from.

    A photo offers its sizes; a video, GIF or file offers the thumbnails of its document.

    :param message: Telegram message.
    :return: Size objects; empty when the message has no image.
    """
    photo = getattr(message, "photo", None)
    if photo is not None:
        return list(getattr(photo, "sizes", None) or [])
    document = getattr(message, "document", None)
    if document is not None:
        return list(getattr(document, "thumbs", None) or [])
    return []


def pick_preview_size(sizes: Iterable[Any], *, photo: bool = False) -> Any | None:
    """Choose the size of a picture to save.

    For a photo: the smallest size whose longest side is at least
    ``config.TELEGRAM_PHOTO_MIN_SIDE``. For a thumbnail: the smallest size at least
    ``config.TELEGRAM_PREVIEW_MIN_WIDTH`` wide. Sizes without a width (the tiny inline
    "stripped" ones) are ignored.

    :param sizes: Telegram photo size objects.
    :param photo: Whether the sizes belong to a photo, not to a document's thumbnails.
    :return: The chosen size, the largest one when none is big enough, or ``None``.
    """
    sized = [size for size in sizes if getattr(size, "w", None)]
    if not sized:
        return None

    def side(size: Any) -> int:
        """Return the side of a size that the rule measures."""
        return max(size.w, getattr(size, "h", None) or 0) if photo else size.w

    minimum = config.TELEGRAM_PHOTO_MIN_SIDE if photo else config.TELEGRAM_PREVIEW_MIN_WIDTH
    enough = [size for size in sized if side(size) >= minimum]
    return min(enough, key=side) if enough else max(sized, key=side)


def preview_path(channel_id: str, message_id: int) -> str:
    """Build the path of a message's preview, relative to the media folder.

    :param channel_id: Numeric id of the channel, as text.
    :param message_id: Id of the message.
    :return: Path with forward slashes, also used in the preview URL.
    """
    return (
        f"{config.TELEGRAM_MEDIA_SUBDIR}/{channel_id}/"
        f"{message_id}{config.TELEGRAM_PREVIEW_SUFFIX}"
    )


async def download_previews(
    client: TelegramClient, messages: Iterable[Any], channel_id: str, media_dir: Path
) -> dict[int, str]:
    """Download one picture per message that has an image: the photo or a thumbnail.

    A preview already on disk is not downloaded again. A failed download is logged and
    skipped: the post is still stored, only without its picture. The file is written under
    a temporary name and renamed when complete, so a stopped collector leaves no broken
    preview behind.

    :param client: Connected, signed-in Telethon client.
    :param messages: Messages of one channel.
    :param channel_id: Numeric id of the channel, as text.
    :param media_dir: Media folder.
    :return: Map from message id to the preview path relative to the media folder.
    :raises FloodWaitError: If Telegram asks for a long pause; the cycle handles it.
    """
    previews: dict[int, str] = {}
    for message in messages:
        size = pick_preview_size(
            preview_candidates(message), photo=getattr(message, "photo", None) is not None
        )
        if size is None:
            continue
        relative = preview_path(channel_id, message.id)
        target = media_dir / relative
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            partial = target.with_name(f"{target.name}{config.PARTIAL_FILE_SUFFIX}")
            try:
                saved = await client.download_media(message, file=str(partial), thumb=size)
                if saved is None:
                    continue
                Path(saved).replace(target)
            except FloodWaitError:
                # A flood wait is an RPCError too, but the cycle must see it and pause.
                partial.unlink(missing_ok=True)
                raise
            except (RPCError, OSError) as err:
                partial.unlink(missing_ok=True)
                logger.warning(
                    "Preview of message %s in channel %s not downloaded: %s",
                    message.id,
                    channel_id,
                    err,
                )
                continue
        previews[message.id] = relative
    return previews
