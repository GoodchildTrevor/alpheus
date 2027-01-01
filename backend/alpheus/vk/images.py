"""VK post images served through the API: downloaded once from VK, then read from disk.

Some browsers (LibreWolf with strict tracking protection) block images from VK's servers, so
the cards do not link to VK directly. The links come from posts the collector stored.
"""

from __future__ import annotations

import logging
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from alpheus import config
from alpheus.exceptions import AlpheusError

logger = logging.getLogger(__name__)


class VkImageError(AlpheusError):
    """A VK image cannot be downloaded: a foreign link, a failed request or not an image."""


def vk_image_url(item_id: int, index: int, *, large: bool = False) -> str:
    """Build the API path of one image of a VK post.

    :param item_id: Id of the feed item.
    :param index: Position of the image among the post's previews.
    :param large: Address the large picture of the viewer, not the preview.
    :return: URL path under the API prefix.
    """
    suffix = config.VK_LARGE_ROUTE if large else ""
    return f"{config.API_PREFIX}{config.VK_IMAGE_ROUTE}/{item_id}/{index}{suffix}"


def vk_image_path(media_dir: Path, item_id: int, index: int, *, large: bool = False) -> Path:
    """Return the file that keeps one downloaded image of a VK post.

    :param media_dir: Media folder of the API.
    :param item_id: Id of the feed item.
    :param index: Position of the image among the post's previews.
    :param large: The file of the large picture, not of the preview.
    :return: Path of the file (it may not exist yet).
    """
    mark = config.VK_LARGE_FILE_MARK if large else ""
    return media_dir / config.VK_MEDIA_SUBDIR / f"{item_id}_{index}{mark}{config.VK_IMAGE_SUFFIX}"


def _check_host(link: str) -> None:
    """Make sure a link is an HTTPS link to one of VK's image servers.

    :param link: Image link.
    :raises VkImageError: If the link points elsewhere.
    """
    parts = urlsplit(link)
    host = (parts.hostname or "").lower()
    allowed = any(host == name or host.endswith(f".{name}") for name in config.VK_IMAGE_HOSTS)
    if parts.scheme != "https" or not allowed:
        raise VkImageError(f"Not a VK image link: {parts.scheme}://{host}")


def download_vk_image(
    link: str, target: Path, transport: httpx.BaseTransport | None = None
) -> Path:
    """Download one VK image into a file; the file appears only when the download is complete.

    :param link: Image link from the stored post.
    :param target: File to write.
    :param transport: HTTP transport; tests pass a mock, otherwise the network is used.
    :return: The written file.
    :raises VkImageError: If the link is not VK's, the request fails, the answer is not an
        image or it is too large.
    """
    _check_host(link)
    data = bytearray()
    try:
        with httpx.Client(
            timeout=config.VK_IMAGE_TIMEOUT_SECONDS,
            follow_redirects=True,
            transport=transport,
            # Every request, each redirect step too, must go to a VK server.
            event_hooks={"request": [lambda request: _check_host(str(request.url))]},
        ) as http, http.stream("GET", link) as response:
            response.raise_for_status()
            content_type = response.headers.get("content-type", "")
            if not content_type.startswith("image/"):
                raise VkImageError(f"VK answered with {content_type or 'no type'}, not an image")
            for chunk in response.iter_bytes():
                data += chunk
                if len(data) > config.VK_IMAGE_MAX_BYTES:
                    raise VkImageError("The VK image is too large")
    except httpx.HTTPError as err:
        raise VkImageError(f"Cannot download the VK image: {err}") from err
    target.parent.mkdir(parents=True, exist_ok=True)
    # A unique temporary name: two requests for the same new image may download it at once.
    partial = target.with_name(f"{target.name}.{uuid.uuid4().hex}{config.PARTIAL_FILE_SUFFIX}")
    partial.write_bytes(bytes(data))
    try:
        partial.replace(target)
    except OSError as err:
        partial.unlink(missing_ok=True)
        # The other request was faster (Windows refuses to replace a file being read).
        if not target.exists():
            raise VkImageError(f"Cannot store the VK image: {err}") from err
    logger.debug("Downloaded VK image %s (%d bytes)", target.name, len(data))
    return target
