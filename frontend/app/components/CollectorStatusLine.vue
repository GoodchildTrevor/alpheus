<script setup lang="ts">
import type { CollectorStatus } from '~/types/feed'
import { platformName } from '~/utils/platforms'
import { timeAgo } from '~/utils/text'

// The status is read again this often (milliseconds); collection itself runs hourly.
const REFRESH_MS = 60_000

const api = useApi()
const statuses = ref<CollectorStatus[]>([])
const failed = ref(false)
// Ticks once a minute so "12 min ago" stays true between two requests.
const now = ref(Date.now())
let timer: ReturnType<typeof setInterval> | null = null

async function load() {
  try {
    statuses.value = await api.fetchStatus()
    failed.value = false
  }
  catch {
    failed.value = true
  }
  now.value = Date.now()
}

function label(status: CollectorStatus): string {
  return status.name === 'events' ? 'Events' : platformName(status.name)
}

function age(isoTime: string | null): string {
  return timeAgo(isoTime, now.value)
}

function hint(status: CollectorStatus): string {
  const lines = [`Last good run: ${status.last_success_at ? new Date(status.last_success_at).toLocaleString() : 'never'}`]
  if (status.is_stale) lines.push('No good run for more than two intervals: the collector may be stopped.')
  if (status.last_failure_at && status.last_error) {
    lines.push(`Last failure (${new Date(status.last_failure_at).toLocaleString()}): ${status.last_error}`)
  }
  return lines.join('\n')
}

onMounted(() => {
  load()
  timer = setInterval(load, REFRESH_MS)
})

onBeforeUnmount(() => {
  if (timer) clearInterval(timer)
})
</script>

<template>
  <div class="collector-status" aria-live="polite">
    <span class="collector-status__title">Collection</span>
    <p v-if="failed" class="collector-status__row collector-status__row--failing">
      The API does not answer.
    </p>
    <p v-else-if="!statuses.length" class="collector-status__row">No runs yet.</p>
    <template v-else>
      <p
        v-for="status in statuses"
        :key="status.name"
        class="collector-status__row"
        :class="{ 'collector-status__row--failing': status.is_failing }"
        :title="hint(status)"
      >
        <span>{{ label(status) }}</span>
        <span>{{ status.is_failing && !status.is_stale ? 'failed' : age(status.last_success_at) }}</span>
      </p>
    </template>
  </div>
</template>
