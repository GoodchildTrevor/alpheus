"""Tests of the folder API: folders, items and sources in folders, the folder feed."""

from __future__ import annotations

from factories import add_item, add_source
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from alpheus.db.models import AdFlag, Source


def _texts(response_json: dict) -> list[str]:
    """Return the texts of the items in a feed response, in order.

    :param response_json: Body of a ``GET /api/feed`` response.
    :return: Item texts.
    """
    return [item["text"] for item in response_json["items"]]


def _create(api_client: TestClient, name: str) -> dict:
    """Create a folder and return its body.

    :param api_client: API test client.
    :param name: Folder name.
    :return: Body of the ``POST /api/folders`` response.
    """
    response = api_client.post("/api/folders", json={"name": name})
    assert response.status_code == 201
    return response.json()


def test_create_rename_and_list_folders(api_client: TestClient) -> None:
    """Create folders, rename one and list them sorted without regard to case.

    :param api_client: API test client.
    """
    history = _create(api_client, "  история ")
    _create(api_client, "Music")
    assert history["name"] == "история"
    assert history["item_count"] == 0

    response = api_client.patch(f"/api/folders/{history['id']}", json={"name": "Кино"})

    assert response.status_code == 200
    assert response.json()["name"] == "Кино"
    assert [folder["name"] for folder in api_client.get("/api/folders").json()] == [
        "Music",
        "Кино",
    ]


def test_folder_names_must_be_unique_and_not_blank(api_client: TestClient) -> None:
    """Reject a taken name in any letter case and a name of spaces only.

    :param api_client: API test client.
    """
    first = _create(api_client, "Кино")
    second = _create(api_client, "Музыка")

    assert api_client.post("/api/folders", json={"name": "кино"}).status_code == 409
    assert api_client.post("/api/folders", json={"name": "   "}).status_code == 422
    assert (
        api_client.patch(f"/api/folders/{second['id']}", json={"name": "КИНО"}).status_code
        == 409
    )
    # Renaming a folder to its own name in another case is allowed.
    assert (
        api_client.patch(f"/api/folders/{first['id']}", json={"name": "кино"}).status_code
        == 200
    )


def test_items_in_several_folders(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Put one item into two folders, filter the feed by folder and take it out again.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session, external_id="100")
        first = add_item(session, source, "1", minutes_ago=1, text="first")
        second = add_item(session, source, "2", minutes_ago=2, text="second")
    music = _create(api_client, "Music")
    later = _create(api_client, "Later")

    # The last pair repeats on purpose: putting an item in twice changes nothing.
    pairs = [
        (music["id"], first.id),
        (later["id"], first.id),
        (later["id"], second.id),
        (later["id"], second.id),
    ]
    for folder_id, item_id in pairs:
        response = api_client.put(f"/api/folders/{folder_id}/items/{item_id}")
        assert response.status_code == 204

    feed = api_client.get("/api/feed").json()["items"]
    assert {item["text"]: item["folder_ids"] for item in feed} == {
        "first": sorted([music["id"], later["id"]]),
        "second": [later["id"]],
    }
    later_feed = api_client.get("/api/feed", params={"folder_id": later["id"]}).json()
    assert _texts(later_feed) == ["first", "second"]
    folders = api_client.get("/api/folders").json()
    assert {folder["name"]: folder["item_count"] for folder in folders} == {"Later": 2, "Music": 1}

    response = api_client.delete(f"/api/folders/{later['id']}/items/{first.id}")

    assert response.status_code == 204
    later_feed = api_client.get("/api/feed", params={"folder_id": later["id"]}).json()
    assert _texts(later_feed) == ["second"]


def test_deleting_a_folder_keeps_its_items(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Delete a folder: the folder and its links go, the items stay in the feed.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session, external_id="100")
        item = add_item(session, source, "1", minutes_ago=1, text="kept")
    folder = _create(api_client, "Music")
    api_client.put(f"/api/folders/{folder['id']}/items/{item.id}")

    assert api_client.delete(f"/api/folders/{folder['id']}").status_code == 204

    assert api_client.get("/api/folders").json() == []
    feed = api_client.get("/api/feed").json()["items"]
    assert [(entry["text"], entry["folder_ids"]) for entry in feed] == [("kept", [])]
    # A new folder with the same name starts empty.
    assert _create(api_client, "Music")["item_count"] == 0


def test_folder_feed_keeps_items_of_switched_off_sources(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Show the items of a switched-off source in a folder, as in Saved.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        muted = add_source(session, external_id="200", title="Muted", handle="muted")
        item = add_item(session, muted, "1", minutes_ago=1, text="in folder")
    folder = _create(api_client, "Later")
    api_client.put(f"/api/folders/{folder['id']}/items/{item.id}")
    api_client.patch(f"/api/sources/{muted.id}", json={"is_active": False})

    assert _texts(api_client.get("/api/feed").json()) == []
    assert _texts(api_client.get("/api/feed", params={"folder_id": folder["id"]}).json()) == [
        "in folder"
    ]


def test_unknown_folder_or_item_is_404(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Answer 404 for a folder or an item that does not exist.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        source = add_source(session, external_id="100")
        item = add_item(session, source, "1", minutes_ago=1)
    folder = _create(api_client, "Music")

    assert api_client.patch("/api/folders/999", json={"name": "X"}).status_code == 404
    assert api_client.delete("/api/folders/999").status_code == 404
    assert api_client.put(f"/api/folders/999/items/{item.id}").status_code == 404
    assert api_client.put(f"/api/folders/{folder['id']}/items/999").status_code == 404
    assert api_client.delete(f"/api/folders/999/items/{item.id}").status_code == 404


def _flag_as_ad(session_factory: sessionmaker[Session], item_id: int) -> None:
    """Mark an item as an ad by the erid rule.

    :param session_factory: Session factory of the test database.
    :param item_id: Id of the feed item.
    """
    with session_factory() as session:
        session.add(AdFlag(item_id=item_id, rule="erid"))
        session.commit()


def test_whole_source_in_folder(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Show every post of a source in the folder, new ones too, next to posts put in by hand.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        jobs = add_source(session, external_id="100", title="Jobs", handle="jobs")
        other = add_source(session, external_id="200", title="Other", handle="other")
        add_item(session, jobs, "1", minutes_ago=3, text="job one")
        add_item(session, other, "1", minutes_ago=2, text="other one")
        picked = add_item(session, other, "2", minutes_ago=1, text="picked by hand")
    work = _create(api_client, "Work")

    # The second request repeats on purpose: putting a source in twice changes nothing.
    for _ in range(2):
        response = api_client.put(f"/api/folders/{work['id']}/sources/{jobs.id}")
        assert response.status_code == 204
    api_client.put(f"/api/folders/{work['id']}/items/{picked.id}")
    # A post collected after the source was put in the folder is in the folder too.
    with session_factory() as session:
        add_item(session, session.get(Source, jobs.id), "2", minutes_ago=0, text="job two")

    folder_feed = api_client.get("/api/feed", params={"folder_id": work["id"]}).json()
    assert _texts(folder_feed) == ["job two", "picked by hand", "job one"]
    sources = api_client.get("/api/sources").json()
    assert {source["title"]: source["folder_ids"] for source in sources} == {
        "Jobs": [work["id"]],
        "Other": [],
    }
    (summary,) = api_client.get("/api/folders").json()
    assert (summary["item_count"], summary["source_count"], summary["unread_count"]) == (1, 1, 3)
    unread_feed = api_client.get(
        "/api/feed", params={"folder_id": work["id"], "view": "unread"}
    ).json()
    assert len(unread_feed["items"]) == 3

    response = api_client.delete(f"/api/folders/{work['id']}/sources/{jobs.id}")

    assert response.status_code == 204
    folder_feed = api_client.get("/api/feed", params={"folder_id": work["id"]}).json()
    assert _texts(folder_feed) == ["picked by hand"]


def test_folder_hides_ads_of_its_sources_but_keeps_ads_put_in_by_hand(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Hide the ads of a folder's sources unless asked; keep an ad the reader put in.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        jobs = add_source(session, external_id="100", title="Jobs", handle="jobs")
        other = add_source(session, external_id="200", title="Other", handle="other")
        add_item(session, jobs, "1", minutes_ago=3, text="job")
        source_ad = add_item(session, jobs, "2", minutes_ago=2, text="source ad")
        picked_ad = add_item(session, other, "1", minutes_ago=1, text="picked ad")
    _flag_as_ad(session_factory, source_ad.id)
    _flag_as_ad(session_factory, picked_ad.id)
    work = _create(api_client, "Work")
    api_client.put(f"/api/folders/{work['id']}/sources/{jobs.id}")
    api_client.put(f"/api/folders/{work['id']}/items/{picked_ad.id}")

    hidden = api_client.get("/api/feed", params={"folder_id": work["id"]}).json()
    shown = api_client.get(
        "/api/feed", params={"folder_id": work["id"], "show_ads": True}
    ).json()

    assert _texts(hidden) == ["picked ad", "job"]
    assert _texts(shown) == ["picked ad", "source ad", "job"]
    assert api_client.get("/api/folders").json()[0]["unread_count"] == 2


def test_deleting_a_folder_frees_its_sources(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Delete a folder with a source in it: the source stays and is in no folder.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        jobs = add_source(session, external_id="100", title="Jobs", handle="jobs")
    work = _create(api_client, "Work")
    api_client.put(f"/api/folders/{work['id']}/sources/{jobs.id}")

    assert api_client.delete(f"/api/folders/{work['id']}").status_code == 204

    assert [source["folder_ids"] for source in api_client.get("/api/sources").json()] == [[]]
    assert _create(api_client, "Work")["source_count"] == 0


def test_unknown_folder_or_source_is_404(
    api_client: TestClient, session_factory: sessionmaker[Session]
) -> None:
    """Answer 404 when putting a source into a missing folder or a missing source anywhere.

    :param api_client: API test client.
    :param session_factory: Session factory of the test database.
    """
    with session_factory() as session:
        jobs = add_source(session, external_id="100", title="Jobs", handle="jobs")
    work = _create(api_client, "Work")

    assert api_client.put(f"/api/folders/999/sources/{jobs.id}").status_code == 404
    assert api_client.put(f"/api/folders/{work['id']}/sources/999").status_code == 404
    assert api_client.delete(f"/api/folders/999/sources/{jobs.id}").status_code == 404
