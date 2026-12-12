import { describe, expect, it } from 'vitest'

import type { ResearchRunRecord } from '@/features/project/types'
import { citedLabel, claimRows, overviewFacts, sourceRows, timesCited } from './researchSheet'

// The questions: does the sheet list a report's sources as the report cites
// them (by label, how often, with what the provider said), its statements
// with their state, and the facts of its overview from what the run kept?

function run(overrides: Partial<ResearchRunRecord> = {}): ResearchRunRecord {
  return {
    agentOverrides: {},
    createdAt: '2026-11-20T10:00:00.000Z',
    events: [],
    metrics: { claims: 0, queries: 0, rounds: '', sources: 0 },
    phaseState: { activePhase: 'answer', completedPhases: [] },
    runId: 'run',
    source: 'api',
    stack: 'default',
    status: 'completed',
    submittedAt: '2026-11-20T10:00:00.000Z',
    summary: { title: 'Frage' },
    ...overrides,
  }
}

const MARKDOWN = 'A [E2](https://a.example/x) b [E10](https://www.b.example/y) c [E2](https://a.example/x). [E21](https://c.example)'

describe('the sources of a report in the sheet', () => {
  const { cited, examined } = sourceRows(run({
    result: {
      markdown: MARKDOWN,
      references: [
        { label: 'E10', provider_snippet: '  Ein Ausschnitt.  ', tier: 'primary', title: 'Gesetz', url: 'https://www.b.example/y' },
        { label: 'E2', tier: 'stakeholder', url: 'https://a.example/x' },
        { cited: false, excerpt: 'Ein Abschnitt', label: 'E21', tier: 'odd', url: 'not a url' },
      ],
      topClaims: [],
      topSources: [],
    },
  }))

  it('stand by their label, with their site, their level, how often the report cites them and what the provider said', () => {
    expect(cited.map((row) => [row.label, row.title, row.domain, row.tier, row.times, row.snippet])).toEqual([
      ['E2', 'a.example', 'a.example', 'stakeholder', 2, null],
      ['E10', 'Gesetz', 'b.example', 'primary', 1, 'Ein Ausschnitt.'],
    ])
  })

  it('keep those the report does not cite apart, with a level the app does not know as none', () => {
    expect(examined.map((row) => [row.label, row.domain, row.tier, row.snippet, row.cited])).toEqual([
      ['E21', 'not a url', null, 'Ein Abschnitt', false],
    ])
  })

  it('count a label only where it is a link of its own', () => {
    expect(timesCited('[E1](u) [E10](u) [E1] E1', 'E1')).toBe(1)
    expect(timesCited(undefined, 'E1')).toBe(0)
  })

  it('know a citation of the report by its words, and no other link', () => {
    const labels = new Set(['E2', 'E10'])
    expect(citedLabel(' E10 ', labels)).toBe('E10')
    expect(citedLabel('Gesetz', labels)).toBeNull()
    expect(citedLabel(null, labels)).toBeNull()
  })
})

describe('the statements and the overview of a report in the sheet', () => {
  it('list the statements the run kept with their state, reason and support', () => {
    const rows = claimRows(run({
      result: {
        markdown: '',
        references: [],
        topClaims: [
          { claim_type: 'fact', contradict_count: 1, needs_primary: false, source_tier_counts: {}, sources: [], status: 'contested', status_reason: ' widerspricht ', support_count: 2, text: 'A' },
          { claim_type: 'fact', contradict_count: 0, needs_primary: false, source_tier_counts: {}, sources: [], status: 'new', status_reason: '', support_count: 0, text: 'B' },
        ],
        topSources: [],
      },
    }))
    expect(rows).toEqual([
      { contradict: 1, reason: 'widerspricht', state: 'contested', support: 2, text: 'A' },
      { contradict: 0, reason: '', state: null, support: 0, text: 'B' },
    ])
    expect(claimRows(null)).toEqual([])
  })

  it('take coverage, quality, basis, ceiling, tokens and time from the result, and leave out what it lacks', () => {
    const facts = overviewFacts(run({
      result: {
        markdown: '',
        metrics: {
          aspect_coverage: 0.5,
          cited_reference_count: 4,
          completion_tokens: 10,
          confidence_cap: 6,
          confidence_cap_reasons: ['unknown_citation'],
          elapsed_seconds: 90,
          evidence_basis: 'provider_context',
          prompt_tokens: 30,
          provider_only_reference_count: 2,
          sources: { quality_score: 0.52, tier_counts: {} },
        },
        references: [],
        topClaims: [],
        topSources: [],
      },
    }))
    expect(facts).toEqual({
      basis: 'provider_context',
      cap: { reasons: ['unknown_citation'], value: 6 },
      cited: 4,
      coverage: 0.5,
      providerOnly: 2,
      seconds: 90,
      sourceQuality: 0.52,
      tokens: 40,
    })
    expect(overviewFacts(run())).toEqual({
      basis: null, cap: null, cited: null, coverage: null, providerOnly: null, seconds: null, sourceQuality: null, tokens: null,
    })
  })
})
