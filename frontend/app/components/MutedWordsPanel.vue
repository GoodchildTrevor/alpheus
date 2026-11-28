<script setup lang="ts">
import type { MutedWord } from '~/types/feed'

// Sidebar section with the muted words: posts with one of them (in any form) are hidden
// like ads. Closed it shows one line; "Edit" opens the field and the list.
const emit = defineEmits<{
  // A word was added or removed: the feed and the unread counts must be read again.
  changed: []
}>()

const api = useApi()
const words = ref<MutedWord[]>([])
const editing = ref(false)
const newPhrase = ref('')
const errorText = ref<string | null>(null)
const busy = ref(false)

const summary = computed(() => words.value.map(word => word.phrase).join(', '))

function describeError(error: unknown): string {
  // FastAPI puts the reason in "detail", for example "«вебинар» is muted already".
  const detail = (error as { data?: { detail?: unknown } } | null)?.data?.detail
  return typeof detail === 'string' ? detail : 'The change failed.'
}

async function load() {
  try {
    words.value = await api.fetchMutedWords()
  }
  catch (error) {
    errorText.value = describeError(error)
  }
}

async function add() {
  const phrase = newPhrase.value.trim()
  if (!phrase || busy.value) return
  busy.value = true
  errorText.value = null
  try {
    await api.addMutedWord(phrase)
    newPhrase.value = ''
    await load()
    emit('changed')
  }
  catch (error) {
    errorText.value = describeError(error)
  }
  finally {
    busy.value = false
  }
}

async function remove(word: MutedWord) {
  if (busy.value) return
  busy.value = true
  errorText.value = null
  try {
    await api.removeMutedWord(word.id)
    await load()
    emit('changed')
  }
  catch (error) {
    errorText.value = describeError(error)
  }
  finally {
    busy.value = false
  }
}

onMounted(load)
</script>

<template>
  <div class="sidebar__section muted-words">
    <div class="sidebar__heading">
      <span>Muted words</span>
      <button class="link-button" type="button" @click="editing = !editing">
        {{ editing ? 'Done' : 'Edit' }}
      </button>
    </div>
    <template v-if="editing">
      <form @submit.prevent="add">
        <input
          v-model="newPhrase"
          class="sidebar__filter"
          type="text"
          placeholder="Word or phrase, Enter"
          aria-label="Word or phrase to mute"
          maxlength="100"
          :disabled="busy"
        >
      </form>
      <p class="sidebar__hint">
        Hides posts with the word in any form: «розыгрыш» also hides «розыгрыша».
        A phrase hides posts where its words stand together.
      </p>
      <ul class="muted-words__list">
        <li v-for="word in words" :key="word.id" class="muted-words__row">
          <span class="muted-words__phrase">{{ word.phrase }}</span>
          <span class="muted-words__count" :title="`${word.hidden_count} stored posts hidden`">
            {{ word.hidden_count }}
          </span>
          <button
            class="link-button"
            type="button"
            :aria-label="`Unmute ${word.phrase}`"
            title="Unmute"
            :disabled="busy"
            @click="remove(word)"
          >
            ×
          </button>
        </li>
      </ul>
    </template>
    <p v-else class="sidebar__hint muted-words__summary" :title="summary">
      {{ words.length ? `Muted: ${summary}` : 'Nothing muted.' }}
    </p>
    <p v-if="errorText" class="muted-words__error">{{ errorText }}</p>
  </div>
</template>
