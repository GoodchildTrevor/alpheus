<script setup lang="ts">
import type { Source, SourceStats } from '~/types/feed'
import { channelHueClass, channelInitials } from '~/utils/channels'
import { showStoredState } from '~/utils/checkbox'
import { platformName } from '~/utils/platforms'
import { formatPostTime, safeLink, timeAgo } from '~/utils/text'

// Block above the feed of one open channel: a link to it, its counts, the last
// collection, and the switches (the slot holds the folder picker and "Join into events").
const props = defineProps<{
  source: Source
}>()
const emit = defineEmits<{
  toggleActive: [source: Source]
}>()

const api = useApi()
const stats = ref<SourceStats | null>(null)
const statsFailed = ref(false)

async function loadStats(sourceId: number) {
  statsFailed.value = false
  try {
    const loaded = await api.fetchSourceStats(sourceId)
    // A quick switch to another channel must not show the older answer.
    if (loaded.source_id === props.source.id) stats.value = loaded
  }
  catch {
    statsFailed.value = true
  }
}

watch(() => props.source.id, (sourceId) => {
  stats.value = null
  loadStats(sourceId)
}, { immediate: true })

// The counts change when the collector stores posts; they are read again with the sources.
watch(() => props.source.last_collected_at, () => loadStats(props.source.id))

const lastPost = computed(() =>
  stats.value?.last_post_at ? formatPostTime(stats.value.last_post_at) : 'none',
)
</script>

<template>
  <section class="channel-header" :class="channelHueClass(source.id)" aria-label="Channel">
    <p class="channel-header__line">
      <span class="channel-avatar channel-avatar--large" aria-hidden="true">
        {{ channelInitials(source.title) }}
      </span>
      <a
        v-if="safeLink(source.url)"
        class="channel-header__link"
        :href="safeLink(source.url)"
        target="_blank"
        rel="noopener noreferrer"
      >Open in {{ platformName(source.platform) }} ↗</a>
      <template v-if="stats">
        <span>{{ stats.post_count }} posts stored</span>
        <span>{{ source.unread_count }} unread</span>
        <span :title="`Posts of the last ${stats.recent_days} days`">
          {{ stats.recent_post_count }} in {{ stats.recent_days }} days
        </span>
        <span>last post {{ lastPost }}</span>
      </template>
      <span v-else-if="statsFailed">Counts are not available.</span>
    </p>
    <p class="channel-header__line">
      <span
        :class="{ 'channel-header__error': source.last_error }"
        :title="source.last_collected_at ? new Date(source.last_collected_at).toLocaleString() : ''"
      >
        Collected {{ timeAgo(source.last_collected_at) }}<template v-if="source.last_error">: {{ source.last_error }}</template>
      </span>
      <label
        class="feed__switch"
        title="Off: the collector skips this channel and its posts leave the common feed"
      >
        <input
          type="checkbox"
          :checked="source.is_active"
          @change="emit('toggleActive', source); showStoredState($event, source.is_active)"
        >
        Collect this channel
      </label>
    </p>
    <div class="feed__context channel-header__tools">
      <slot />
    </div>
  </section>
</template>
