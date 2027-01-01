// Shapes of the backend API responses (see backend/alpheus/schemas.py).

export type FeedView = 'all' | 'unread' | 'saved'

export interface Attachment {
  type: string
}

// The event a post stands for in the feed grouped by events.
export interface EventInfo {
  id: number
  title: string
  item_count: number
  source_count: number
  // Source titles, newest post first.
  source_titles: string[]
  // All posts of the event, newest first (also those the current filters hide).
  item_ids: number[]
}

// An event a post could be added to, or a post in no event it could start one with, with
// the post's similarity to the event's centre or to the other post (0..1).
export interface EventCandidate {
  // Null for a post in no event.
  event_id: number | null
  // Null for an event.
  item_id: number | null
  title: string
  item_count: number
  source_titles: string[]
  similarity: number
}

export interface FeedItem {
  id: number
  source_id: number
  source_title: string
  platform: string
  author: string | null
  text: string
  url: string
  content_type: string
  published_at: string
  attachments: Attachment[]
  is_read: boolean
  is_saved: boolean
  folder_ids: number[]
  is_ad: boolean
  // Ad rule that matched, if any; the reader's verdict can overrule it.
  ad_rule: string | null
  // Image URLs: full links (VK) or paths under the API's /api/media (Telegram).
  previews: string[]
  // Large picture of each preview, in the same order; null (or no field, from an older
  // API) means there is nothing larger and a click opens the original post.
  large_previews?: (string | null)[]
  // Set only in the grouped feed, for a post that stands for its event.
  event?: EventInfo | null
  // The muted word or phrase the post contains (seen only with "Show muted").
  muted_by?: string | null
}

export interface FeedPage {
  items: FeedItem[]
  next_cursor: string | null
}

export interface ItemState {
  item_id: number
  is_read: boolean
  is_saved: boolean
}

export interface Source {
  id: number
  platform: string
  title: string
  handle: string | null
  url: string | null
  is_active: boolean
  unread_count: number
  last_collected_at: string | null
  last_error: string | null
  // Folders that hold this whole source.
  folder_ids: number[]
  // False when the reader keeps the source's posts out of events.
  group_events: boolean
  // Latest request for older posts: 'pending', 'done', 'exhausted' or 'failed'.
  older_status: string | null
}

// What the backend did with one pasted link (POST /sources).
export interface SourceLinkResult {
  link: string
  ok: boolean
  // "added", "switched on", "already on", or the reason of a failure.
  message: string
  platform: string | null
  title: string | null
}

export interface FeedRequest {
  view: FeedView
  platform: string | null
  sourceId: number | null
  folderId: number | null
  showAds: boolean
  showMuted: boolean
  groupEvents: boolean
  // Only posts that belong to an event (the "Events" list); always grouped.
  eventsOnly: boolean
  query: string
  cursor: string | null
}

// Latest runs of one part of the collector: "telegram", "vk", "rss" or "events".
export interface CollectorStatus {
  name: string
  last_success_at: string | null
  last_failure_at: string | null
  last_error: string | null
  interval_seconds: number
  // The last run failed, or no run succeeded for too long.
  is_failing: boolean
  // No successful run for more than two intervals: the collector may be stopped.
  is_stale: boolean
}

// A muted word or phrase with the number of stored posts it hides.
export interface MutedWord {
  id: number
  phrase: string
  hidden_count: number
}

// Post counts of one channel for its page; ads and muted posts are counted.
export interface SourceStats {
  source_id: number
  post_count: number
  // Posts of the last `recent_days` days.
  recent_post_count: number
  recent_days: number
  last_post_at: string | null
}

export interface Folder {
  id: number
  name: string
  // Posts put into the folder one by one.
  item_count: number
  // Whole sources in the folder.
  source_count: number
  // Unread posts of both kinds, ads not counted.
  unread_count: number
}
