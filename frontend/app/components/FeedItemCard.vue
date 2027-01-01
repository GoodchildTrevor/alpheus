<script setup lang="ts">
import type { EventCandidate, FeedItem, Folder } from '~/types/feed'
import { channelHueClass, channelInitials } from '~/utils/channels'
import { safeLink } from '~/utils/text'

// Texts longer than this (characters or lines) are folded behind "Show more".
const LONG_TEXT_CHARACTERS = 700
const LONG_TEXT_LINES = 12

// An attachment type that is not listed here is shown under its own name.
const ATTACHMENT_LABELS: Record<string, string> = {
  photo: 'Photo',
  gif: 'GIF',
  video: 'Video',
  voice: 'Voice message',
  audio: 'Audio',
  poll: 'Poll',
  file: 'File',
  link: 'Link',
}

// eventTools: the feed is grouped by events, so posts can be taken out of or added to them.
// channelFolders: folders that hold the post's whole channel, in sidebar order, without the
// folder open in the feed; shown as a quiet tag next to the channel name.
const props = defineProps<{
  item: FeedItem
  folders: Folder[]
  channelFolders?: Folder[]
  eventTools?: boolean
}>()
const emit = defineEmits<{
  toggleRead: [item: FeedItem]
  toggleSaved: [item: FeedItem]
  opened: [item: FeedItem]
  toggleFolder: [item: FeedItem, folderId: number, inFolder: boolean]
  toggleAd: [item: FeedItem]
  createFolder: [item: FeedItem, name: string]
  // An event changed by hand; the feed is loaded again to show the new grouping.
  eventsChanged: []
  // The reader clicked a channel name: open that channel's feed.
  openSource: [sourceId: number]
  // The reader clicked the channel's folder tag: open that folder.
  openFolder: [folderId: number]
}>()

// "Политота", or "IT +1" when the channel is in more folders (all names on hover).
const channelFolderTag = computed(() => {
  const [first, ...rest] = props.channelFolders ?? []
  if (!first) return null
  return {
    id: first.id,
    label: rest.length ? `${first.name} +${rest.length}` : first.name,
    title: `Channel in folders: ${[first, ...rest].map(folder => folder.name).join(', ')}. Open ${first.name}`,
  }
})

const api = useApi()
const expanded = ref(false)
// Phones show the rarer actions (ad, add to event) only after a tap on "More".
const moreOpen = ref(false)
// Other posts of the event, loaded when the reader first opens them.
const eventPosts = ref<FeedItem[] | null>(null)
const eventOpen = ref(false)
const eventLoading = ref(false)
const eventError = ref(false)
const otherEventPosts = computed(
  () => (eventPosts.value ?? []).filter(post => post.id !== props.item.id),
)

function postBadge(post: FeedItem): string {
  return platformBadge(post.platform)
}

function postTime(post: FeedItem): string {
  return formatPostTime(post.published_at)
}

async function toggleEventPosts() {
  eventOpen.value = !eventOpen.value
  const event = props.item.event
  if (!eventOpen.value || !event || eventPosts.value !== null) return
  eventLoading.value = true
  eventError.value = false
  try {
    eventPosts.value = await api.fetchEventItems(props.item.id)
  }
  catch {
    eventError.value = true
  }
  finally {
    eventLoading.value = false
  }
}

// Error of the last manual event change, shown on the card.
const eventChangeError = ref<string | null>(null)
// "Add to event" picker: events near this post, loaded when the picker opens.
const candidates = ref<EventCandidate[] | null>(null)
const candidatesLoading = ref(false)

// A feed reload keeps this card (its key is the post id) but may change its event: the
// loaded lists are dropped, and an open list of other posts is read again.
watch(() => props.item.event, () => {
  eventPosts.value = null
  candidates.value = null
  if (eventOpen.value) {
    eventOpen.value = false
    toggleEventPosts()
  }
})

function errorText(error: unknown): string {
  const detail = (error as { data?: { detail?: unknown } } | null)?.data?.detail
  return typeof detail === 'string' ? detail : 'The change failed.'
}

async function takeOutOfEvent(itemId: number) {
  eventChangeError.value = null
  try {
    await api.setEventExclusion(itemId, true)
    emit('eventsChanged')
  }
  catch (error) {
    eventChangeError.value = errorText(error)
  }
}

// Read again at every opening: the events around the post change with each rebuild.
async function loadCandidates(event: Event) {
  if (!(event.target as HTMLDetailsElement).open) return
  candidatesLoading.value = true
  eventChangeError.value = null
  try {
    candidates.value = await api.fetchEventCandidates(props.item.id)
  }
  catch (error) {
    eventChangeError.value = errorText(error)
  }
  finally {
    candidatesLoading.value = false
  }
}

// An event takes the post in; a post in no event starts a new event with it.
async function addToEvent(candidate: EventCandidate) {
  eventChangeError.value = null
  try {
    await api.addItemToEvent(
      props.item.id,
      candidate.event_id === null ? { item_id: candidate.item_id! } : { event_id: candidate.event_id },
    )
    emit('eventsChanged')
  }
  catch (error) {
    eventChangeError.value = errorText(error)
  }
}

// Images that failed to load are hidden; the attachment labels below still name them.
const brokenPreviews = ref(new Set<string>())

const apiBase = useRuntimeConfig().public.apiBase as string
// A Telegram preview path ("/api/media/...") is resolved against the API's address,
// which differs from the page's address in development.
// An address the browser cannot read (for example "http://[broken/1.jpg" from a feed) is
// skipped: new URL() throws, and an error here would leave the whole card unrendered.
function resolveUrl(url: string): string | null {
  try {
    return new URL(url, new URL(apiBase, window.location.href)).href
  }
  catch {
    return null
  }
}

// "large" is null when a click on the preview opens the original post.
const previewUrls = computed(() =>
  (props.item.previews ?? []).flatMap((url, index) => {
    if (brokenPreviews.value.has(url)) return []
    const src = resolveUrl(url)
    if (!src) return []
    const large = props.item.large_previews?.[index]
    return [{ key: url, src, large: large ? resolveUrl(large) : null }]
  }),
)

function hidePreview(url: string) {
  brokenPreviews.value = new Set([...brokenPreviews.value, url])
}

// The pictures the viewer shows: the previews that have a large version.
const viewerImages = computed(() =>
  previewUrls.value.flatMap(({ key, src, large }) => (large ? [{ key, preview: src, large }] : [])),
)

function pictureNumber(key: string): number {
  return viewerImages.value.findIndex(image => image.key === key) + 1
}

// The open viewer keeps the pictures it started with, so a feed reload does not move them.
const viewer = ref<{ images: typeof viewerImages.value, start: number } | null>(null)
// The clicked preview, which gets the focus back.
let viewerOpener: HTMLElement | null = null

function openViewer(key: string, event: Event) {
  viewerOpener = event.currentTarget as HTMLElement
  viewer.value = { images: viewerImages.value, start: pictureNumber(key) - 1 }
  emit('opened', props.item)
}

async function closeViewer() {
  viewer.value = null
  await nextTick()
  viewerOpener?.focus({ preventScroll: true })
}

const parts = computed(() => splitLinks(props.item.text))
const isLong = computed(
  () =>
    props.item.text.length > LONG_TEXT_CHARACTERS
    || props.item.text.split('\n').length > LONG_TEXT_LINES,
)
const platformLabel = computed(() => platformBadge(props.item.platform))
const shortTime = computed(() => formatPostTime(props.item.published_at))
const fullTime = computed(() => new Date(props.item.published_at).toLocaleString())
const showAuthor = computed(
  () => props.item.author !== null && props.item.author !== props.item.source_title,
)
const hueClass = computed(() => channelHueClass(props.item.source_id))
const initials = computed(() => channelInitials(props.item.source_title))
// Names of the folders the post was put in by hand, for the green badge.
const folderNames = computed(() =>
  props.folders.filter(folder => props.item.folder_ids.includes(folder.id)).map(folder => folder.name),
)
const folderBadge = computed(() => {
  const [first, ...rest] = folderNames.value
  if (!first) return null
  return rest.length ? `${first} +${rest.length}` : first
})

// "Photo ×3, Video" instead of one badge per file.
const attachmentSummary = computed(() => {
  const counts = new Map<string, number>()
  for (const attachment of props.item.attachments) {
    const label = ATTACHMENT_LABELS[attachment.type] ?? attachment.type
    counts.set(label, (counts.get(label) ?? 0) + 1)
  }
  return [...counts].map(([label, count]) => (count > 1 ? `${label} ×${count}` : label))
})
</script>

<template>
  <article
    class="card"
    :class="[hueClass, { 'card--read': item.is_read, 'card--event': item.event }]"
  >
    <header class="card__head">
      <span
        class="channel-avatar"
        :class="{ 'channel-avatar--unread': !item.is_read }"
        :title="item.is_read ? undefined : 'Unread'"
        aria-hidden="true"
      >{{ initials }}</span>
      <span class="badge" :data-platform="item.platform">{{ platformLabel }}</span>
      <button
        class="card__source card__source--link"
        type="button"
        title="Open this channel's feed"
        @click="emit('openSource', item.source_id)"
      >
        {{ item.source_title }}
      </button>
      <button
        v-if="channelFolderTag"
        class="card__channel-folder"
        type="button"
        :title="channelFolderTag.title"
        @click="emit('openFolder', channelFolderTag.id)"
      >
        <AppIcon name="folder" />
        <span class="card__channel-folder-name">{{ channelFolderTag.label }}</span>
      </button>
      <span
        v-if="item.is_ad"
        class="badge badge--ad"
        :title="item.ad_rule ? `Ad rule: ${item.ad_rule}` : 'Marked as an ad by you'"
      >Ad</span>
      <span
        v-if="item.muted_by"
        class="badge badge--muted"
        title="Hidden unless Show muted is on (see Muted words in the sidebar)"
      >Muted: {{ item.muted_by }}</span>
      <span v-if="item.is_saved" class="badge badge--saved">Saved</span>
      <span
        v-if="folderBadge"
        class="badge badge--folder"
        :title="`In folders: ${folderNames.join(', ')}`"
      >{{ folderBadge }}</span>
      <span v-if="showAuthor" class="card__author">{{ item.author }}</span>
      <time class="card__time" :datetime="item.published_at" :title="fullTime">{{ shortTime }}</time>
    </header>

    <div v-if="item.event" class="card__event">
      <p class="card__event-title">{{ item.event.title }}</p>
      <p class="card__event-meta">
        {{ item.event.item_count }} posts from {{ item.event.source_count }} channels:
        {{ item.event.source_titles.join(', ') }}
      </p>
      <button
        v-if="eventTools"
        class="link-button card__event-action"
        type="button"
        title="Take this post out of the event; it will not be grouped again"
        @click="takeOutOfEvent(item.id)"
      >
        Not this event
      </button>
    </div>

    <!-- Kept on one line: the text uses "white-space: pre-wrap", so template line breaks would show. -->
    <p v-if="item.text" class="card__text" :class="{ 'card__text--folded': isLong && !expanded }"><template v-for="(part, index) in parts" :key="index"><a v-if="part.href" :href="part.href" target="_blank" rel="noopener noreferrer">{{ part.text }}</a><span v-else>{{ part.text }}</span></template></p>
    <button v-if="isLong" class="link-button" type="button" @click="expanded = !expanded">
      {{ expanded ? 'Show less' : 'Show more' }}
    </button>

    <div
      v-if="previewUrls.length"
      class="card__previews"
      :class="{ 'card__previews--single': previewUrls.length === 1 }"
    >
      <template v-for="preview in previewUrls" :key="preview.key">
        <button
          v-if="preview.large"
          class="card__preview card__preview--picture"
          type="button"
          :aria-label="`Open picture ${pictureNumber(preview.key)} of ${viewerImages.length}`"
          @click="openViewer(preview.key, $event)"
        >
          <img
            :src="preview.src"
            alt=""
            loading="lazy"
            referrerpolicy="no-referrer"
            @error="hidePreview(preview.key)"
          >
        </button>
        <a
          v-else
          class="card__preview"
          :href="safeLink(item.url)"
          target="_blank"
          rel="noopener noreferrer"
          aria-label="Open original"
          @click="safeLink(item.url) && emit('opened', item)"
        >
          <img
            :src="preview.src"
            alt=""
            loading="lazy"
            referrerpolicy="no-referrer"
            @error="hidePreview(preview.key)"
          >
        </a>
      </template>
    </div>
    <ImageViewer
      v-if="viewer"
      :images="viewer.images"
      :start="viewer.start"
      :title="item.source_title"
      :time="shortTime"
      :original="safeLink(item.url)"
      @close="closeViewer"
      @open-original="emit('opened', item)"
    />

    <ul v-if="attachmentSummary.length" class="card__attachments">
      <li v-for="label in attachmentSummary" :key="label">{{ label }}</li>
    </ul>

    <div v-if="item.event" class="card__event-posts">
      <button class="link-button" type="button" :aria-expanded="eventOpen" @click="toggleEventPosts">
        {{ eventOpen ? 'Hide other posts' : `Show ${item.event.item_count - 1} other ${item.event.item_count === 2 ? 'post' : 'posts'}` }}
      </button>
      <template v-if="eventOpen">
        <p v-if="eventLoading" class="event-post__note">Loading…</p>
        <p v-else-if="eventError" class="event-post__note">The posts could not be loaded.</p>
        <ul v-else class="event-posts">
          <li v-for="post in otherEventPosts" :key="post.id" class="event-post">
            <div class="event-post__head">
              <span class="badge" :data-platform="post.platform">{{ postBadge(post) }}</span>
              <button
                class="card__source card__source--link"
                type="button"
                title="Open this channel's feed"
                @click="emit('openSource', post.source_id)"
              >
                {{ post.source_title }}
              </button>
              <time class="card__time" :datetime="post.published_at">{{ postTime(post) }}</time>
            </div>
            <p class="event-post__text">{{ post.text }}</p>
            <div class="event-post__actions">
              <a :href="safeLink(post.url)" target="_blank" rel="noopener noreferrer">Open original</a>
              <button
                v-if="eventTools"
                class="link-button"
                type="button"
                title="Take this post out of the event; it will not be grouped again"
                @click="takeOutOfEvent(post.id)"
              >
                Not this event
              </button>
            </div>
          </li>
        </ul>
      </template>
    </div>

    <p v-if="eventChangeError" class="event-post__note" role="alert">{{ eventChangeError }}</p>

    <!-- On wide screens the actions are text links; on phones the main ones become a row of
         finger-sized icons and the rest open under "More" (CSS in main.css). -->
    <footer class="card__actions">
      <a
        class="card__action"
        :href="safeLink(item.url)"
        target="_blank"
        rel="noopener noreferrer"
        title="Open original"
        @click="safeLink(item.url) && emit('opened', item)"
      >
        <AppIcon name="open" /><span class="card__label">Open original</span>
      </a>
      <button
        class="link-button card__action"
        type="button"
        :title="item.is_read ? 'Mark unread' : 'Mark read'"
        @click="emit('toggleRead', item)"
      >
        <AppIcon :name="item.is_read ? 'unread' : 'read'" />
        <span class="card__label">{{ item.is_read ? 'Mark unread' : 'Mark read' }}</span>
      </button>
      <button
        class="link-button card__action"
        :class="{ 'card__action--on': item.is_saved }"
        type="button"
        :title="item.is_saved ? 'Remove from saved' : 'Save'"
        @click="emit('toggleSaved', item)"
      >
        <AppIcon name="save" :filled="item.is_saved" />
        <span class="card__label">{{ item.is_saved ? 'Remove from saved' : 'Save' }}</span>
      </button>
      <FolderPicker
        :folders="folders"
        :selected="item.folder_ids"
        @toggle="(folderId, inFolder) => emit('toggleFolder', item, folderId, inFolder)"
        @create="name => emit('createFolder', item, name)"
      >
        <template #summary="{ text }">
          <span class="card__action" :title="text"><AppIcon name="folder" /><span class="card__label">{{ text }}</span></span>
        </template>
      </FolderPicker>
      <button
        class="link-button card__action card__more-toggle"
        :class="{ 'card__action--on': moreOpen }"
        type="button"
        title="More actions"
        :aria-expanded="moreOpen"
        @click="moreOpen = !moreOpen"
      >
        <AppIcon name="more" />
      </button>
      <div class="card__more" :class="{ 'card__more--open': moreOpen }">
      <button class="link-button" type="button" @click="emit('toggleAd', item)">
        {{ item.is_ad ? 'Not an ad' : 'Mark as ad' }}
      </button>
      <details v-if="eventTools" class="card__folders" @toggle="loadCandidates">
        <summary class="link-button">Add to event…</summary>
        <div class="card__folder-menu card__event-menu">
          <p v-if="candidatesLoading" class="event-post__note">Loading…</p>
          <p v-else-if="candidates && !candidates.length" class="event-post__note">
            No events or posts of other channels within three days of this post.
          </p>
          <button
            v-for="candidate in candidates ?? []"
            :key="candidate.event_id === null ? `post-${candidate.item_id}` : `event-${candidate.event_id}`"
            class="nav-row"
            type="button"
            :title="candidate.source_titles.join(', ')"
            @click="addToEvent(candidate)"
          >
            <span class="nav-row__title">
              {{ candidate.title }}<template v-if="candidate.event_id === null"> · {{ candidate.source_titles[0] }}</template>
            </span>
            <span class="nav-row__count">{{ candidate.event_id === null ? 'post' : candidate.item_count }} · {{ Math.round(candidate.similarity * 100) }}%</span>
          </button>
        </div>
      </details>
      </div>
    </footer>
  </article>
</template>
