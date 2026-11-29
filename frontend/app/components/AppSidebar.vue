<script setup lang="ts">
import type { FeedView, Folder, Source } from '~/types/feed'
import { showStoredState } from '~/utils/checkbox'
import { isCopyDrop, isSourceDrag, readSourceDrag } from '~/utils/sourceDrag'

const VIEWS: { id: FeedView, label: string }[] = [
  { id: 'all', label: 'All posts' },
  { id: 'unread', label: 'Unread' },
  { id: 'saved', label: 'Saved' },
]

interface PlatformGroup {
  platform: string
  name: string
  // Sources listed under the platform: all of them while editing, else the switched-on
  // ones that are in no folder.
  rows: Source[]
  total: number
  selected: number
  unread: number
}

const props = defineProps<{
  // Phone layout: the menu is slid in.
  open?: boolean
  sources: Source[]
  view: FeedView
  platform: string | null
  sourceId: number | null
  managing: boolean
  folders: Folder[]
  folderId: number | null
  // The "Events" list is open: only posts that several channels wrote about.
  eventsOnly: boolean
}>()
const emit = defineEmits<{
  selectView: [view: FeedView]
  selectEvents: []
  selectPlatform: [platform: string]
  selectSource: [sourceId: number]
  toggleManaging: []
  toggleSource: [source: Source]
  selectFolder: [folderId: number]
  createFolder: [name: string]
  renameFolder: [folder: Folder, name: string]
  deleteFolder: [folder: Folder]
  // toFolderId null = out of the folder; copy = also keep it in the old folder.
  moveSource: [sourceId: number, fromFolderId: number | null, toFolderId: number | null, copy: boolean]
  // A muted word was added or removed.
  mutedChanged: []
  // Sources were added or switched on by link.
  sourcesAdded: []
  // Phone layout: the reader closed the menu.
  close: []
}>()

// Platform whose "+" field is open, or null.
const addingTo = ref<string | null>(null)

// Where a dragged channel would land now: a folder id, the other sources, or nowhere.
const dropTarget = ref<number | 'other' | null>(null)

function dragOverFolder(event: DragEvent, folderId: number) {
  if (!isSourceDrag(event)) return
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = isCopyDrop(event) ? 'copy' : 'move'
  dropTarget.value = folderId
}

function dropOnFolder(event: DragEvent, folderId: number) {
  dropTarget.value = null
  const drag = readSourceDrag(event)
  if (!drag) return
  event.preventDefault()
  if (drag.fromFolderId === folderId) return
  // The folder stays open or closed as it was; the reader decides that with the arrow.
  emit('moveSource', drag.sourceId, drag.fromFolderId, folderId, isCopyDrop(event))
}

// Dropping a channel from a folder onto the other sources takes it out of that folder.
function dragOverOther(event: DragEvent) {
  if (props.managing || !isSourceDrag(event)) return
  event.preventDefault()
  if (event.dataTransfer) event.dataTransfer.dropEffect = 'move'
  dropTarget.value = 'other'
}

function dropOnOther(event: DragEvent) {
  dropTarget.value = null
  const drag = readSourceDrag(event)
  if (!drag) return
  event.preventDefault()
  if (drag.fromFolderId !== null) emit('moveSource', drag.sourceId, drag.fromFolderId, null, false)
}

// "dragleave" also fires when the pointer moves onto a child element; that is not leaving.
function leaveTarget(event: DragEvent, target: number | 'other') {
  const area = event.currentTarget as HTMLElement
  if (area.contains(event.relatedTarget as Node | null)) return
  if (dropTarget.value === target) dropTarget.value = null
}

// Browser storage key of the folders whose channels are shown in the sidebar.
const OPEN_FOLDERS_KEY = 'alpheus.openFolders'

// Narrows the list while editing; an account can follow hundreds of sources.
const filterText = ref('')
const editingFolders = ref(false)
const newFolderName = ref('')
// Folders whose channels are listed under them; all start closed.
const openFolders = ref(new Set<number>())

onMounted(() => {
  try {
    const saved: unknown = JSON.parse(localStorage.getItem(OPEN_FOLDERS_KEY) ?? '[]')
    if (Array.isArray(saved)) openFolders.value = new Set(saved.filter(Number.isInteger))
  }
  catch {
    // Storage blocked or a broken value: all folders start closed.
  }
})

function toggleFolderOpen(folderId: number) {
  const next = new Set(openFolders.value)
  if (next.has(folderId)) next.delete(folderId)
  else next.add(folderId)
  openFolders.value = next
  try {
    localStorage.setItem(OPEN_FOLDERS_KEY, JSON.stringify([...next]))
  }
  catch {
    // Storage can be blocked (private window); the folders then stay open only for this visit.
  }
}

// Switched-on channels of each folder, in the order of the source list (A–Z).
const folderChannels = computed(() => {
  const byFolder = new Map<number, Source[]>()
  for (const source of props.sources) {
    if (!source.is_active) continue
    for (const folderId of source.folder_ids) {
      const list = byFolder.get(folderId) ?? []
      list.push(source)
      byFolder.set(folderId, list)
    }
  }
  return byFolder
})

function channelsOf(folderId: number): Source[] {
  return folderChannels.value.get(folderId) ?? []
}

// Channels in a folder are listed under it, so the source list shows only the others.
// While editing, the list shows every source, for the on/off checkboxes.
const hasFiledSources = computed(() => props.sources.some(source => source.folder_ids.length))

function addFolder() {
  const name = newFolderName.value.trim()
  if (!name) return
  emit('createFolder', name)
  newFolderName.value = ''
}

// A blank or unchanged name puts the old name back into the field.
function renameFrom(folder: Folder, event: Event) {
  const input = event.target as HTMLInputElement
  const name = input.value.trim()
  if (name && name !== folder.name) emit('renameFolder', folder, name)
  else input.value = folder.name
}

const groups = computed<PlatformGroup[]>(() => {
  const needle = filterText.value.trim().toLowerCase()
  const byPlatform = new Map<string, Source[]>()
  for (const source of props.sources) {
    const list = byPlatform.get(source.platform) ?? []
    list.push(source)
    byPlatform.set(source.platform, list)
  }
  return [...byPlatform]
    .map(([platform, all]) => {
      const active = all.filter(source => source.is_active)
      const rows = props.managing
        ? all.filter(source => !needle || source.title.toLowerCase().includes(needle))
        : active.filter(source => !source.folder_ids.length)
      return {
        platform,
        name: platformName(platform),
        rows,
        total: all.length,
        selected: active.length,
        unread: active.reduce((sum, source) => sum + source.unread_count, 0),
      }
    })
    .sort((left, right) => left.name.localeCompare(right.name))
})

const totalUnread = computed(() => groups.value.reduce((sum, group) => sum + group.unread, 0))

watch(() => props.managing, (managing) => {
  if (!managing) filterText.value = ''
})
</script>

<template>
  <aside class="sidebar" :class="{ 'sidebar--open': open }" @dragend="dropTarget = null">
    <div class="sidebar__brand">
      <img class="sidebar__logo" src="/favicon.svg" alt="" width="28" height="28">
      <span class="sidebar__name">Alpheus</span>
      <button
        v-if="totalUnread"
        class="sidebar__unread"
        type="button"
        title="Unread posts: open them"
        @click="emit('selectView', 'unread')"
      >
        {{ totalUnread }}
      </button>
      <ThemeSwitch />
      <button class="sidebar__close" type="button" aria-label="Close the menu" @click="emit('close')">
        <AppIcon name="close" />
      </button>
    </div>

    <nav class="sidebar__section" aria-label="Views">
      <button
        v-for="entry in VIEWS"
        :key="entry.id"
        class="nav-row"
        :class="{
          'nav-row--active': view === entry.id && sourceId === null && platform === null && folderId === null && !eventsOnly,
        }"
        type="button"
        @click="emit('selectView', entry.id)"
      >
        <span class="nav-row__title">{{ entry.label }}</span>
        <span v-if="entry.id === 'unread' && totalUnread" class="nav-row__count">{{ totalUnread }}</span>
      </button>
      <button
        class="nav-row"
        :class="{ 'nav-row--active': eventsOnly }"
        type="button"
        title="Only news that several channels wrote about, one card each"
        @click="emit('selectEvents')"
      >
        <span class="nav-row__title">Events</span>
      </button>
    </nav>

    <div class="sidebar__section">
      <div class="sidebar__heading">
        <span>Folders</span>
        <button v-if="folders.length" class="link-button" type="button" @click="editingFolders = !editingFolders">
          {{ editingFolders ? 'Done' : 'Edit' }}
        </button>
      </div>
      <template v-if="editingFolders">
        <div v-for="folder in folders" :key="folder.id" class="folder-row">
          <input
            class="sidebar__filter"
            :value="folder.name"
            maxlength="100"
            aria-label="Folder name"
            @change="renameFrom(folder, $event)"
          >
          <button class="link-button" type="button" @click="emit('deleteFolder', folder)">Delete</button>
        </div>
      </template>
      <template v-else>
        <p v-if="!hasFiledSources" class="sidebar__hint">
          Drag a channel onto a folder to put all its posts there.
        </p>
        <div v-for="folder in folders" :key="folder.id">
          <div
            class="folder-tree__row"
            :class="{ 'folder-tree__row--drop': dropTarget === folder.id }"
            @dragover="dragOverFolder($event, folder.id)"
            @dragleave="leaveTarget($event, folder.id)"
            @drop="dropOnFolder($event, folder.id)"
          >
            <button
              class="folder-tree__toggle"
              :class="{ 'folder-tree__toggle--empty': !channelsOf(folder.id).length }"
              type="button"
              :aria-expanded="openFolders.has(folder.id)"
              :aria-label="`Channels of ${folder.name}`"
              @click="toggleFolderOpen(folder.id)"
            >
              {{ openFolders.has(folder.id) ? '▾' : '▸' }}
            </button>
            <button
              class="nav-row"
              :class="{ 'nav-row--active': folderId === folder.id }"
              type="button"
              @click="emit('selectFolder', folder.id)"
            >
              <span class="nav-row__title">{{ folder.name }}</span>
              <span v-if="folder.unread_count" class="nav-row__count">{{ folder.unread_count }}</span>
            </button>
          </div>
          <template v-if="openFolders.has(folder.id)">
            <SourceRow
              v-for="source in channelsOf(folder.id)"
              :key="source.id"
              :source="source"
              :active="sourceId === source.id"
              :from-folder-id="folder.id"
              child
              @select="emit('selectSource', $event)"
            />
          </template>
        </div>
      </template>
      <form @submit.prevent="addFolder">
        <input
          v-model="newFolderName"
          class="sidebar__filter"
          type="text"
          placeholder="New folder"
          aria-label="New folder name"
          maxlength="100"
        >
      </form>
    </div>

    <!-- Phone layout only: the feed switches are moved here (Teleport in pages/index.vue). -->
    <section class="sidebar__section sidebar__settings">
      <div class="sidebar__heading"><span>Feed settings</span></div>
      <div id="menu-settings" />
    </section>

    <MutedWordsPanel @changed="emit('mutedChanged')" />

    <div
      class="sidebar__section"
      :class="{ 'sidebar__section--drop': dropTarget === 'other' }"
      @dragover="dragOverOther"
      @dragleave="leaveTarget($event, 'other')"
      @drop="dropOnOther"
    >
      <div class="sidebar__heading">
        <span>{{ hasFiledSources && !managing ? 'Other sources' : 'Sources' }}</span>
        <button class="link-button" type="button" @click="emit('toggleManaging')">
          {{ managing ? 'Done' : 'Edit' }}
        </button>
      </div>
      <template v-if="!sources.length">
        <p class="sidebar__empty">No sources yet. Paste a link:</p>
        <!-- The "+" buttons live in the platform groups, and there is no group yet. -->
        <AddSourceForm @added="emit('sourcesAdded')" />
      </template>
      <input
        v-if="managing"
        v-model="filterText"
        class="sidebar__filter"
        type="search"
        placeholder="Filter sources"
        aria-label="Filter sources"
      >


      <div
        v-for="group in groups"
        :key="group.platform"
        class="sidebar__group"
      >
        <div class="sidebar__group-head">
          <button
            class="nav-row nav-row--group"
            :class="{ 'nav-row--active': platform === group.platform && sourceId === null }"
            type="button"
            :title="`Show only ${group.name}`"
            @click="emit('selectPlatform', group.platform)"
          >
            <span class="nav-row__title">{{ group.name }}</span>
            <span v-if="managing" class="nav-row__count">{{ group.selected }} of {{ group.total }}</span>
            <span v-else-if="group.unread" class="nav-row__count">{{ group.unread }}</span>
          </button>
          <button
            class="add-button"
            :class="{ 'add-button--open': addingTo === group.platform }"
            type="button"
            :title="`Add ${group.name} sources by link`"
            :aria-label="`Add ${group.name} sources by link`"
            :aria-expanded="addingTo === group.platform"
            @click="addingTo = addingTo === group.platform ? null : group.platform"
          >
            +
          </button>
        </div>
        <AddSourceForm
          v-if="addingTo === group.platform"
          @added="emit('sourcesAdded')"
          @close="addingTo = null"
        />

        <template v-if="managing">
          <label v-for="source in group.rows" :key="source.id" class="nav-row nav-row--check">
            <input
              type="checkbox"
              :checked="source.is_active"
              @change="emit('toggleSource', source); showStoredState($event, source.is_active)"
            >
            <span class="nav-row__title">{{ source.title }}</span>
          </label>
          <p v-if="!group.rows.length" class="sidebar__empty">No match.</p>
        </template>
        <template v-else>
          <p v-if="!group.selected" class="sidebar__empty">
            Nothing picked yet. Use Edit to pick sources.
          </p>
          <SourceRow
            v-for="source in group.rows"
            :key="source.id"
            :source="source"
            :active="sourceId === source.id"
            @select="emit('selectSource', $event)"
          />
        </template>
      </div>
    </div>

    <CollectorStatusLine />
  </aside>
</template>
