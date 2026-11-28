<script setup lang="ts">
import type { FeedView, Source } from '~/types/feed'
import { platformName } from '~/utils/platforms'

// The box at the end of a feed: it says why the feed ends and offers the next step,
// "Show read posts" in the Unread view and "Load older" for one Telegram or VK channel.
const props = defineProps<{
  view: FeedView
  // The open channel; null when the feed shows many channels (all, a platform, a folder).
  source: Source | null
  // True when the feed has no posts at all; the page shows its own empty notice then.
  empty: boolean
}>()

const emit = defineEmits<{
  showRead: []
  loadOlder: []
}>()

// Platforms whose collector can load older posts (config.OLDER_POSTS_PLATFORMS).
const OLDER_PLATFORMS = ['telegram', 'vk']

const unread = computed(() => props.view === 'unread')
const platform = computed(() => (props.source ? platformName(props.source.platform) : ''))
const canLoadOlder = computed(
  () => props.source !== null && OLDER_PLATFORMS.includes(props.source.platform),
)
const olderStatus = computed(() => props.source?.older_status ?? null)

const message = computed(() => {
  if (unread.value) {
    // Not "you've read everything": with "Mark read on scroll" off, the shown posts stay unread.
    return props.source ? 'No more unread posts in this channel.' : 'No more unread posts here.'
  }
  if (props.empty) return ''
  return props.source
    ? 'This is the oldest post Alpheus has from this channel.'
    : 'This is the oldest post Alpheus has here.'
})
</script>

<template>
  <div class="feed-end">
    <p v-if="message" class="feed-end__text">
      <AppIcon v-if="unread" name="check" />
      {{ message }}
    </p>

    <p v-if="source && !canLoadOlder" class="feed-end__text">
      Sites give only their latest posts, so there is nothing older to load.
    </p>
    <p v-else-if="olderStatus === 'pending'" class="feed-end__text">
      <AppIcon name="clock" />
      Asked the collector for older posts. They appear here within a minute.
    </p>
    <p v-else-if="olderStatus === 'exhausted'" class="feed-end__text">
      {{ platform }} has no older posts in this channel.
    </p>
    <p v-else-if="olderStatus === 'failed'" class="feed-end__text feed-end__text--error">
      Loading older posts failed. Try again.
    </p>

    <div class="feed-end__actions">
      <button v-if="unread" class="button" type="button" @click="emit('showRead')">
        Show read posts
      </button>
      <button
        v-if="canLoadOlder && olderStatus !== 'pending' && olderStatus !== 'exhausted'"
        class="button feed-end__older"
        type="button"
        @click="emit('loadOlder')"
      >
        <AppIcon name="history" />
        Load older from {{ platform }}
      </button>
    </div>
    <p
      v-if="!unread && canLoadOlder && olderStatus !== 'pending' && olderStatus !== 'exhausted'"
      class="feed-end__hint"
    >
      Up to 50 posts. They come in as unread.
    </p>
  </div>
</template>
