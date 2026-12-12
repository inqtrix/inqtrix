/**
 * Texts of the project's own parts, such as the menu that sorts a sidebar's list.
 * `i18n/translations.ts` spreads them into both locales; a component reads them as `t.<group>`.
 */

const de = {
  explorerSort: {
    title: 'Sortierung',
    recent: 'Zuletzt aktiv',
    recentHint: 'Neueste zuerst, Ordner alphabetisch',
    name: 'Name',
    nameHint: 'Alphabetisch (A–Z)',
    manual: 'Manuell',
    manualHint: 'Eigene Anordnung per Ziehen',
  },
} as const

const en = {
  explorerSort: {
    title: 'Sorting',
    recent: 'Last active',
    recentHint: 'Newest first, folders alphabetical',
    name: 'Name',
    nameHint: 'Alphabetical (A–Z)',
    manual: 'Manual',
    manualHint: 'Your own order via drag',
  },
} as const

export const projectTexts = { de, en }
