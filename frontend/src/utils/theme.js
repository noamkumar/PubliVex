export const THEME_STORAGE_KEY = 'publivex_theme'

export function getStoredTheme() {
  if (typeof window === 'undefined') return 'dark'
  try {
    const val = window.localStorage.getItem(THEME_STORAGE_KEY)
    return val === 'light' ? 'light' : 'dark'
  } catch {
    return 'dark'
  }
}

export function applyTheme(theme) {
  const normalized = theme === 'light' ? 'light' : 'dark'
  if (typeof document !== 'undefined') {
    document.documentElement.dataset.theme = normalized
    document.documentElement.style.colorScheme = normalized
  }
  return normalized
}

export function saveThemePreference(theme) {
  const normalized = applyTheme(theme)
  if (typeof window !== 'undefined') {
    try {
      window.localStorage.setItem(THEME_STORAGE_KEY, normalized)
    } catch {
      // Ignore storage failures cleanly
    }
  }
  return normalized
}
