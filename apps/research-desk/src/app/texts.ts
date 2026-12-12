/**
 * Texts of the app root: the page shown when the app itself fails.
 * `i18n/translations.ts` spreads them into both locales; a component reads them as `t.<group>`.
 */

const de = {
  appError: {
    title: 'Etwas ist schiefgelaufen.',
    description: 'Die Anwendung ist auf einen unerwarteten Fehler gestoßen. Lade die Seite neu, um fortzufahren.',
    reload: 'Seite neu laden',
  },
} as const

const en = {
  appError: {
    title: 'Something went wrong.',
    description: 'The app hit an unexpected error. Reload the page to continue.',
    reload: 'Reload page',
  },
} as const

export const appTexts = { de, en }
