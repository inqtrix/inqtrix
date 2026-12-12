/** The languages of the app, in the order its menus offer them. */
export const LOCALES = ['de', 'en'] as const
export type Locale = (typeof LOCALES)[number]

/** How each language names itself where a menu offers it. */
export const LOCALE_NAMES: Record<Locale, { code: string; name: string }> = {
  de: { code: 'DE', name: 'Deutsch' },
  en: { code: 'EN', name: 'English' },
}

export function isLocale(value: unknown): value is Locale {
  return typeof value === 'string' && (LOCALES as readonly string[]).includes(value)
}
