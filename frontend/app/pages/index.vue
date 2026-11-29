<script setup lang="ts">
import type { FeedItem, FeedView, Folder, Source } from '~/types/feed'
import { showStoredState } from '~/utils/checkbox'
import { safeLink } from '~/utils/text'

const VIEW_TITLES: Record<FeedView, string> = {
  all: 'All posts',
  unread: 'Unread',
  saved: 'Saved',
}
// The switch above the feed: it changes which posts are shown and keeps the open folder,
// channel or platform. The sidebar rows of the same names open the whole feed instead.
const VIEW_TABS: { id: FeedView, label: string }[] = [
  { id: 'all', label: 'All' },
  { id: 'unread', label: 'Unread' },
  { id: 'saved', label: 'Saved' },
]

// Posts that scrolled past are sent as read together, at most this often (milliseconds).
const SCROLL_READ_FLUSH_MS = 3000
// Largest batch POST /api/items/mark-read accepts.
const MARK_READ_BATCH = 500
// Browser storage key of the "Mark read on scroll" switch.
const SCROLL_READ_SETTING_KEY = 'alpheus.markReadOnScroll'
// Browser storage key of the "Show ads" switch.
const SHOW_ADS_SETTING_KEY = 'alpheus.showAds'
// Browser storage key of the "Show muted" switch.
const SHOW_MUTED_SETTING_KEY = 'alpheus.showMuted'
// Unread counts (sidebar, tab title) are read again this often, so posts collected while
// the page stays open show up (milliseconds).
const COUNTS_REFRESH_MS = 5 * 60_000
// Browser storage key of the "Group by events" switch.
const GROUP_EVENTS_SETTING_KEY = 'alpheus.groupEvents'

const api = useApi()

const view = ref<FeedView>('all')
// At most one of the three is set: a platform, a single source or a folder.
const platform = ref<string | null>(null)
const sourceId = ref<number | null>(null)
const folderId = ref<number | null>(null)
const folders = ref<Folder[]>([])
// Ads are hidden unless the reader asks for them; Saved and posts put in a folder by hand
// always show them.
const showAds = ref(false)
// Posts with a muted word are hidden the same way, unless the reader asks for them.
const showMuted = ref(false)
// One card per event (posts of several channels about one thing); off by default.
const groupEvents = ref(false)
// The "Events" list: only events, one card each. A scope like a folder.
const eventsOnly = ref(false)
const searchInput = ref('')
const searchQuery = ref('')
const items = ref<FeedItem[]>([])
const nextCursor = ref<string | null>(null)
const loading = ref(false)
const errorMessage = ref<string | null>(null)
// Only a failed feed page hides the feed-end box; other failed requests (counts, "Load
// older") show their error without taking the box and its buttons away.
const feedFailed = ref(false)
const sources = ref<Source[]>([])
const managing = ref(false)
const sentinel = ref<HTMLElement | null>(null)

// Every feed request gets a number. A response is dropped when a newer request exists,
// so a slow answer cannot overwrite the feed of a filter chosen later.
let latestRequest = 0
let observer: IntersectionObserver | null = null

// Reading by scrolling: a post counts as read once it has been on screen and then left it
// through the top. Posts that render above the screen without being seen stay unread.
const markOnScroll = ref(true)
const seenIds = new Set<number>()
const pendingReadIds = new Set<number>()
// Posts the reader marked unread by hand; scrolling never marks them read again.
const keptUnreadIds = new Set<number>()
let readObserver: IntersectionObserver | null = null
let flushTimer: ReturnType<typeof setInterval> | null = null
let countsTimer: ReturnType<typeof setInterval> | null = null

const activeSource = computed(
  () => sources.value.find(source => source.id === sourceId.value) ?? null,
)
const activeFolder = computed(
  () => folders.value.find(folder => folder.id === folderId.value) ?? null,
)
// Channels whose posts all belong to the open folder.
const folderSources = computed(() =>
  folderId.value === null
    ? []
    : sources.value.filter(source => source.folder_ids.includes(folderId.value as number)),
)
const heading = computed(() => {
  const title = VIEW_TITLES[view.value]
  if (eventsOnly.value) return `Events · ${title}`
  if (activeFolder.value) return `${activeFolder.value.name} · ${title}`
  if (activeSource.value) return `${activeSource.value.title} · ${title}`
  if (platform.value) return `${platformName(platform.value)} · ${title}`
  return title
})
const unreadShown = computed(() => items.value.filter(item => !item.is_read))

// Unread posts of the switched-on sources (ads not counted), shown in the browser tab title.
const totalUnread = computed(() =>
  sources.value
    .filter(source => source.is_active)
    .reduce((sum, source) => sum + source.unread_count, 0),
)
useHead({ title: computed(() => (totalUnread.value ? `(${totalUnread.value}) Alpheus` : 'Alpheus')) })

// Phone layout: the sidebar is a menu that slides in, search hides behind an icon and the
// feed switches move into the menu.
const narrow = useNarrowScreen()
const menuOpen = ref(false)
const searchOpen = ref(false)

// Picking what to read closes the menu, so the feed shows at once.
watch([view, platform, sourceId, folderId, eventsOnly], () => {
  menuOpen.value = false
})

async function toggleSearch() {
  searchOpen.value = !searchOpen.value
  if (searchOpen.value) {
    await nextTick()
    document.querySelector<HTMLInputElement>('.search__input')?.focus()
  }
}

// Keyboard: the keys act on the current post. Until a key or a click sets it, the current
// post is the first one at the top of the screen.
const currentId = ref<number | null>(null)
const showKeys = ref(false)
// Elements where a key press belongs to the element, not to the feed.
const TYPING_TAGS = ['INPUT', 'TEXTAREA', 'SELECT']
const CLICKABLE_TAGS = ['A', 'BUTTON', 'SUMMARY']
// More posts are loaded when the current post is this close to the end of the list.
const LOAD_MORE_BEFORE_END = 3
// The "back to top" button shows when the page is scrolled down this far (pixels).
const TO_TOP_SHOW_AFTER_PX = 1200
const showToTop = ref(false)

function onScroll() {
  showToTop.value = window.scrollY > TO_TOP_SHOW_AFTER_PX
  markReadAtFeedBottom()
}

// The bottom of the page counts as reached this close to it (pixels).
const FEED_BOTTOM_SLACK_PX = 4

// The last posts of a fully loaded feed cannot leave the screen through the top, so scroll
// reading would never mark them. When the reader scrolls to the very bottom of such a feed,
// the posts on screen count as read. A feed that only fits on one screen has no scroll and
// stays unread.
function markReadAtFeedBottom() {
  if (!markOnScroll.value || loading.value || nextCursor.value) return
  const bottom = window.innerHeight + window.scrollY
  if (bottom < document.documentElement.scrollHeight - FEED_BOTTOM_SLACK_PX) return
  for (const item of items.value) {
    if (item.is_read || keptUnreadIds.has(item.id)) continue
    const rect = cardElement(item.id)?.getBoundingClientRect()
    if (!rect || rect.bottom <= 0 || rect.top >= window.innerHeight) continue
    item.is_read = true
    for (const readId of readIdsOf(item)) pendingReadIds.add(readId)
  }
}

// Back to the newest posts; the next "j" starts again from the first post.
function scrollToTop() {
  currentId.value = null
  const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
  window.scrollTo({ top: 0, behavior: reduceMotion ? 'auto' : 'smooth' })
}

function cardElement(id: number): HTMLElement | null {
  return document.querySelector<HTMLElement>(`[data-item-id="${id}"]`)
}

function topVisibleIndex(): number {
  return items.value.findIndex(
    item => (cardElement(item.id)?.getBoundingClientRect().bottom ?? 0) > 0,
  )
}

function currentItem(): FeedItem | null {
  const index = items.value.findIndex(item => item.id === currentId.value)
  const shown = index >= 0 ? index : topVisibleIndex()
  return shown >= 0 ? items.value[shown] ?? null : null
}

function moveCurrent(step: number) {
  if (!items.value.length) return
  const from = items.value.findIndex(item => item.id === currentId.value)
  // The first key press picks the post at the top of the screen instead of moving.
  const index = from < 0
    ? Math.max(topVisibleIndex(), 0)
    : Math.min(Math.max(from + step, 0), items.value.length - 1)
  const item = items.value[index]
  if (!item) return
  currentId.value = item.id
  cardElement(item.id)?.scrollIntoView({ block: 'start' })
  if (index >= items.value.length - LOAD_MORE_BEFORE_END) loadFeed(false)
}

// Letter keys and "/" are read by their position on the keyboard, so the shortcuts also
// work with a Russian layout, where the same keys type other letters.
function shortcutKey(event: KeyboardEvent): string {
  if (!event.shiftKey && /^Key[A-Z]$/.test(event.code)) return event.code.slice(3).toLowerCase()
  if (!event.shiftKey && event.code === 'Slash') return '/'
  return event.key
}

function onKey(event: KeyboardEvent) {
  // A focused element (a channel row, for example) has already acted on this key.
  if (event.defaultPrevented) return
  if (event.ctrlKey || event.metaKey || event.altKey) return
  const target = event.target as HTMLElement | null
  if (target && (target.isContentEditable || TYPING_TAGS.includes(target.tagName))) return
  if (event.key === 'Escape') {
    showKeys.value = false
    menuOpen.value = false
    return
  }
  const actions: Record<string, () => void> = {
    '?': () => { showKeys.value = !showKeys.value },
    '/': () => document.querySelector<HTMLInputElement>('.search__input')?.focus(),
    'j': () => moveCurrent(1),
    'k': () => moveCurrent(-1),
    'Home': scrollToTop,
  }
  const item = currentItem()
  if (item) {
    const open = () => {
      const link = safeLink(item.url)
      if (!link) return
      window.open(link, '_blank', 'noopener')
      markOpened(item)
    }
    Object.assign(actions, {
      o: open,
      m: () => toggleRead(item),
      s: () => toggleSaved(item),
      e: () => cardElement(item.id)?.querySelector<HTMLButtonElement>('.card__event-posts > button')?.click(),
    })
    // Enter on a focused button or link belongs to that button or link.
    if (!target || !CLICKABLE_TAGS.includes(target.tagName)) actions.Enter = open
  }
  const key = shortcutKey(event)
  const action = actions[key]
  if (!action) return
  event.preventDefault()
  if (item && !['?', '/', 'j', 'k', 'Home'].includes(key)) currentId.value = item.id
  action()
}

// An event card stands for all posts of its event, so reading it reads them all.
function readIdsOf(item: FeedItem): number[] {
  return item.event ? item.event.item_ids : [item.id]
}
const emptyText = computed(() =>
  sources.value.length
    ? 'Nothing here.'
    : 'No sources yet. Paste a link in the sidebar: a Telegram channel (sign in to Telegram first, see the README), a VK community or a site.',
)

function describeError(error: unknown): string {
  // A FastAPI error carries its reason in "detail" (for example, a taken folder name).
  const detail = (error as { data?: { detail?: unknown } } | null)?.data?.detail
  if (typeof detail === 'string') return detail
  return error instanceof Error ? error.message : 'The request failed.'
}

// Numbers of the latest list requests, as for the feed: an older answer that comes last
// must not overwrite a newer state. A source changed on the page also counts as newer.
let latestFoldersRequest = 0
let latestSourcesRequest = 0

async function loadFolders() {
  const request = ++latestFoldersRequest
  try {
    const list = await api.fetchFolders()
    if (request === latestFoldersRequest) folders.value = list
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

async function loadSources() {
  const request = ++latestSourcesRequest
  try {
    const list = await api.fetchSources()
    if (request === latestSourcesRequest) sources.value = list
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

// Puts one changed source into the list; a list request still in flight is then older.
function replaceSource(updated: Source) {
  latestSourcesRequest++
  sources.value = sources.value.map(entry => (entry.id === updated.id ? updated : entry))
}

// Folders that hold each whole channel, in sidebar order, for the tag on a post card.
const foldersBySource = computed(() => {
  const result = new Map<number, Folder[]>()
  for (const source of sources.value) {
    const held = folders.value.filter(folder => source.folder_ids.includes(folder.id))
    if (held.length) result.set(source.id, held)
  }
  return result
})

// The open folder is left out: inside "Политота" a "Политота" tag says nothing new.
function channelFoldersOf(itemSourceId: number): Folder[] {
  const held = foldersBySource.value.get(itemSourceId) ?? []
  return folderId.value === null ? held : held.filter(folder => folder.id !== folderId.value)
}

// The channel open in the feed, if one is.
const openSource = computed(() =>
  sourceId.value === null ? null : sources.value.find(source => source.id === sourceId.value) ?? null,
)

// The feed-end box: shown when the list is fully loaded, in All and Unread only. An open
// channel always gets it, so "Load older" stays reachable when all its posts are hidden.
const showFeedEnd = computed(() =>
  !loading.value
  && !nextCursor.value
  && !feedFailed.value
  && view.value !== 'saved'
  && !eventsOnly.value
  && !searchQuery.value
  && (items.value.length > 0 || view.value === 'unread' || openSource.value !== null),
)

async function loadOlder() {
  if (!openSource.value) return
  try {
    replaceSource(await api.askOlderPosts(openSource.value.id))
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

// While the collector works on a request, the sources are read again every few seconds.
// When the request ends, the last page is asked again, so the older posts appear below.
const OLDER_POLL_MS = 5000
let olderTimer: ReturnType<typeof setInterval> | null = null

function stopOlderPolling() {
  if (olderTimer) clearInterval(olderTimer)
  olderTimer = null
}

watch(() => openSource.value?.older_status, (state, previous) => {
  if (state === 'pending') {
    if (!olderTimer) olderTimer = setInterval(loadSources, OLDER_POLL_MS)
    return
  }
  stopOlderPolling()
  if (previous === 'pending') {
    // A feed request in flight brings a fresh list anyway; a tail request now would drop
    // it and use the cursor of the previous filter.
    if (!loading.value) {
      // With only the first page loaded, it is read again whole: added at the end, its
      // newest posts would show below the old ones.
      if (lastPageCursor === null) loadFeed(true)
      else loadFeed(false, true)
    }
    loadCounts()
  }
})

// Unread counts live on sources and on folders; both change when posts are read.
async function loadCounts() {
  await Promise.all([loadSources(), loadFolders()])
}

// Cursor of the latest page asked for (null for the first page). When older posts arrive
// at the feed end, that page is asked again and only the posts not shown yet are added.
let lastPageCursor: string | null = null

// reset: start from the first page; tail: ask the last page again and add its new posts.
async function loadFeed(reset: boolean, tail = false) {
  if (!reset && !tail && (loading.value || !nextCursor.value)) return
  const request = ++latestRequest
  const cursor = reset ? null : tail ? lastPageCursor : nextCursor.value
  loading.value = true
  errorMessage.value = null
  feedFailed.value = false
  try {
    const page = await api.fetchFeed({
      view: view.value,
      platform: platform.value,
      sourceId: sourceId.value,
      folderId: folderId.value,
      showAds: showAds.value,
      showMuted: showMuted.value,
      groupEvents: groupEvents.value,
      eventsOnly: eventsOnly.value,
      query: searchQuery.value,
      cursor,
    })
    if (request !== latestRequest) return
    lastPageCursor = cursor
    if (reset) {
      items.value = page.items
    }
    else {
      const shown = new Set(items.value.map(item => item.id))
      items.value = [...items.value, ...page.items.filter(item => !shown.has(item.id))]
    }
    nextCursor.value = page.next_cursor
  }
  catch (error) {
    if (request === latestRequest) {
      errorMessage.value = describeError(error)
      feedFailed.value = true
    }
  }
  finally {
    if (request === latestRequest) loading.value = false
  }
}

function reload() {
  loadFeed(true)
  loadSources()
  loadFolders()
}

function selectView(nextView: FeedView) {
  view.value = nextView
  platform.value = null
  sourceId.value = null
  folderId.value = null
  eventsOnly.value = false
}

// The Events list keeps the chosen view (all, unread or saved), as a folder does.
function selectEvents() {
  platform.value = null
  sourceId.value = null
  folderId.value = null
  eventsOnly.value = true
}

function selectPlatform(nextPlatform: string) {
  platform.value = nextPlatform
  sourceId.value = null
  folderId.value = null
  eventsOnly.value = false
}

function selectSource(nextSourceId: number) {
  platform.value = null
  sourceId.value = nextSourceId
  folderId.value = null
  eventsOnly.value = false
}

// A folder keeps the chosen view (all or unread), as a channel does; Saved goes back to
// "All posts", because a folder is a list of its own.
function selectFolder(nextFolderId: number) {
  if (view.value === 'saved') view.value = 'all'
  platform.value = null
  sourceId.value = null
  folderId.value = nextFolderId
  eventsOnly.value = false
}

async function createFolder(name: string): Promise<Folder | null> {
  try {
    const folder = await api.createFolder(name)
    // A success also clears an older message, such as "name already exists".
    errorMessage.value = null
    await loadFolders()
    return folder
  }
  catch (error) {
    errorMessage.value = describeError(error)
    return null
  }
}

async function renameFolder(folder: Folder, name: string) {
  try {
    await api.renameFolder(folder.id, name)
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
  // Also after a failure: the sidebar field then shows the stored name again.
  await loadFolders()
}

async function deleteFolder(folder: Folder) {
  if (!window.confirm(`Delete the folder "${folder.name}"? Its posts stay in the feed.`)) return
  try {
    await api.deleteFolder(folder.id)
    for (const item of items.value) {
      item.folder_ids = item.folder_ids.filter(id => id !== folder.id)
    }
    if (folderId.value === folder.id) selectView('all')
    await loadCounts()
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

async function setItemFolder(item: FeedItem, targetId: number, inFolder: boolean) {
  try {
    await api.setItemInFolder(targetId, item.id, inFolder)
    const others = item.folder_ids.filter(id => id !== targetId)
    item.folder_ids = inFolder ? [...others, targetId].sort((a, b) => a - b) : others
    await loadFolders()
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

async function addItemToNewFolder(item: FeedItem, name: string) {
  const folder = await createFolder(name)
  if (folder) await setItemFolder(item, folder.id, true)
}

// Puts the open channel, with all its posts, into a folder or takes it out.
async function toggleActiveSourceFolder(
  targetId: number,
  inFolder: boolean,
  source: Source | null = activeSource.value,
) {
  if (!source) return
  try {
    await api.setSourceInFolder(targetId, source.id, inFolder)
    await loadCounts()
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

// A channel dragged in the sidebar: into a folder (and out of the folder it came from,
// unless copied), or out of its folder when dropped on the other sources.
async function moveSource(
  sourceId: number,
  fromFolderId: number | null,
  toFolderId: number | null,
  copy: boolean,
) {
  if (fromFolderId === toFolderId) return
  try {
    if (toFolderId !== null) await api.setSourceInFolder(toFolderId, sourceId, true)
    if (fromFolderId !== null && !copy) await api.setSourceInFolder(fromFolderId, sourceId, false)
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
  // Also after a failure: the sidebar then shows what is really stored.
  await loadCounts()
}

async function addActiveSourceToNewFolder(name: string) {
  // The channel is taken now: by the time the folder exists, another one may be open.
  const source = activeSource.value
  if (!source) return
  const folder = await createFolder(name)
  if (folder) await toggleActiveSourceFolder(folder.id, true, source)
}

// The feed is reloaded once, when editing ends, not after every tick in the list.
function toggleManaging() {
  managing.value = !managing.value
  if (!managing.value) reload()
}

function submitSearch() {
  searchQuery.value = searchInput.value.trim()
}

async function changeState(item: FeedItem, change: { is_read?: boolean, is_saved?: boolean }) {
  try {
    const state = await api.setItemState(item.id, change)
    // Only the changed mark is taken: scroll reading may have set the other one meanwhile.
    if (change.is_read !== undefined) item.is_read = state.is_read
    if (change.is_saved !== undefined) item.is_saved = state.is_saved
    await loadCounts()
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

function toggleRead(item: FeedItem) {
  if (item.is_read) {
    keptUnreadIds.add(item.id)
    pendingReadIds.delete(item.id)
  }
  else {
    keptUnreadIds.delete(item.id)
    if (item.event) return markItemRead(item)
  }
  return changeState(item, { is_read: !item.is_read })
}

// Marks a post read, or every post of the event it stands for.
async function markItemRead(item: FeedItem) {
  try {
    await api.markRead(readIdsOf(item))
    item.is_read = true
    await loadCounts()
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

async function toggleSourceEvents(enabled: boolean) {
  const source = activeSource.value
  if (!source) return
  try {
    replaceSource(await api.setSourceEvents(source.id, enabled))
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

function onCardVisibility(entries: IntersectionObserverEntry[]) {
  for (const entry of entries) {
    const id = Number((entry.target as HTMLElement).dataset.itemId)
    if (entry.isIntersecting) {
      seenIds.add(id)
      continue
    }
    const leftThroughTop = entry.boundingClientRect.bottom <= (entry.rootBounds?.top ?? 0)
    if (!markOnScroll.value || !leftThroughTop || !seenIds.has(id) || keptUnreadIds.has(id)) continue
    const item = items.value.find(candidate => candidate.id === id)
    if (item && !item.is_read) {
      item.is_read = true
      for (const readId of readIdsOf(item)) pendingReadIds.add(readId)
    }
  }
}

// Sends the posts that scrolled past; on failure they are kept and sent with the next batch.
async function flushScrollRead() {
  if (!pendingReadIds.size) return
  const ids = [...pendingReadIds]
  pendingReadIds.clear()
  try {
    for (let start = 0; start < ids.length; start += MARK_READ_BATCH) {
      await api.markRead(ids.slice(start, start + MARK_READ_BATCH))
    }
    await loadCounts()
  }
  catch (error) {
    // Posts the reader marked unread meanwhile stay out of the next try.
    for (const id of ids) {
      if (!keptUnreadIds.has(id)) pendingReadIds.add(id)
    }
    errorMessage.value = describeError(error)
  }
}

function observeCards() {
  if (!readObserver) return
  // Re-observing gives a fresh report for every card, including ones added by paging.
  readObserver.disconnect()
  for (const card of document.querySelectorAll<HTMLElement>('[data-item-id]')) {
    readObserver.observe(card)
  }
}

function flushWhenHidden() {
  if (document.visibilityState === 'hidden') flushScrollRead()
}

// The post stays on screen until the next reload, so the reader can undo the click.
async function toggleAd(item: FeedItem) {
  try {
    const state = await api.setAdVerdict(item.id, !item.is_ad)
    item.is_ad = state.is_ad
    await loadCounts()
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

function toggleSaved(item: FeedItem) {
  return changeState(item, { is_saved: !item.is_saved })
}

// Opening the original counts as reading the post.
function markOpened(item: FeedItem) {
  if (!item.is_read) markItemRead(item)
}

// Sent in batches of whole cards, and each card shows read once its batch is stored, so a
// failed later batch leaves the earlier cards right.
async function markShownRead() {
  const unread = unreadShown.value
  if (!unread.length) return
  let batch: FeedItem[] = []
  let batchIds: number[] = []
  async function send() {
    await api.markRead(batchIds)
    for (const item of batch) item.is_read = true
    batch = []
    batchIds = []
  }
  try {
    for (const item of unread) {
      const ids = readIdsOf(item)
      if (batch.length && batchIds.length + ids.length > MARK_READ_BATCH) await send()
      batch.push(item)
      batchIds.push(...ids)
    }
    if (batch.length) await send()
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
  finally {
    await loadCounts()
  }
}

async function toggleSource(source: Source) {
  try {
    // Only this row changes, so a long list keeps its place while sources are picked.
    replaceSource(await api.setSourceActive(source.id, !source.is_active))
  }
  catch (error) {
    errorMessage.value = describeError(error)
  }
}

// Another feed starts from its newest post: the scroll position of the previous feed means
// nothing in the new one, and "j" starts again from the first post.
watch(
  [view, platform, sourceId, folderId, searchQuery, showAds, showMuted, groupEvents, eventsOnly],
  () => {
    window.scrollTo({ top: 0 })
    currentId.value = null
    // The old list goes at once: if the new page fails, paging and "Mark shown as read"
    // must not act on posts of the previous feed under the new heading.
    items.value = []
    nextCursor.value = null
    loadFeed(true)
  },
)

watch(showMuted, (shown) => {
  try {
    localStorage.setItem(SHOW_MUTED_SETTING_KEY, shown ? '1' : '0')
  }
  catch {
    // Storage can be blocked (private window); the switch then lasts only for this visit.
  }
})

// A muted word hides posts and changes unread counts, so both are read again.
function onMutedChanged() {
  loadFeed(true)
  loadCounts()
}

watch(groupEvents, (grouped) => {
  try {
    localStorage.setItem(GROUP_EVENTS_SETTING_KEY, grouped ? '1' : '0')
  }
  catch {
    // Storage can be blocked (private window); the switch then lasts only for this visit.
  }
})

watch(showAds, (shown) => {
  try {
    localStorage.setItem(SHOW_ADS_SETTING_KEY, shown ? '1' : '0')
  }
  catch {
    // Storage can be blocked (private window); the switch then lasts only for this visit.
  }
})

// The observer reports only changes. After a page is added the marker can still be on
// screen (short pages), so it is observed again to get a fresh report.
watch(items, () => {
  if (observer && sentinel.value) {
    observer.unobserve(sentinel.value)
    observer.observe(sentinel.value)
  }
  observeCards()
}, { flush: 'post' })

watch(markOnScroll, (enabled) => {
  try {
    localStorage.setItem(SCROLL_READ_SETTING_KEY, enabled ? '1' : '0')
  }
  catch {
    // Storage can be blocked (private window); the switch then lasts only for this visit.
  }
})

onMounted(() => {
  try {
    markOnScroll.value = localStorage.getItem(SCROLL_READ_SETTING_KEY) !== '0'
    showAds.value = localStorage.getItem(SHOW_ADS_SETTING_KEY) === '1'
    showMuted.value = localStorage.getItem(SHOW_MUTED_SETTING_KEY) === '1'
    groupEvents.value = localStorage.getItem(GROUP_EVENTS_SETTING_KEY) === '1'
  }
  catch {
    // Storage can be blocked; the default (on) applies.
  }
  reload()
  observer = new IntersectionObserver((entries) => {
    if (entries.some(entry => entry.isIntersecting)) loadFeed(false)
  }, { rootMargin: '400px' })
  if (sentinel.value) observer.observe(sentinel.value)
  readObserver = new IntersectionObserver(onCardVisibility)
  flushTimer = setInterval(flushScrollRead, SCROLL_READ_FLUSH_MS)
  document.addEventListener('visibilitychange', flushWhenHidden)
  document.addEventListener('keydown', onKey)
  window.addEventListener('scroll', onScroll, { passive: true })
  countsTimer = setInterval(loadCounts, COUNTS_REFRESH_MS)
})

onBeforeUnmount(() => {
  observer?.disconnect()
  readObserver?.disconnect()
  stopOlderPolling()
  if (flushTimer) clearInterval(flushTimer)
  document.removeEventListener('visibilitychange', flushWhenHidden)
  document.removeEventListener('keydown', onKey)
  window.removeEventListener('scroll', onScroll)
  if (countsTimer) clearInterval(countsTimer)
  flushScrollRead()
})
</script>

<template>
  <div class="layout" :class="{ 'layout--menu-open': menuOpen }">
    <header class="phone-bar">
      <button class="phone-bar__button" type="button" aria-label="Menu" :aria-expanded="menuOpen" @click="menuOpen = true">
        <AppIcon name="menu" />
      </button>
      <span class="phone-bar__name">Alpheus</span>
      <button
        v-if="totalUnread"
        class="sidebar__unread"
        type="button"
        title="Unread posts: open them"
        @click="selectView('unread')"
      >
        {{ totalUnread }}
      </button>
      <button
        class="phone-bar__button phone-bar__search"
        :class="{ 'phone-bar__button--on': searchOpen }"
        type="button"
        aria-label="Search"
        :aria-expanded="searchOpen"
        @click="toggleSearch"
      >
        <AppIcon name="search" />
      </button>
    </header>
    <div v-if="menuOpen" class="menu-backdrop" aria-hidden="true" @click="menuOpen = false" />

    <AppSidebar
      :open="menuOpen"
      :sources="sources"
      :view="view"
      :platform="platform"
      :source-id="sourceId"
      :managing="managing"
      :folders="folders"
      :folder-id="folderId"
      :events-only="eventsOnly"
      @select-view="selectView"
      @select-events="selectEvents"
      @select-folder="selectFolder"
      @create-folder="createFolder"
      @rename-folder="renameFolder"
      @delete-folder="deleteFolder"
      @move-source="moveSource"
      @select-platform="selectPlatform"
      @select-source="selectSource"
      @toggle-managing="toggleManaging"
      @toggle-source="toggleSource"
      @muted-changed="onMutedChanged"
      @sources-added="loadSources"
      @close="menuOpen = false"
    />

    <main class="feed">
      <header class="feed__head">
        <h1 class="feed__title">{{ heading }}</h1>
        <div class="view-tabs" role="group" aria-label="Which posts to show">
          <button
            v-for="tab in VIEW_TABS"
            :key="tab.id"
            class="view-tabs__tab"
            :class="{ 'view-tabs__tab--active': view === tab.id }"
            type="button"
            :aria-pressed="view === tab.id"
            @click="view = tab.id"
          >
            {{ tab.label }}
          </button>
        </div>
        <ChannelHeader v-if="activeSource" :source="activeSource" @toggle-active="toggleSource">
          <FolderPicker
            :folders="folders"
            :selected="activeSource.folder_ids"
            label="Channel folders"
            @toggle="toggleActiveSourceFolder"
            @create="addActiveSourceToNewFolder"
          />
          <label class="feed__switch" title="Off: this channel's posts are never grouped with other channels">
            <input
              type="checkbox"
              :checked="activeSource.group_events"
              @change="toggleSourceEvents(!activeSource.group_events); showStoredState($event, activeSource.group_events)"
            >
            Join into events
          </label>
        </ChannelHeader>
        <p v-else-if="activeFolder" class="feed__context">
          <template v-if="folderSources.length">
            Channels:
            <template v-for="(source, index) in folderSources" :key="source.id">
              <button class="link-button" type="button" @click="selectSource(source.id)">{{ source.title }}</button><span v-if="index < folderSources.length - 1">, </span>
            </template>
          </template>
          <template v-else>
            No channels here yet. Open a channel and use "Channel folders" to add all its posts.
          </template>
        </p>
        <form class="search" :class="{ 'search--open': searchOpen }" role="search" @submit.prevent="submitSearch">
          <input
            v-model="searchInput"
            class="search__input"
            type="search"
            placeholder="Search posts"
            aria-label="Search posts"
            @search="submitSearch"
          >
          <button class="button" type="submit">Search</button>
        </form>
        <div class="feed__tools">
          <button class="button" type="button" :disabled="loading" @click="reload">Refresh</button>
          <button class="button" type="button" :disabled="!unreadShown.length" @click="markShownRead">
            Mark shown as read ({{ unreadShown.length }})
          </button>
          <!-- On phones these switches move into the menu, under "Feed settings". -->
          <Teleport defer to="#menu-settings" :disabled="!narrow">
            <div class="feed__settings">
              <label class="feed__switch">
                <input v-model="markOnScroll" type="checkbox">
                Mark read on scroll
              </label>
              <label class="feed__switch">
                <input v-model="showAds" type="checkbox">
                Show ads
              </label>
              <label class="feed__switch" title="Show posts with a muted word (see Muted words in the sidebar)">
                <input v-model="showMuted" type="checkbox">
                Show muted
              </label>
              <label class="feed__switch" title="One card for posts of several channels about the same thing">
                <input v-model="groupEvents" type="checkbox">
                Group by events
              </label>
            </div>
          </Teleport>
          <button class="link-button feed__keys" type="button" @click="showKeys = !showKeys">Keys (?)</button>
        </div>
        <div v-if="showKeys" class="keys-help" role="dialog" aria-label="Keyboard shortcuts">
          <p class="keys-help__title">Keyboard shortcuts</p>
          <dl class="keys-help__list">
            <dt>j / k</dt><dd>Next / previous post</dd>
            <dt>Home</dt><dd>Back to the top</dd>
            <dt>o, Enter</dt><dd>Open the original (marks it read)</dd>
            <dt>m</dt><dd>Mark read / unread</dd>
            <dt>s</dt><dd>Save / remove from saved</dd>
            <dt>e</dt><dd>Show / hide the other posts of an event</dd>
            <dt>/</dt><dd>Search</dd>
            <dt>?</dt><dd>Show / hide this list</dd>
          </dl>
          <p class="keys-help__note">
            Keys act on the post with the colored line; before you press j or k, that is the first
            post at the top of the screen. A click on a post makes it current.
          </p>
          <button class="button" type="button" @click="showKeys = false">Close</button>
        </div>
      </header>

      <p v-if="errorMessage" class="notice notice--error" role="alert">{{ errorMessage }}</p>

      <FeedItemCard
        v-for="item in items"
        :key="item.id"
        :item="item"
        :data-item-id="item.id"
        :folders="folders"
        :channel-folders="channelFoldersOf(item.source_id)"
        :event-tools="(groupEvents || eventsOnly) && sourceId === null"
        :class="{ 'card--current': item.id === currentId }"
        @click="currentId = item.id"
        @events-changed="loadFeed(true)"
        @open-source="selectSource"
        @open-folder="selectFolder"
        @toggle-folder="setItemFolder"
        @toggle-ad="toggleAd"
        @create-folder="addItemToNewFolder"
        @toggle-read="toggleRead"
        @toggle-saved="toggleSaved"
        @opened="markOpened"
      />

      <p
        v-if="!loading && !items.length && !errorMessage && !(showFeedEnd && sources.length && view === 'unread')"
        class="notice"
      >
        {{ emptyText }}
      </p>
      <FeedEnd
        v-if="showFeedEnd && sources.length"
        :view="view"
        :source="openSource"
        :empty="!items.length"
        @show-read="view = 'all'"
        @load-older="loadOlder"
      />

      <div ref="sentinel" class="feed__more">
        <button v-if="nextCursor" class="button" type="button" :disabled="loading" @click="loadFeed(false)">
          {{ loading ? 'Loading…' : 'Load more' }}
        </button>
        <span v-else-if="loading">Loading…</span>
      </div>
      <button
        v-show="showToTop"
        class="to-top"
        type="button"
        aria-label="Back to top"
        title="Back to top (Home)"
        @click="scrollToTop"
      >
        ↑
      </button>
    </main>
  </div>
</template>
