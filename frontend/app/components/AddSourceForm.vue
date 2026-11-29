<script setup lang="ts">
import type { SourceLinkResult } from '~/types/feed'
import { platformName } from '~/utils/platforms'

// Largest number of links in one request (ADD_SOURCE_MAX_LINKS in backend/alpheus/config.py).
const MAX_LINKS = 50

// Field under a platform heading in the sidebar: the reader pastes Telegram, VK or site
// links, one per line, and Enter adds them. Every platform's field takes every kind of link.
const emit = defineEmits<{
  // At least one source was stored or switched on: the list must be read again.
  added: []
  close: []
}>()

const api = useApi()
const text = ref('')
const results = ref<SourceLinkResult[]>([])
const errorText = ref<string | null>(null)
const busy = ref(false)
const field = ref<HTMLTextAreaElement | null>(null)

onMounted(() => field.value?.focus())

function describe(result: SourceLinkResult): string {
  if (!result.ok) return `${result.link}: ${result.message}`
  const name = result.title ?? result.link
  const platform = result.platform ? ` (${platformName(result.platform)})` : ''
  const verb = result.message === 'added'
    ? 'Added'
    : result.message === 'switched on' ? 'Switched on' : 'Already in Alpheus'
  return `${verb}: ${name}${platform}`
}

async function add() {
  const links = text.value.split('\n').map(line => line.trim()).filter(Boolean)
  if (!links.length || busy.value) return
  if (links.length > MAX_LINKS) {
    errorText.value = `At most ${MAX_LINKS} links at once; this list has ${links.length}.`
    return
  }
  busy.value = true
  errorText.value = null
  try {
    results.value = await api.addSourceLinks(links)
    // Keep only the lines that failed, so they can be fixed and sent again.
    text.value = results.value.filter(result => !result.ok).map(result => result.link).join('\n')
    if (results.value.some(result => result.ok)) emit('added')
  }
  catch {
    errorText.value = 'Adding failed. Is the API running?'
  }
  finally {
    busy.value = false
  }
}

function onKeydown(event: KeyboardEvent) {
  if (event.key === 'Escape') {
    event.preventDefault()
    emit('close')
  }
  // Shift+Enter starts a new line; Enter alone adds.
  else if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    add()
  }
}
</script>

<template>
  <form class="add-source" @submit.prevent="add">
    <textarea
      ref="field"
      v-model="text"
      class="add-source__field"
      rows="2"
      placeholder="t.me/…, vk.com/… or a site"
      aria-label="Links of channels, communities or sites, one per line"
      @keydown="onKeydown"
    />
    <div class="add-source__hint">
      <span>One link per line · Enter adds · Esc closes</span>
      <button class="add-source__button" type="submit" :disabled="busy">Add</button>
    </div>
    <p v-if="errorText" class="add-source__result add-source__result--bad">{{ errorText }}</p>
    <p
      v-for="(result, index) in results"
      :key="index"
      class="add-source__result"
      :class="result.ok ? 'add-source__result--ok' : 'add-source__result--bad'"
    >
      {{ result.ok ? '✓' : '×' }} {{ describe(result) }}
    </p>
    <p v-if="results.some(result => result.ok && result.platform === 'telegram' && result.message === 'added')" class="add-source__note">
      New Telegram channels get their name and posts within a minute.
    </p>
  </form>
</template>
