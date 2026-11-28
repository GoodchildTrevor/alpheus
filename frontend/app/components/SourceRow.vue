<script setup lang="ts">
import type { Source } from '~/types/feed'
import { channelHueClass, channelInitials } from '~/utils/channels'
import { SOURCE_DRAG_TYPE } from '~/utils/sourceDrag'

// One channel in the sidebar: its title, a mark when the last collection failed and its
// unread count. A click opens the channel's feed. "child" indents it under a folder.
// The row can be dragged onto a folder; the drag carries the channel and the folder it is
// listed under ("fromFolderId", null in the list of other sources).
// It is not a <button>: Firefox does not start a drag on a button.
const props = defineProps<{
  source: Source
  active: boolean
  child?: boolean
  fromFolderId?: number | null
}>()
const emit = defineEmits<{ select: [sourceId: number] }>()

function startDrag(event: DragEvent) {
  if (!event.dataTransfer) return
  event.dataTransfer.effectAllowed = 'copyMove'
  event.dataTransfer.setData(
    SOURCE_DRAG_TYPE,
    JSON.stringify({ sourceId: props.source.id, fromFolderId: props.fromFolderId ?? null }),
  )
  // Plain text too: some browsers start a drag only when a common type is set.
  event.dataTransfer.setData('text/plain', props.source.title)
}
</script>

<template>
  <div
    class="nav-row"
    :class="{ 'nav-row--active': active, 'nav-row--child': child }"
    role="button"
    tabindex="0"
    draggable="true"
    :title="source.last_error ? `Last collection failed: ${source.last_error}` : source.title"
    @click="emit('select', source.id)"
    @keydown.enter.prevent="emit('select', source.id)"
    @keydown.space.prevent="emit('select', source.id)"
    @dragstart="startDrag"
  >
    <span
      class="channel-avatar channel-avatar--small"
      :class="channelHueClass(source.id)"
      aria-hidden="true"
    >{{ channelInitials(source.title) }}</span>
    <span class="nav-row__title">{{ source.title }}</span>
    <span v-if="source.last_error" class="nav-row__warning" aria-label="Collection error">!</span>
    <span v-if="source.unread_count" class="nav-row__count">{{ source.unread_count }}</span>
  </div>
</template>
