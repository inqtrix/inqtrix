import { Monitor, Moon, Sun, type LucideIcon } from '@/components/icons'

/**
 * The choices of the appearance, each as one list: the menus offer them in
 * this order, and every check of a stored or received value reads the same
 * names. `index.html` checks a stored color theme before the app loads; a
 * test holds its names equal to these.
 */
export const THEME_MODES = ['light', 'dark', 'system'] as const
export type ThemeMode = (typeof THEME_MODES)[number]

export const THEME_PRESETS = ['petrol', 'standard', 'slate', 'graphite', 'sage'] as const
export type ThemePreset = (typeof THEME_PRESETS)[number]

export const CONTRAST_MODES = ['standard', 'high'] as const
export type ContrastMode = (typeof CONTRAST_MODES)[number]

export const USER_BUBBLE_TONES = ['gray', 'mint', 'orange', 'sky', 'violet', 'ink'] as const
export type UserBubbleTone = (typeof USER_BUBBLE_TONES)[number]

/** How a menu draws each mode. */
export const THEME_MODE_ICONS: Record<ThemeMode, LucideIcon> = { dark: Moon, light: Sun, system: Monitor }

function isOneOf<T extends string>(list: readonly T[], value: unknown): value is T {
  return typeof value === 'string' && (list as readonly string[]).includes(value)
}

export const isThemeMode = (value: unknown): value is ThemeMode => isOneOf(THEME_MODES, value)
export const isThemePreset = (value: unknown): value is ThemePreset => isOneOf(THEME_PRESETS, value)
export const isContrastMode = (value: unknown): value is ContrastMode => isOneOf(CONTRAST_MODES, value)
export const isUserBubbleTone = (value: unknown): value is UserBubbleTone => isOneOf(USER_BUBBLE_TONES, value)
