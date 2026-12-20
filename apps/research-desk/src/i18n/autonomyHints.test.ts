import { describe, expect, it } from 'vitest'

import { translations } from './translations'

/** Wordings that read as if document changes were approved for the user, not by the user. */
const APPROVED_FOR_THE_USER = [/immer freigegeben/i, /always approved/i]

const DOCUMENT = { de: /Dokument/, en: /document/i } as const

describe('the hints of the autonomy levels', () => {
  it.each(['de', 'en'] as const)('avoid the wordings that read as approved for the user (%s)', (locale) => {
    const composer = translations[locale].agent.composer
    const hints = [composer.autonomyStrictHint, composer.autonomyBalancedHint, composer.autonomyAutonomousHint]

    for (const hint of hints) {
      for (const wording of APPROVED_FOR_THE_USER) expect(hint).not.toMatch(wording)
    }
  })

  it.each(['de', 'en'] as const)('name documents on the strict level (%s)', (locale) => {
    expect(translations[locale].agent.composer.autonomyStrictHint).toMatch(DOCUMENT[locale])
  })

  // The strict level asks before every document change but one: the revision
  // a final review makes to text the user already approved does not ask again.
  // The hint says so instead of promising more than the run keeps.
  it.each(['de', 'en'] as const)('name the review that can still revise approved text on the strict level (%s)', (locale) => {
    expect(translations[locale].agent.composer.autonomyStrictHint).toMatch(REVIEW_REVISES[locale])
  })
})

const REVIEW_REVISES = { de: /Prüfung am Ende kann/, en: /final review can/ } as const
