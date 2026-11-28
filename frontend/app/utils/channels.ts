// Number of channel colours; main.css defines the classes .hue-0 … .hue-6.
export const CHANNEL_HUES = 7

// A stable colour class for a channel: the same channel always gets the same colour.
export function channelHueClass(sourceId: number): string {
  return `hue-${sourceId % CHANNEL_HUES}`
}

const WORD_PATTERN = /[\p{L}\p{N}]+/gu

// Initials like Telegram shows them: the first letters of the first two words
// ("Вакансии IT" → "ВI"); a one-word title gives one letter.
export function channelInitials(title: string): string {
  const words = title.match(WORD_PATTERN) ?? []
  const letters = words.slice(0, 2).map(word => word.charAt(0)).join('')
  return letters.toUpperCase() || '?'
}
