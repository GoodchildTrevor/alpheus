<script setup lang="ts">
import type { Folder } from '~/types/feed'
import { showStoredState } from '~/utils/checkbox'

// A drop-down list of folders with a checkbox each and a field for a new folder.
// Used for one post (on its card) and for a whole channel (above its feed).
const props = withDefaults(
  defineProps<{ folders: Folder[], selected: number[], label?: string }>(),
  { label: 'Folders' },
)
const emit = defineEmits<{
  toggle: [folderId: number, inFolder: boolean]
  create: [name: string]
}>()

const newFolderName = ref('')

const summary = computed(() =>
  props.selected.length ? `${props.label} (${props.selected.length})` : props.label,
)

function addToNewFolder() {
  const name = newFolderName.value.trim()
  if (!name) return
  emit('create', name)
  newFolderName.value = ''
}
</script>

<template>
  <details class="card__folders">
    <summary class="link-button">
      <slot name="summary" :text="summary">{{ summary }}</slot>
    </summary>
    <div class="card__folder-menu">
      <label v-for="folder in folders" :key="folder.id" class="nav-row nav-row--check">
        <input
          type="checkbox"
          :checked="selected.includes(folder.id)"
          @change="emit('toggle', folder.id, !selected.includes(folder.id)); showStoredState($event, selected.includes(folder.id))"
        >
        <span class="nav-row__title">{{ folder.name }}</span>
      </label>
      <form class="card__folder-new" @submit.prevent="addToNewFolder">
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
  </details>
</template>
