"""API routes: feed, item state, sources, folders and events."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Request, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from alpheus import config
from alpheus.api.deps import SessionDep
from alpheus.api.schemas import (
    AdStateOut,
    AdVerdictIn,
    EventCandidateOut,
    EventExclusionIn,
    EventInfo,
    EventLinkIn,
    FeedItemOut,
    FeedPage,
    FeedView,
    FolderIn,
    FolderOut,
    ItemStateIn,
    ItemStateOut,
    MarkReadIn,
    MarkReadOut,
    MutedWordIn,
    MutedWordOut,
    SourceEventsIn,
    SourceLinkOut,
    SourceLinksIn,
    SourceOut,
    SourcePatch,
    SourceStatsOut,
    StatusOut,
)
from alpheus.collection.status import list_status
from alpheus.db.models import FeedItem, Source
from alpheus.events.grouping import (
    EventSummary,
    NotGroupableError,
    event_candidates,
    event_item_ids,
    event_item_ids_of_item,
    events_of_items,
    events_off_source_ids,
    link_item_to_event,
    link_item_to_post,
    post_candidates,
    set_item_excluded,
    set_source_events,
)
from alpheus.feed.ads import is_ad, set_ad_verdict
from alpheus.feed.folders import (
    FolderNameTakenError,
    FolderSummary,
    add_item_to_folder,
    add_source_to_folder,
    create_folder,
    delete_folder,
    folder_ids_by_item,
    folder_ids_by_source,
    list_folder_summaries,
    remove_item_from_folder,
    remove_source_from_folder,
    rename_folder,
    summarize_folder,
)
from alpheus.feed.item_state import mark_items_read, set_item_state
from alpheus.feed.muting import MutedWordError, add_muted, list_muted, muted_by, remove_muted
from alpheus.feed.previews import (
    item_large_previews,
    item_previews,
    vk_large_previews,
    vk_previews,
)
from alpheus.feed.query import (
    FeedFilters,
    FeedRow,
    decode_cursor,
    fetch_feed_page,
    fetch_rows_by_ids,
)
from alpheus.sources.links import add_links
from alpheus.sources.older_posts import OlderPostsError, request_older, status_by_source
from alpheus.sources.service import (
    count_unread,
    list_sources_with_unread,
    set_source_active,
    source_stats,
)
from alpheus.vk.images import VkImageError, download_vk_image, vk_image_path

logger = logging.getLogger(__name__)

router = APIRouter()


def _to_event_info(summary: EventSummary) -> EventInfo:
    """Convert an event with its posts into its API model.

    :param summary: Event with its posts and source titles.
    :return: API model of the event.
    """
    return EventInfo(
        id=summary.event.id,
        title=summary.event.title,
        item_count=summary.event.item_count,
        source_count=summary.event.source_count,
        source_titles=summary.source_titles,
        item_ids=summary.item_ids,
    )


def _to_item_out(
    row: FeedRow, folder_ids: list[int], event: EventSummary | None = None
) -> FeedItemOut:
    """Convert a feed row into its API model.

    :param row: Feed item with its source and state.
    :param folder_ids: Ids of the folders the item is in.
    :param event: Event the item stands for in the grouped feed; ``None`` otherwise.
    :return: API model of the item.
    """
    return FeedItemOut(
        id=row.item.id,
        source_id=row.item.source_id,
        source_title=row.source.title,
        platform=row.source.platform,
        author=row.item.author,
        text=row.item.text,
        url=row.item.url,
        content_type=row.item.content_type,
        published_at=row.item.published_at,
        attachments=row.item.attachments,
        is_read=row.state.is_read if row.state else False,
        is_saved=row.state.is_saved if row.state else False,
        folder_ids=folder_ids,
        is_ad=is_ad(row.ad),
        ad_rule=row.ad.rule if row.ad else None,
        previews=item_previews(
            row.source.platform, row.item.attachments, row.item.raw, row.item.id
        ),
        large_previews=item_large_previews(
            row.source.platform, row.item.attachments, row.item.raw, row.item.id
        ),
        event=_to_event_info(event) if event else None,
    )


def _to_source_out(
    source: Source,
    unread_count: int,
    folder_ids: list[int],
    group_events: bool,
    older_status: str | None,
) -> SourceOut:
    """Convert a source into its API model.

    :param source: Source row.
    :param unread_count: Number of unread items of the source.
    :param folder_ids: Ids of the folders that hold the whole source.
    :param group_events: Whether the source's posts may be grouped into events.
    :param older_status: State of the latest request for older posts, if any.
    :return: API model of the source.
    """
    return SourceOut(
        id=source.id,
        platform=source.platform,
        title=source.title,
        handle=source.handle,
        url=source.url,
        is_active=source.is_active,
        unread_count=unread_count,
        last_collected_at=source.last_collected_at,
        last_error=source.last_error,
        folder_ids=folder_ids,
        group_events=group_events,
        older_status=older_status,
    )


def _source_out(session: Session, source: Source) -> SourceOut:
    """Build the API model of one source with its counts and links.

    :param session: Open database session.
    :param source: Source row.
    :return: API model of the source.
    """
    return _to_source_out(
        source,
        count_unread(session, source.id),
        folder_ids_by_source(session).get(source.id, []),
        source.id not in events_off_source_ids(session),
        status_by_source(session).get(source.id),
    )


def _to_folder_out(summary: FolderSummary) -> FolderOut:
    """Convert a folder with its counts into its API model.

    :param summary: Folder with its counts.
    :return: API model of the folder.
    """
    return FolderOut(
        id=summary.folder.id,
        name=summary.folder.name,
        item_count=summary.item_count,
        source_count=summary.source_count,
        unread_count=summary.unread_count,
    )


@router.get(config.VK_IMAGE_ROUTE + "/{item_id}/{index}")
def get_vk_image(item_id: int, index: int, request: Request, session: SessionDep) -> FileResponse:
    """Serve one preview image of a VK post; the first request downloads it from VK.

    :param item_id: Id of the feed item.
    :param index: Position of the image among the post's previews.
    :param request: Current request; the media folder is in the application state.
    :param session: Database session of the request.
    :return: The image file.
    :raises HTTPException: 404 for an unknown post or image, 502 if VK does not give it.
    """
    return _serve_vk_image(item_id, index, request, session, large=False)


@router.get(config.VK_IMAGE_ROUTE + "/{item_id}/{index}" + config.VK_LARGE_ROUTE)
def get_large_vk_image(
    item_id: int, index: int, request: Request, session: SessionDep
) -> FileResponse:
    """Serve the large picture of one preview of a VK post, for the picture viewer.

    :param item_id: Id of the feed item.
    :param index: Position of the image among the post's previews.
    :param request: Current request; the media folder is in the application state.
    :param session: Database session of the request.
    :return: The image file.
    :raises HTTPException: 404 for an unknown post or image or a video frame, 502 if VK does
        not give it.
    """
    return _serve_vk_image(item_id, index, request, session, large=True)


def _serve_vk_image(
    item_id: int, index: int, request: Request, session: Session, *, large: bool
) -> FileResponse:
    """Serve a stored VK image, downloading it first if needed.

    Only links found in stored posts are fetched, so the routes cannot fetch other addresses.

    :param item_id: Id of the feed item.
    :param index: Position of the image among the post's previews.
    :param request: Current request; the media folder is in the application state.
    :param session: Database session of the request.
    :param large: Serve the large picture, not the preview.
    :return: The image file.
    :raises HTTPException: 404 for an unknown post or image, 502 if VK does not give it.
    """
    item = session.get(FeedItem, item_id)
    source = session.get(Source, item.source_id) if item is not None else None
    find_links = vk_large_previews if large else vk_previews
    links = find_links(item.raw) if source and source.platform == config.PLATFORM_VK else []
    media_dir = request.app.state.media_dir
    if not 0 <= index < len(links) or links[index] is None or media_dir is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="No such VK image")
    path = vk_image_path(media_dir, item_id, index, large=large)
    if not path.exists():
        try:
            download_vk_image(links[index], path, request.app.state.vk_image_transport)
        except VkImageError as err:
            logger.warning("VK image %s: %s", path.name, err)
            raise HTTPException(status.HTTP_502_BAD_GATEWAY, detail=str(err)) from err
    return FileResponse(
        path,
        media_type="image/jpeg",
        headers={"Cache-Control": f"private, max-age={config.VK_IMAGE_BROWSER_CACHE_SECONDS}"},
    )


@router.get("/health")
def health() -> dict[str, str]:
    """Report that the API process is running.

    :return: Fixed status object.
    """
    return {"status": "ok"}


@router.get("/status")
def collector_status(session: SessionDep) -> list[StatusOut]:
    """Return when each part of the collector last ran well or failed.

    :param session: Database session of the request.
    :return: One row per part that has run at least once, by name.
    """
    return [
        StatusOut(
            name=summary.status.name,
            last_success_at=summary.status.last_success_at,
            last_failure_at=summary.status.last_failure_at,
            last_error=summary.status.last_error,
            interval_seconds=summary.status.interval_seconds,
            is_failing=summary.is_failing,
            is_stale=summary.is_stale,
        )
        for summary in list_status(session)
    ]


@router.get("/feed")
def list_feed(
    session: SessionDep,
    view: FeedView = FeedView.ALL,
    platform: str | None = None,
    source_id: int | None = None,
    content_type: str | None = None,
    folder_id: int | None = None,
    show_ads: bool = False,
    group_events: bool = False,
    events_only: bool = False,
    show_muted: bool = False,
    q: Annotated[str | None, Query(max_length=config.SEARCH_QUERY_MAX_LENGTH)] = None,
    cursor: str | None = None,
    limit: Annotated[
        int, Query(ge=1, le=config.FEED_PAGE_SIZE_MAX)
    ] = config.FEED_PAGE_SIZE_DEFAULT,
) -> FeedPage:
    """Return one page of the feed, newest first.

    :param session: Database session of the request.
    :param view: All items, only unread ones or only saved ones.
    :param platform: Keep only items of this platform.
    :param source_id: Keep only items of this source.
    :param content_type: Keep only items of this content type.
    :param folder_id: Keep only items in this folder.
    :param show_ads: Include ads; Saved and posts put in a folder by hand always include
        them.
    :param group_events: Show one card per event; ignored in a single source's feed.
    :param events_only: Show only events (one card each), no single posts.
    :param show_muted: Include posts with a muted word; Saved and posts put in a folder by
        hand always include them.
    :param q: Text that the item must contain.
    :param cursor: ``next_cursor`` of the previous page; omit for the first page.
    :param limit: Largest number of items in the page.
    :return: The page and the cursor of the next one.
    :raises HTTPException: 400 if the cursor is not valid.
    """
    after = None
    if cursor is not None:
        try:
            after = decode_cursor(cursor)
        except ValueError as err:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(err)) from err

    filters = FeedFilters(
        view=view.value,
        platform=platform,
        source_id=source_id,
        content_type=content_type,
        query=(q or "").strip() or None,
        folder_id=folder_id,
        show_ads=show_ads,
        group_events=(group_events or events_only) and source_id is None,
        events_only=events_only,
        show_muted=show_muted,
    )
    rows, next_cursor = fetch_feed_page(session, filters, after=after, limit=limit)
    item_ids = [row.item.id for row in rows]
    folders = folder_ids_by_item(session, item_ids)
    events = events_of_items(session, item_ids) if filters.group_events else {}
    muted = muted_by(session, item_ids)
    items = []
    for row in rows:
        item = _to_item_out(row, folders.get(row.item.id, []), events.get(row.item.id))
        item.muted_by = muted.get(row.item.id)
        items.append(item)
    return FeedPage(items=items, next_cursor=next_cursor)


@router.get("/muted-words")
def list_muted_words(session: SessionDep) -> list[MutedWordOut]:
    """Return the muted words with the number of stored posts each one hides.

    :param session: Database session of the request.
    :return: The words in the order they were added.
    """
    return [
        MutedWordOut(id=word.id, phrase=word.phrase, hidden_count=hidden)
        for word, hidden in list_muted(session)
    ]


@router.post("/muted-words", status_code=status.HTTP_201_CREATED)
def mute_word(payload: MutedWordIn, session: SessionDep) -> MutedWordOut:
    """Mute a word or phrase: posts with it in any form are hidden like ads.

    :param payload: The word or phrase.
    :param session: Database session of the request.
    :return: The stored word with the number of posts it hides.
    :raises HTTPException: 409 if it has no words or is muted already.
    """
    try:
        word = add_muted(session, payload.phrase)
    except MutedWordError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(err)) from err
    session.commit()
    hidden = dict((entry.id, count) for entry, count in list_muted(session))
    return MutedWordOut(id=word.id, phrase=word.phrase, hidden_count=hidden.get(word.id, 0))


@router.delete("/muted-words/{word_id}", status_code=status.HTTP_204_NO_CONTENT)
def unmute_word(word_id: int, session: SessionDep) -> None:
    """Unmute a word.

    :param word_id: Id of the muted word.
    :param session: Database session of the request.
    :raises HTTPException: 404 if it does not exist.
    """
    try:
        remove_muted(session, word_id)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()


@router.put("/items/{item_id}/event-exclusion", status_code=status.HTTP_204_NO_CONTENT)
def update_event_exclusion(
    item_id: int, payload: EventExclusionIn, request: Request, session: SessionDep
) -> None:
    """Take a post out of events for good, or let it be grouped again.

    :param item_id: Id of the post.
    :param payload: Whether the post is kept out.
    :param request: Current request; the vector key is stored in the application state.
    :param session: Database session of the request.
    :raises HTTPException: 404 if the post does not exist.
    """
    try:
        set_item_excluded(session, item_id, payload.excluded, request.app.state.events_key)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()


@router.get("/items/{item_id}/event-candidates")
def list_event_candidates(
    item_id: int, request: Request, session: SessionDep
) -> list[EventCandidateOut]:
    """Return the events a post could be added to and the posts in no event it could start
    one with, the most similar first.

    :param item_id: Id of the post.
    :param request: Current request; the vector key is stored in the application state.
    :param session: Database session of the request.
    :return: The events and posts with the post's similarity to each.
    :raises HTTPException: 404 if the post does not exist, 409 if it cannot join events.
    """
    key = request.app.state.events_key
    try:
        events = event_candidates(session, item_id, key)
        posts = post_candidates(session, item_id, key)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    except NotGroupableError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(err)) from err
    candidates = [
        EventCandidateOut(
            event_id=summary.event.id,
            item_id=None,
            title=summary.event.title,
            item_count=summary.event.item_count,
            source_titles=summary.source_titles,
            similarity=round(similarity, 3),
        )
        for summary, similarity in events
    ] + [
        EventCandidateOut(
            event_id=None,
            item_id=post.item_id,
            title=post.title,
            item_count=1,
            source_titles=[post.source_title],
            similarity=round(similarity, 3),
        )
        for post, similarity in posts
    ]
    candidates.sort(key=lambda candidate: candidate.similarity, reverse=True)
    return candidates[: config.EVENTS_CANDIDATE_LIMIT]


@router.put("/items/{item_id}/event", status_code=status.HTTP_204_NO_CONTENT)
def add_item_to_event(
    item_id: int, payload: EventLinkIn, request: Request, session: SessionDep
) -> None:
    """Add a post to an event, or start an event with a post in no event.

    The choice outlives the hourly rebuilds.

    :param item_id: Id of the post.
    :param payload: The event or the other post.
    :param request: Current request; the vector key is stored in the application state.
    :param session: Database session of the request.
    :raises HTTPException: 404 if a post or the event does not exist, 409 if a post
        cannot join events.
    """
    key = request.app.state.events_key
    try:
        if payload.event_id is not None:
            link_item_to_event(session, item_id, payload.event_id, key)
        else:
            link_item_to_post(session, item_id, payload.item_id, key)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    except NotGroupableError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(err)) from err
    session.commit()


@router.get("/events/{event_id}")
def list_event_items(event_id: int, session: SessionDep) -> list[FeedItemOut]:
    """Return all posts of an event, newest first, whatever the feed filters are.

    :param event_id: Id of the event.
    :param session: Database session of the request.
    :return: The posts.
    :raises HTTPException: 404 if the event does not exist.
    """
    try:
        item_ids = event_item_ids(session, event_id)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    folders = folder_ids_by_item(session, item_ids)
    return [
        _to_item_out(row, folders.get(row.item.id, []))
        for row in fetch_rows_by_ids(session, item_ids)
    ]


@router.get("/items/{item_id}/event-posts")
def list_item_event_posts(item_id: int, session: SessionDep) -> list[FeedItemOut]:
    """Return all posts of the event a post belongs to now, newest first.

    An event gets a new id when a rebuild changes its posts (each hour and after each manual
    change), so a page that stays open asks by the post instead of by the event id it loaded.

    :param item_id: Id of the post.
    :param session: Database session of the request.
    :return: The posts; empty when the post is in no event now.
    :raises HTTPException: 404 if the post does not exist.
    """
    if session.get(FeedItem, item_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=f"Item {item_id} not found")
    item_ids = event_item_ids_of_item(session, item_id)
    folders = folder_ids_by_item(session, item_ids)
    return [
        _to_item_out(row, folders.get(row.item.id, []))
        for row in fetch_rows_by_ids(session, item_ids)
    ]


@router.put("/items/{item_id}/state")
def update_item_state(item_id: int, payload: ItemStateIn, session: SessionDep) -> ItemStateOut:
    """Change the read and saved flags of one item.

    :param item_id: Id of the feed item.
    :param payload: Flags to change.
    :param session: Database session of the request.
    :return: State of the item after the change.
    :raises HTTPException: 404 if the item does not exist.
    """
    try:
        state = set_item_state(
            session, item_id, is_read=payload.is_read, is_saved=payload.is_saved
        )
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()
    return ItemStateOut(item_id=state.item_id, is_read=state.is_read, is_saved=state.is_saved)


@router.put("/items/{item_id}/ad")
def update_ad_verdict(item_id: int, payload: AdVerdictIn, session: SessionDep) -> AdStateOut:
    """Record whether the reader considers an item an ad; this overrules the rules.

    :param item_id: Id of the feed item.
    :param payload: The reader's verdict.
    :param session: Database session of the request.
    :return: Ad status of the item after the change.
    :raises HTTPException: 404 if the item does not exist.
    """
    try:
        flag = set_ad_verdict(session, item_id, payload.is_ad)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()
    return AdStateOut(item_id=item_id, is_ad=is_ad(flag), rule=flag.rule)


@router.post("/items/mark-read")
def mark_read(payload: MarkReadIn, session: SessionDep) -> MarkReadOut:
    """Mark several items as read; unknown ids are ignored.

    :param payload: Ids of the items.
    :param session: Database session of the request.
    :return: Number of items whose state changed.
    """
    updated = mark_items_read(session, payload.ids)
    session.commit()
    return MarkReadOut(updated=updated)


@router.get("/sources")
def list_sources(session: SessionDep) -> list[SourceOut]:
    """Return all sources with their unread counts.

    :param session: Database session of the request.
    :return: Sources ordered by title.
    """
    folders = folder_ids_by_source(session)
    events_off = events_off_source_ids(session)
    older = status_by_source(session)
    return [
        _to_source_out(
            source,
            unread_count,
            folders.get(source.id, []),
            source.id not in events_off,
            older.get(source.id),
        )
        for source, unread_count in list_sources_with_unread(session)
    ]


@router.post("/sources")
async def add_sources_by_link(payload: SourceLinksIn, request: Request) -> list[SourceLinkOut]:
    """Add Telegram channels and VK communities by link and switch them on.

    A Telegram channel gets its name and posts from the collector within a minute.

    :param payload: The pasted links.
    :param request: The request; gives the session factory and the VK client opener.
    :return: One result per non-empty link, in the given order.
    """
    results = await add_links(
        request.app.state.session_factory,
        payload.links,
        request.app.state.open_vk,
        request.app.state.rss_transport,
        request.app.state.feed_proxy,
    )
    return [
        SourceLinkOut(
            link=result.link,
            ok=result.ok,
            message=result.message,
            platform=result.platform,
            title=result.title,
        )
        for result in results
    ]


@router.patch("/sources/{source_id}")
def update_source(source_id: int, payload: SourcePatch, session: SessionDep) -> SourceOut:
    """Switch the collection of a source on or off.

    :param source_id: Id of the source.
    :param payload: New value of the flag.
    :param session: Database session of the request.
    :return: The changed source.
    :raises HTTPException: 404 if the source does not exist.
    """
    try:
        source = set_source_active(session, source_id, payload.is_active)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()
    return _source_out(session, source)


@router.post("/sources/{source_id}/older")
def ask_older_posts(source_id: int, session: SessionDep) -> SourceOut:
    """Ask the collector for older posts of a Telegram channel or VK community.

    :param source_id: Id of the source.
    :param session: Database session of the request.
    :return: The source with its request state.
    :raises HTTPException: 404 if the source does not exist; 409 if it cannot give older
        posts.
    """
    try:
        request_older(session, source_id)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    except OlderPostsError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(err)) from err
    session.commit()
    return _source_out(session, session.get(Source, source_id))


@router.get("/sources/{source_id}/stats")
def get_source_stats(source_id: int, session: SessionDep) -> SourceStatsOut:
    """Return the post counts of a source for its channel page.

    :param source_id: Id of the source.
    :param session: Database session of the request.
    :return: The counts.
    :raises HTTPException: 404 if the source does not exist.
    """
    try:
        stats = source_stats(session, source_id, datetime.now(UTC))
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    return SourceStatsOut(
        source_id=source_id,
        post_count=stats.post_count,
        recent_post_count=stats.recent_post_count,
        recent_days=config.SOURCE_STATS_RECENT_DAYS,
        last_post_at=stats.last_post_at,
    )


@router.put("/sources/{source_id}/events")
def update_source_events(
    source_id: int, payload: SourceEventsIn, request: Request, session: SessionDep
) -> SourceOut:
    """Let a source's posts be grouped into events or keep them out; events are rebuilt.

    :param source_id: Id of the source.
    :param payload: New value of the switch.
    :param request: Current request; the vector key is stored in the application state.
    :param session: Database session of the request.
    :return: The changed source.
    :raises HTTPException: 404 if the source does not exist.
    """
    try:
        set_source_events(session, source_id, payload.enabled, request.app.state.events_key)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()
    return _source_out(session, session.get(Source, source_id))


@router.get("/folders")
def list_folders(session: SessionDep) -> list[FolderOut]:
    """Return all folders with their counts.

    :param session: Database session of the request.
    :return: Folders ordered by name.
    """
    return [_to_folder_out(summary) for summary in list_folder_summaries(session)]


@router.post("/folders", status_code=status.HTTP_201_CREATED)
def add_folder(payload: FolderIn, session: SessionDep) -> FolderOut:
    """Create an empty folder.

    :param payload: Name of the folder.
    :param session: Database session of the request.
    :return: The new folder.
    :raises HTTPException: 409 if another folder has the same name.
    """
    try:
        folder = create_folder(session, payload.name)
    except FolderNameTakenError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(err)) from err
    session.commit()
    return _to_folder_out(summarize_folder(session, folder))


@router.patch("/folders/{folder_id}")
def update_folder(folder_id: int, payload: FolderIn, session: SessionDep) -> FolderOut:
    """Rename a folder.

    :param folder_id: Id of the folder.
    :param payload: New name.
    :param session: Database session of the request.
    :return: The renamed folder.
    :raises HTTPException: 404 if the folder does not exist, 409 if the name is taken.
    """
    try:
        folder = rename_folder(session, folder_id, payload.name)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    except FolderNameTakenError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(err)) from err
    session.commit()
    return _to_folder_out(summarize_folder(session, folder))


@router.delete("/folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove_folder(folder_id: int, session: SessionDep) -> None:
    """Delete a folder; its items and sources stay in the feed.

    :param folder_id: Id of the folder.
    :param session: Database session of the request.
    :raises HTTPException: 404 if the folder does not exist.
    """
    try:
        delete_folder(session, folder_id)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()


@router.put("/folders/{folder_id}/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def put_item_in_folder(folder_id: int, item_id: int, session: SessionDep) -> None:
    """Put an item into a folder; repeating the request changes nothing.

    :param folder_id: Id of the folder.
    :param item_id: Id of the feed item.
    :param session: Database session of the request.
    :raises HTTPException: 404 if the folder or the item does not exist.
    """
    try:
        add_item_to_folder(session, folder_id, item_id)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()


@router.delete("/folders/{folder_id}/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def take_item_from_folder(folder_id: int, item_id: int, session: SessionDep) -> None:
    """Take an item out of a folder; an item not in it is ignored.

    :param folder_id: Id of the folder.
    :param item_id: Id of the feed item.
    :param session: Database session of the request.
    :raises HTTPException: 404 if the folder does not exist.
    """
    try:
        remove_item_from_folder(session, folder_id, item_id)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()


@router.put(
    "/folders/{folder_id}/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT
)
def put_source_in_folder(folder_id: int, source_id: int, session: SessionDep) -> None:
    """Put a whole source into a folder; repeating the request changes nothing.

    :param folder_id: Id of the folder.
    :param source_id: Id of the source.
    :param session: Database session of the request.
    :raises HTTPException: 404 if the folder or the source does not exist.
    """
    try:
        add_source_to_folder(session, folder_id, source_id)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()


@router.delete(
    "/folders/{folder_id}/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT
)
def take_source_from_folder(folder_id: int, source_id: int, session: SessionDep) -> None:
    """Take a source out of a folder; posts put in by hand stay, a missing source is ignored.

    :param folder_id: Id of the folder.
    :param source_id: Id of the source.
    :param session: Database session of the request.
    :raises HTTPException: 404 if the folder does not exist.
    """
    try:
        remove_source_from_folder(session, folder_id, source_id)
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(err)) from err
    session.commit()
