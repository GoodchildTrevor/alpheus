<script setup lang="ts">
import type { ThemeChoice } from '~/composables/useTheme'

// Three-way switch in the brand bar: Auto (system setting), Light, Dark.
const OPTIONS: { id: ThemeChoice, label: string }[] = [
  { id: 'auto', label: 'Auto: follow the system' },
  { id: 'light', label: 'Light' },
  { id: 'dark', label: 'Dark' },
]

const { theme, setTheme } = useTheme()
</script>

<template>
  <div class="theme-switch" role="radiogroup" aria-label="Colour theme">
    <button
      v-for="option in OPTIONS"
      :key="option.id"
      class="theme-switch__option"
      :class="{ 'theme-switch__option--on': theme === option.id }"
      type="button"
      role="radio"
      :aria-checked="theme === option.id"
      :aria-label="option.label"
      :title="option.label"
      @click="setTheme(option.id)"
    >
      <!-- Monitor, sun and moon, drawn in the current text colour. -->
      <svg v-if="option.id === 'auto'" viewBox="0 0 24 24" aria-hidden="true">
        <rect x="3" y="4" width="18" height="12" rx="1.5" />
        <path d="M8 20h8M12 16v4" />
      </svg>
      <svg v-else-if="option.id === 'light'" viewBox="0 0 24 24" aria-hidden="true">
        <circle cx="12" cy="12" r="4" />
        <path d="M12 3v2M12 19v2M3 12h2M19 12h2M5.6 5.6l1.4 1.4M17 17l1.4 1.4M5.6 18.4 7 17M17 7l1.4-1.4" />
      </svg>
      <svg v-else viewBox="0 0 24 24" aria-hidden="true">
        <path d="M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5Z" />
      </svg>
    </button>
  </div>
</template>
