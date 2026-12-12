/**
 * Texts of improving a text with AI.
 * `i18n/translations.ts` spreads them into both locales; a component reads them as `t.<group>`.
 */

const de = {
  textImprove: {
    accept: 'Übernehmen',
    changes: 'Änderungen markiert',
    improve: 'Text verbessern',
    improving: 'Text wird verbessert',
    noChanges: 'Keine wesentlichen Änderungen vorgeschlagen.',
    reject: 'Verwerfen',
    requestFailed: 'Textverbesserung fehlgeschlagen',
    sensitiveText: 'Dieser Text sieht nach sensiblen Zugangsdaten aus und wurde nicht gesendet.',
    title: 'Verbesserungsvorschlag',
    unavailable: 'Textverbesserung ist nur mit verbundenem Backend verfügbar.',
    warnings: 'Hinweis:',
  },
} as const

const en = {
  textImprove: {
    accept: 'Accept',
    changes: 'Changes highlighted',
    improve: 'Improve text',
    improving: 'Improving text',
    noChanges: 'No substantial changes suggested.',
    reject: 'Reject',
    requestFailed: 'Text improvement failed',
    sensitiveText: 'This text looks like it contains sensitive credentials and was not sent.',
    title: 'Improvement suggestion',
    unavailable: 'Text improvement is only available with a connected backend.',
    warnings: 'Note:',
  },
} as const

export const textImproveTexts = { de, en }
