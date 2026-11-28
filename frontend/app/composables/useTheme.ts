// Light or dark colours: "auto" follows the system setting, "light" and "dark" fix them.
// The choice is stored in this browser; nuxt.config.ts applies it before the page draws,
// so a fixed theme does not flash the other one on load.
export type ThemeChoice = 'auto' | 'light' | 'dark'

// Same key as in the head script of nuxt.config.ts.
const THEME_KEY = 'alpheus.theme'

function readChoice(): ThemeChoice {
  try {
    const stored = localStorage.getItem(THEME_KEY)
    return stored === 'light' || stored === 'dark' ? stored : 'auto'
  }
  catch {
    // Storage can be blocked (private window, strict settings): follow the system.
    return 'auto'
  }
}

function apply(choice: ThemeChoice) {
  const root = document.documentElement
  if (choice === 'auto') delete root.dataset.theme
  else root.dataset.theme = choice
}

export function useTheme() {
  const theme = useState<ThemeChoice>('theme', readChoice)

  function setTheme(choice: ThemeChoice) {
    theme.value = choice
    apply(choice)
    try {
      if (choice === 'auto') localStorage.removeItem(THEME_KEY)
      else localStorage.setItem(THEME_KEY, choice)
    }
    catch {
      // Not stored: the choice holds until the page is reloaded.
    }
  }

  return { theme, setTheme }
}
