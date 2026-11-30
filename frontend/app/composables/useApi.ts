import type {
  CollectorStatus,
  EventCandidate,
  FeedItem,
  FeedPage,
  FeedRequest,
  Folder,
  ItemState,
  MutedWord,
  Source,
  SourceLinkResult,
  SourceStats,
} from '~/types/feed'

// The backend accepts at most this many ids in one "mark as read" request
// (MARK_READ_MAX_IDS in backend/alpheus/config.py).
const MARK_READ_CHUNK = 500

export function useApi() {
  const api = $fetch.create({ baseURL: useRuntimeConfig().public.apiBase })

  function fetchFeed(request: FeedRequest): Promise<FeedPage> {
    // Only set filters are sent: an empty value would fail the backend validation.
    const query: Record<string, string | number> = { view: request.view }
    if (request.platform) query.platform = request.platform
    if (request.sourceId !== null) query.source_id = request.sourceId
    if (request.folderId !== null) query.folder_id = request.folderId
    if (request.showAds) query.show_ads = 'true'
    if (request.showMuted) query.show_muted = 'true'
    if (request.groupEvents) query.group_events = 'true'
    if (request.eventsOnly) query.events_only = 'true'
    if (request.query) query.q = request.query
    if (request.cursor) query.cursor = request.cursor
    return api<FeedPage>('/feed', { query })
  }

  function fetchSources(): Promise<Source[]> {
    return api<Source[]>('/sources')
  }

  function setItemState(
    itemId: number,
    change: { is_read?: boolean, is_saved?: boolean },
  ): Promise<ItemState> {
    return api<ItemState>(`/items/${itemId}/state`, { method: 'PUT', body: change })
  }

  // keepalive: the request is also sent when the tab hides or closes, so posts that just
  // scrolled past are not lost (the batch is a few kilobytes, under the browser's limit).
  async function markRead(ids: number[]): Promise<void> {
    for (let start = 0; start < ids.length; start += MARK_READ_CHUNK) {
      await api('/items/mark-read', {
        method: 'POST',
        body: { ids: ids.slice(start, start + MARK_READ_CHUNK) },
        keepalive: true,
      })
    }
  }

  function setSourceActive(sourceId: number, isActive: boolean): Promise<Source> {
    return api<Source>(`/sources/${sourceId}`, { method: 'PATCH', body: { is_active: isActive } })
  }

  // Adds Telegram channels and VK communities by link and switches them on.
  function addSourceLinks(links: string[]): Promise<SourceLinkResult[]> {
    return api<SourceLinkResult[]>('/sources', { method: 'POST', body: { links } })
  }

  // Asks the collector for older posts of a Telegram channel or VK community.
  function askOlderPosts(sourceId: number): Promise<Source> {
    return api<Source>(`/sources/${sourceId}/older`, { method: 'POST' })
  }

  function setSourceEvents(sourceId: number, enabled: boolean): Promise<Source> {
    return api<Source>(`/sources/${sourceId}/events`, { method: 'PUT', body: { enabled } })
  }

  // Asked by a post of the event: event ids change at every rebuild (each hour), post ids stay.
  function fetchEventItems(itemId: number): Promise<FeedItem[]> {
    return api<FeedItem[]>(`/items/${itemId}/event-posts`)
  }

  async function setEventExclusion(itemId: number, excluded: boolean): Promise<void> {
    await api(`/items/${itemId}/event-exclusion`, { method: 'PUT', body: { excluded } })
  }

  function fetchEventCandidates(itemId: number): Promise<EventCandidate[]> {
    return api<EventCandidate[]>(`/items/${itemId}/event-candidates`)
  }

  // Adds a post to an event, or starts an event with a post in no event.
  async function addItemToEvent(
    itemId: number,
    target: { event_id: number } | { item_id: number },
  ): Promise<void> {
    await api(`/items/${itemId}/event`, { method: 'PUT', body: target })
  }

  function fetchStatus(): Promise<CollectorStatus[]> {
    return api<CollectorStatus[]>('/status')
  }

  function setAdVerdict(itemId: number, isAd: boolean): Promise<{ is_ad: boolean }> {
    return api<{ is_ad: boolean }>(`/items/${itemId}/ad`, { method: 'PUT', body: { is_ad: isAd } })
  }

  function fetchSourceStats(sourceId: number): Promise<SourceStats> {
    return api<SourceStats>(`/sources/${sourceId}/stats`)
  }

  function fetchMutedWords(): Promise<MutedWord[]> {
    return api<MutedWord[]>('/muted-words')
  }

  function addMutedWord(phrase: string): Promise<MutedWord> {
    return api<MutedWord>('/muted-words', { method: 'POST', body: { phrase } })
  }

  async function removeMutedWord(wordId: number): Promise<void> {
    await api(`/muted-words/${wordId}`, { method: 'DELETE' })
  }

  function fetchFolders(): Promise<Folder[]> {
    return api<Folder[]>('/folders')
  }

  function createFolder(name: string): Promise<Folder> {
    return api<Folder>('/folders', { method: 'POST', body: { name } })
  }

  function renameFolder(folderId: number, name: string): Promise<Folder> {
    return api<Folder>(`/folders/${folderId}`, { method: 'PATCH', body: { name } })
  }

  async function deleteFolder(folderId: number): Promise<void> {
    await api(`/folders/${folderId}`, { method: 'DELETE' })
  }

  async function setItemInFolder(folderId: number, itemId: number, inFolder: boolean): Promise<void> {
    await api(`/folders/${folderId}/items/${itemId}`, { method: inFolder ? 'PUT' : 'DELETE' })
  }

  async function setSourceInFolder(
    folderId: number,
    sourceId: number,
    inFolder: boolean,
  ): Promise<void> {
    await api(`/folders/${folderId}/sources/${sourceId}`, { method: inFolder ? 'PUT' : 'DELETE' })
  }

  return {
    fetchFeed,
    fetchSources,
    askOlderPosts,
    setItemState,
    markRead,
    setSourceActive,
    addSourceLinks,
    setSourceEvents,
    fetchEventItems,
    fetchStatus,
    setEventExclusion,
    fetchEventCandidates,
    addItemToEvent,
    setAdVerdict,
    fetchSourceStats,
    fetchMutedWords,
    addMutedWord,
    removeMutedWord,
    fetchFolders,
    createFolder,
    renameFolder,
    deleteFolder,
    setItemInFolder,
    setSourceInFolder,
  }
}
