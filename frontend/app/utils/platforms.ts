// Display names of the platforms. An unknown platform is shown under its own id.
const PLATFORM_NAMES: Record<string, string> = {
  telegram: 'Telegram',
  vk: 'VK',
  // RSS and Atom feeds of sites.
  rss: 'Sites',
  linkedin: 'LinkedIn',
}

// Short labels for the badge on a post card.
const PLATFORM_BADGES: Record<string, string> = {
  telegram: 'TG',
  vk: 'VK',
  rss: 'RSS',
  linkedin: 'LI',
}

export function platformName(platform: string): string {
  return PLATFORM_NAMES[platform] ?? platform
}

export function platformBadge(platform: string): string {
  return PLATFORM_BADGES[platform] ?? platform.toUpperCase()
}
