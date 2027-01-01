<script setup lang="ts">
// Line icons drawn in the current text colour (24 x 24 grid, stroke 2).
const PATHS = {
  menu: 'M4 6h16M4 12h16M4 18h16',
  search: 'M10.5 17a6.5 6.5 0 1 0 0-13 6.5 6.5 0 0 0 0 13ZM20 20l-4.8-4.8',
  close: 'M6 6l12 12M18 6 6 18',
  open: 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5',
  read: 'M5 12.5l4.5 4.5L19 7.5',
  unread: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8Z',
  save: 'M7 4h10a1 1 0 0 1 1 1v15l-6-4-6 4V5a1 1 0 0 1 1-1Z',
  folder: 'M4 7a1 1 0 0 1 1-1h4l2 2h8a1 1 0 0 1 1 1v9a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7Z',
  more: 'M6 12h.01M12 12h.01M18 12h.01',
  // Picture viewer.
  previous: 'M15 5l-7 7 7 7',
  next: 'M9 5l7 7-7 7',
  // Feed end: everything read, waiting for the collector, load older posts.
  check: 'M5 12.5l4.5 4.5L19 7.5',
  clock: 'M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18ZM12 7v5l3 2',
  history: 'M3 12a9 9 0 1 0 2.6-6.4M3 4v4h4M12 8v4l3 2',
} as const

const props = defineProps<{
  name: keyof typeof PATHS
  // Filled shape, for example a saved post's bookmark.
  filled?: boolean
}>()
</script>

<template>
  <svg class="icon" :class="{ 'icon--filled': props.filled }" viewBox="0 0 24 24" aria-hidden="true">
    <path :d="PATHS[props.name]" />
  </svg>
</template>
