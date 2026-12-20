/**
 * The reason codes a finding a review's revision left standing can carry
 * (`inqtrix.agent.review.findings`, `unapplied[].reason`), and the desk's
 * words for them. The server sends codes, never sentences, so each code
 * needs a text in every language of the desk: a missing one would turn a
 * reason into a bare "not applied". The fixture is held equal to the
 * server's codes by `tests/agents/test_review_pass.py`.
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import { translations } from '@/i18n/translations'

const fixture: { codes: string[] } = JSON.parse(
  readFileSync(
    fileURLToPath(new URL('../../../../../tests/fixtures/review_finding_reasons.json', import.meta.url)),
    'utf-8',
  ),
)

describe('the reasons of a finding a revision left standing', () => {
  it('reads the server codes', () => {
    expect(fixture.codes).toEqual(expect.arrayContaining(['anchor_missing', 'write_conflict']))
  })

  it.each(['de', 'en'] as const)('has a text for every code in %s, and none for a code the server does not send', (locale) => {
    const reasons: Record<string, string> = translations[locale].agent.timeline.reviewFindingReasons
    const worded = Object.keys(reasons).filter((code) => reasons[code].trim() !== '')
    expect(worded.sort()).toEqual([...fixture.codes].sort())
  })
})
