export interface TextPart {
  text: string
  href?: string
}

const URL_PATTERN = /https?:\/\/[^\s<>"']+/g
// Punctuation at the end of a link usually belongs to the sentence, not to the address.
const TRAILING_PUNCTUATION = /[.,;:!?)\]]+$/

// Split plain text into parts, so links can be rendered as <a> without v-html.
export function splitLinks(text: string): TextPart[] {
  const parts: TextPart[] = []
  let position = 0
  for (const match of text.matchAll(URL_PATTERN)) {
    const start = match.index ?? 0
    const url = match[0].replace(TRAILING_PUNCTUATION, '')
    if (start > position) parts.push({ text: text.slice(position, start) })
    parts.push({ text: url, href: url })
    position = start + url.length
  }
  if (position < text.length) parts.push({ text: text.slice(position) })
  return parts
}

const WEB_LINK = /^https?:\/\//i

// A link that came from a feed or a site is used only when it is a web address: a
// "javascript:" or other scheme could start a script or a program instead of a page.
export function safeLink(url: string | null | undefined): string | undefined {
  return url && WEB_LINK.test(url) ? url : undefined
}

// "14:05" for today, "23 Nov, 14:05" for this year, "23 Nov 2025, 14:05" for older posts.
export function formatPostTime(isoTime: string, now: Date = new Date()): string {
  const date = new Date(isoTime)
  const time = date.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })
  if (date.toDateString() === now.toDateString()) return time
  const day = date.toLocaleDateString(undefined, {
    day: 'numeric',
    month: 'short',
    year: date.getFullYear() === now.getFullYear() ? undefined : 'numeric',
  })
  return `${day}, ${time}`
}

const MINUTE_MS = 60_000

// "just now", "12 min ago", "5 h ago", "3 days ago"; "never" without a time.
export function timeAgo(isoTime: string | null, nowMs: number = Date.now()): string {
  if (!isoTime) return 'never'
  const minutes = Math.max(0, Math.round((nowMs - new Date(isoTime).getTime()) / MINUTE_MS))
  if (minutes < 1) return 'just now'
  if (minutes < 60) return `${minutes} min ago`
  const hours = Math.round(minutes / 60)
  return hours < 48 ? `${hours} h ago` : `${Math.round(hours / 24)} days ago`
}
