"""Tests of image previews: VK links, Telegram downloads and how the API serves them."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from factories import add_item, add_source
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker
from telethon.errors import FloodWaitError

from alpheus import config
from alpheus.api.app import create_app
from alpheus.db.models import FeedItem
from alpheus.feed.previews import vk_large_previews, vk_previews
from alpheus.telegram.media import download_previews, pick_preview_size, preview_path
from alpheus.telegram.normalize import normalize_messages
from alpheus.vk.images import download_vk_image


def _vk_photo(*widths: int) -> dict:
    """Build a VK photo attachment with one size per width.

    :param widths: Widths of the sizes.
    :return: Attachment as the VK API returns it.
    """
    sizes = [{"url": f"https://vk.test/{w}.jpg", "width": w, "height": w} for w in widths]
    return {"type": "photo", "photo": {"sizes": sizes}}


def test_vk_previews_pick_medium_sizes_and_follow_reposts() -> None:
    """Take the smallest size of at least 320 px, video frames, and the quoted post's photos."""
    raw = {
        "attachments": [
            _vk_photo(130, 604, 320, 1280),
            {"type": "video", "video": {"image": [{"url": "https://vk.test/v.jpg", "width": 800}]}},
            {"type": "audio", "audio": {}},
        ],
        "copy_history": [{"attachments": [_vk_photo(100)]}],
    }

    assert vk_previews(raw) == [
        "https://vk.test/320.jpg",
        "https://vk.test/v.jpg",
        "https://vk.test/100.jpg",
    ]
    assert vk_previews(None) == []
    many = {"attachments": [_vk_photo(400)] * 6}
    assert len(vk_previews(many)) == config.PREVIEWS_PER_POST


def _size(width: int | None) -> SimpleNamespace:
    """Build a Telegram photo size stand-in.

    :param width: Width in pixels; ``None`` for a stripped size without one.
    :return: Size object.
    """
    return SimpleNamespace(w=width)


def test_pick_preview_size() -> None:
    """Choose the smallest wide-enough size, else the largest; ignore sizes without width."""
    small, medium, large = _size(90), _size(320), _size(1280)

    assert pick_preview_size([_size(None), large, small, medium]) is medium
    assert pick_preview_size([small, _size(200)]).w == 200
    assert pick_preview_size([_size(None)]) is None


class _FakeDownloader:
    """Telethon stand-in that writes a small file for every download."""

    def __init__(self) -> None:
        self.calls: list[int] = []

    async def download_media(self, message, file, thumb):
        """Write the preview file like Telethon does.

        :param message: Message whose preview is downloaded.
        :param file: Target path.
        :param thumb: Chosen size.
        :return: The path written.
        """
        self.calls.append(message.id)
        Path(file).write_bytes(b"jpeg")
        return file


def _message(message_id: int, *, photo: bool) -> SimpleNamespace:
    """Build a Telegram message stand-in.

    :param message_id: Message id.
    :param photo: Whether it carries a photo.
    :return: Message object.
    """
    return SimpleNamespace(
        id=message_id,
        message=f"post {message_id}",
        date=datetime(2026, 11, 25, tzinfo=UTC),
        photo=SimpleNamespace(sizes=[_size(320)]) if photo else None,
        document=None,
        action=None,
        grouped_id=None,
        post_author=None,
    )


def test_download_previews_once_and_put_them_into_attachments(tmp_path: Path) -> None:
    """Download each photo preview once and record its path in the item's attachment.

    :param tmp_path: Temporary media folder.
    """
    client = _FakeDownloader()
    messages = [_message(1, photo=True), _message(2, photo=False)]

    previews = asyncio.run(download_previews(client, messages, "777", tmp_path))
    asyncio.run(download_previews(client, messages, "777", tmp_path))

    assert previews == {1: preview_path("777", 1)}
    assert client.calls == [1]
    assert (tmp_path / "tg" / "777" / "1.jpg").read_bytes() == b"jpeg"
    items = normalize_messages(
        messages, channel_id="777", handle="chan", channel_title="Chan", previews=previews
    )
    assert items[0].attachments == [{"type": "photo", "preview": "tg/777/1.jpg"}]


def test_api_returns_previews_and_serves_files(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Return VK image routes and Telegram media paths, and serve the downloaded file.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary media folder.
    """
    (tmp_path / "tg" / "777").mkdir(parents=True)
    (tmp_path / "tg" / "777" / "5.jpg").write_bytes(b"jpeg")
    with session_factory() as session:
        vk = add_source(session, external_id="1", title="VK")
        vk.platform = config.PLATFORM_VK
        tg = add_source(session, external_id="777", title="TG")
        vk_item = add_item(session, vk, "1", minutes_ago=1, text="vk post")
        tg_item = add_item(session, tg, "5", minutes_ago=2, text="tg post")
        session.get(FeedItem, vk_item.id).raw = {"attachments": [_vk_photo(604)]}
        session.get(FeedItem, tg_item.id).attachments = [
            {"type": "photo", "preview": "tg/777/5.jpg"}
        ]
        session.commit()

    with TestClient(create_app(session_factory, media_dir=tmp_path)) as client:
        items = client.get("/api/feed").json()["items"]
        image = client.get("/api/media/tg/777/5.jpg")

    assert {item["text"]: item["previews"] for item in items} == {
        "vk post": [f"/api/vk-image/{vk_item.id}/0"],
        "tg post": ["/api/media/tg/777/5.jpg"],
    }
    assert image.status_code == 200
    assert image.content == b"jpeg"


def _vk_post_client(
    session_factory: sessionmaker[Session], media_dir: Path, raw: dict, handler
) -> tuple[TestClient, int, list[str]]:
    """Store one VK post and build an API client whose VK image requests go to a mock.

    :param session_factory: Session factory of the test database.
    :param media_dir: Temporary media folder.
    :param raw: Stored payload of the post.
    :param handler: Mock answer: takes an ``httpx.Request``, returns an ``httpx.Response``.
    :return: The client, the post id and the list of requested URLs.
    """
    with session_factory() as session:
        vk = add_source(session, external_id="1", title="VK")
        vk.platform = config.PLATFORM_VK
        item = add_item(session, vk, "1", text="vk post")
        session.get(FeedItem, item.id).raw = raw
        session.commit()
    requested: list[str] = []

    def recording(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return handler(request)

    app = create_app(session_factory, media_dir=media_dir)
    app.state.vk_image_transport = httpx.MockTransport(recording)
    return TestClient(app), item.id, requested


def _userapi_photo() -> dict:
    """Build a VK photo attachment on VK's image server.

    :return: Attachment as the VK API returns it.
    """
    size = {"url": "https://sun9-1.userapi.com/photo.jpg", "width": 604, "height": 400}
    return {"type": "photo", "photo": {"sizes": [size]}}


def test_vk_image_is_downloaded_once_and_served_from_disk(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Download a VK image on the first request only, then serve the stored file.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary media folder.
    """
    client, item_id, requested = _vk_post_client(
        session_factory,
        tmp_path,
        {"attachments": [_userapi_photo()]},
        lambda request: httpx.Response(200, content=b"jpeg", headers={"content-type": "image/jpeg"}),
    )
    with client:
        first = client.get(f"/api/vk-image/{item_id}/0")
        second = client.get(f"/api/vk-image/{item_id}/0")
        missing = client.get(f"/api/vk-image/{item_id}/1")
        unknown = client.get("/api/vk-image/999/0")

    assert (first.status_code, first.content) == (200, b"jpeg")
    assert (second.status_code, second.content) == (200, b"jpeg")
    assert "max-age" in first.headers["cache-control"]
    assert requested == ["https://sun9-1.userapi.com/photo.jpg"]
    assert (tmp_path / "vk" / f"{item_id}_0.jpg").read_bytes() == b"jpeg"
    assert missing.status_code == 404
    assert unknown.status_code == 404


def test_vk_image_refuses_foreign_links_and_non_images(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Never fetch a link outside VK's image servers; refuse an answer that is not an image.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary media folder.
    """
    foreign = {"type": "photo", "photo": {"sizes": [{"url": "https://evil.test/a.jpg", "width": 604}]}}
    client, item_id, requested = _vk_post_client(
        session_factory,
        tmp_path,
        {"attachments": [foreign, _userapi_photo()]},
        lambda request: httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"}),
    )
    with client:
        refused = client.get(f"/api/vk-image/{item_id}/0")
        not_image = client.get(f"/api/vk-image/{item_id}/1")

    assert refused.status_code == 502
    assert not_image.status_code == 502
    assert requested == ["https://sun9-1.userapi.com/photo.jpg"]
    assert not (tmp_path / "vk").exists() or not any((tmp_path / "vk").iterdir())


def test_vk_image_redirect_away_from_vk_is_refused(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Never follow a redirect from a VK server to another host.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary media folder.
    """
    client, item_id, requested = _vk_post_client(
        session_factory,
        tmp_path,
        {"attachments": [_userapi_photo()]},
        lambda request: httpx.Response(302, headers={"location": "https://evil.test/inner.jpg"}),
    )
    with client:
        response = client.get(f"/api/vk-image/{item_id}/0")

    assert response.status_code == 502
    assert requested == ["https://sun9-1.userapi.com/photo.jpg"]


def test_vk_image_download_lost_to_a_parallel_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Keep the file of a parallel download when the rename fails, and leave no part file.

    :param tmp_path: Temporary media folder.
    :param monkeypatch: Pytest helper used to make the rename fail.
    """
    target = tmp_path / "vk" / "1_0.jpg"
    target.parent.mkdir()
    target.write_bytes(b"first")

    def refuse(self: Path, other: Path) -> Path:
        """Fail like Windows does when the target is being read.

        :raises PermissionError: Always.
        """
        raise PermissionError("target is in use")

    monkeypatch.setattr(Path, "replace", refuse)
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, content=b"second", headers={"content-type": "image/jpeg"})
    )

    result = download_vk_image("https://sun9-1.userapi.com/photo.jpg", target, transport)

    assert result == target
    assert target.read_bytes() == b"first"
    assert [path.name for path in target.parent.iterdir()] == ["1_0.jpg"]


class _FailingDownloads:
    """Telethon stand-in whose downloads write a piece of the file and then fail."""

    def __init__(self, error: Exception) -> None:
        """Remember the error to raise.

        :param error: Error raised after the piece is written.
        """
        self.error = error

    async def download_media(self, message, file, thumb):
        """Write part of the file, then fail like a broken connection.

        :param message: Message whose preview is downloaded.
        :param file: Target path.
        :param thumb: Chosen size.
        :raises Exception: The configured error.
        """
        Path(file).write_bytes(b"jp")
        raise self.error


def test_failed_preview_download_leaves_no_file(tmp_path: Path) -> None:
    """Leave neither a broken preview nor a part file after a failed download.

    :param tmp_path: Temporary media folder.
    """
    client = _FailingDownloads(OSError("connection reset"))
    previews = asyncio.run(
        download_previews(client, [_message(1, photo=True)], "777", tmp_path)
    )

    assert previews == {}
    assert list((tmp_path / "tg" / "777").iterdir()) == []


def test_flood_wait_during_preview_download_reaches_the_cycle(tmp_path: Path) -> None:
    """Pass a flood wait on to the cycle instead of storing the post without its image.

    :param tmp_path: Temporary media folder.
    """
    client = _FailingDownloads(FloodWaitError(None, capture=120))
    with pytest.raises(FloodWaitError):
        asyncio.run(download_previews(client, [_message(1, photo=True)], "777", tmp_path))

    assert list((tmp_path / "tg" / "777").iterdir()) == []


def _photo_size(width: int, height: int) -> SimpleNamespace:
    """Build a Telegram photo size stand-in with both sides.

    :param width: Width in pixels.
    :param height: Height in pixels.
    :return: Size object.
    """
    return SimpleNamespace(w=width, h=height)


def test_telegram_photo_size_is_measured_by_the_longest_side() -> None:
    """Take the smallest photo size of at least 800 px on its longest side, else the largest."""
    small, tall, large = _photo_size(240, 320), _photo_size(450, 800), _photo_size(960, 1280)

    assert pick_preview_size([large, small, tall], photo=True) is tall
    assert pick_preview_size([_photo_size(90, 90), small], photo=True) is small
    assert pick_preview_size([_size(None), _size(320), _size(800)], photo=True).w == 800
    # A thumbnail of a video or file still goes by its width.
    assert pick_preview_size([large, small, tall]) is tall
    assert pick_preview_size([_photo_size(320, 180), large]).w == 320


def test_download_takes_800_px_for_photos_only(tmp_path: Path) -> None:
    """Save a photo at 800 px and a video thumbnail at 320 px.

    :param tmp_path: Temporary media folder.
    """
    sizes = [_photo_size(320, 240), _photo_size(800, 600), _photo_size(1280, 960)]
    photo = _message(1, photo=True)
    photo.photo.sizes = sizes
    video = _message(2, photo=False)
    video.document = SimpleNamespace(thumbs=sizes)
    chosen: dict[int, int] = {}

    class Recording(_FakeDownloader):
        """Downloader that remembers the chosen size of every message."""

        async def download_media(self, message, file, thumb):
            """Record the size and write the file.

            :param message: Message whose preview is downloaded.
            :param file: Target path.
            :param thumb: Chosen size.
            :return: The path written.
            """
            chosen[message.id] = thumb.w
            return await super().download_media(message, file, thumb)

    asyncio.run(download_previews(Recording(), [photo, video], "777", tmp_path))

    assert chosen == {1: 800, 2: 320}


def _sized(name: str, width: int, height: int | None = None) -> dict:
    """Build one VK size entry on VK's image server.

    :param name: File name in the link.
    :param width: Width in pixels.
    :param height: Height in pixels; ``None`` leaves the field out.
    :return: Size entry.
    """
    size = {"url": f"https://sun9-1.userapi.com/{name}.jpg", "width": width}
    if height is not None:
        size["height"] = height
    return size


def test_vk_large_previews_pick_by_the_longest_side() -> None:
    """Take the smallest size of at least 1280 px, else the largest; video frames have none."""
    tall = [_sized("s", 320, 480), _sized("tall", 853, 1280), _sized("huge", 1440, 2160)]
    no_height = [_sized("a", 604), _sized("b", 1280, 0), _sized("c", 2560)]
    only_small = [_sized("d", 130, 90), _sized("e", 807, 600)]
    raw = {
        "attachments": [
            {"type": "photo", "photo": {"sizes": tall}},
            {"type": "video", "video": {"image": tall}},
            {"type": "link", "link": {"photo": {"sizes": no_height}}},
        ],
        "copy_history": [{"attachments": [{"type": "photo", "photo": {"sizes": only_small}}]}],
    }

    assert vk_large_previews(raw) == [
        "https://sun9-1.userapi.com/tall.jpg",
        None,
        "https://sun9-1.userapi.com/b.jpg",
        "https://sun9-1.userapi.com/e.jpg",
    ]
    assert vk_large_previews(None) == []


def test_feed_returns_large_previews_in_step_with_previews(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Give one large entry per preview, in order, and none for frames and thumbnails.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary media folder.
    """
    photo = {"type": "photo", "photo": {"sizes": [_sized("s", 604, 400), _sized("l", 1280, 850)]}}
    single = _userapi_photo()
    link = {"type": "link", "link": {"photo": photo["photo"]}}
    video = {"type": "video", "video": {"image": [_sized("v", 800, 450)]}}
    with session_factory() as session:
        vk = add_source(session, external_id="1", title="VK")
        vk.platform = config.PLATFORM_VK
        tg = add_source(session, external_id="777", title="TG")
        vk_item = add_item(session, vk, "1", minutes_ago=1, text="vk")
        vk_link = add_item(session, vk, "2", minutes_ago=2, text="vk link")
        tg_item = add_item(session, tg, "5", minutes_ago=3, text="tg")
        tg_link = add_item(session, tg, "6", minutes_ago=4, text="tg link")
        session.get(FeedItem, vk_item.id).raw = {
            "attachments": [video, photo, single, video, photo]
        }
        session.get(FeedItem, vk_link.id).raw = {"attachments": [link]}
        kinds = ["video", "photo", "gif", "photo", "file", "photo"]
        attachments = [
            {"type": kind, "preview": f"tg/777/{number}.jpg"} for number, kind in enumerate(kinds)
        ]
        # An attachment without a downloaded picture takes no place among the previews.
        attachments.insert(1, {"type": "photo"})
        session.get(FeedItem, tg_item.id).attachments = attachments
        session.get(FeedItem, tg_link.id).attachments = [
            {"type": "link", "preview": "tg/777/9.jpg"}
        ]
        session.commit()

    with TestClient(create_app(session_factory, media_dir=tmp_path)) as client:
        items = {item["text"]: item for item in client.get("/api/feed").json()["items"]}

    base = f"/api/vk-image/{vk_item.id}"
    assert items["vk"]["previews"] == [f"{base}/{index}" for index in range(4)]
    # The third photo has one size only, so its preview is its large picture.
    assert items["vk"]["large_previews"] == [None, f"{base}/1/large", f"{base}/2", None]
    assert items["vk link"]["large_previews"] == [f"/api/vk-image/{vk_link.id}/0/large"]
    media = "/api/media/tg/777"
    assert items["tg"]["previews"] == [f"{media}/{number}.jpg" for number in range(4)]
    assert items["tg"]["large_previews"] == [None, f"{media}/1.jpg", None, f"{media}/3.jpg"]
    assert items["tg link"]["large_previews"] == [f"{media}/9.jpg"]


def test_vk_large_image_is_downloaded_once_into_its_own_file(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Serve the large picture from its own file; a video frame has none.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary media folder.
    """
    photo = {"type": "photo", "photo": {"sizes": [_sized("s", 604, 400), _sized("l", 1280, 850)]}}
    video = {"type": "video", "video": {"image": [_sized("v", 800, 450)]}}
    client, item_id, requested = _vk_post_client(
        session_factory,
        tmp_path,
        {"attachments": [photo, video]},
        lambda request: httpx.Response(200, content=b"big", headers={"content-type": "image/jpeg"}),
    )
    with client:
        first = client.get(f"/api/vk-image/{item_id}/0/large")
        second = client.get(f"/api/vk-image/{item_id}/0/large")
        frame = client.get(f"/api/vk-image/{item_id}/1/large")
        missing = client.get(f"/api/vk-image/{item_id}/2/large")
        unknown = client.get("/api/vk-image/999/0/large")

    assert (first.status_code, first.content) == (200, b"big")
    assert (second.status_code, second.content) == (200, b"big")
    assert "max-age" in first.headers["cache-control"]
    assert requested == ["https://sun9-1.userapi.com/l.jpg"]
    assert [path.name for path in (tmp_path / "vk").iterdir()] == [f"{item_id}_0_large.jpg"]
    assert (frame.status_code, missing.status_code, unknown.status_code) == (404, 404, 404)


def test_vk_large_image_refuses_a_foreign_link(
    session_factory: sessionmaker[Session], tmp_path: Path
) -> None:
    """Check the host of the large picture like that of the preview.

    :param session_factory: Session factory of the test database.
    :param tmp_path: Temporary media folder.
    """
    sizes = [{"url": "https://evil.test/a.jpg", "width": 1280}]
    client, item_id, requested = _vk_post_client(
        session_factory,
        tmp_path,
        {"attachments": [{"type": "photo", "photo": {"sizes": sizes}}]},
        lambda request: httpx.Response(200, content=b"x", headers={"content-type": "image/jpeg"}),
    )
    with client:
        response = client.get(f"/api/vk-image/{item_id}/0/large")

    assert response.status_code == 502
    assert requested == []
