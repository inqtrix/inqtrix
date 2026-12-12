import { describe, expect, it } from 'vitest'

import type { ResearchRunRecord } from '@/features/project/types'
import type { ResearchMetrics } from '@/features/researchRuns/types'
import {
  earlierResearchEntries,
  earlierRunFigures,
  filterResearch,
  reportGist,
  researchAttention,
  researchTimeGroups,
} from './researchLibrary'

// The questions: does the place show a report of the earlier research surface
// with the figures its run reported and nothing it did not, which runs does it
// list, and how do the filter, the search and the groups by time narrow them?

function run(id: string, overrides: Partial<ResearchRunRecord> = {}): ResearchRunRecord {
  return {
    agentOverrides: {},
    createdAt: '2026-11-20T10:00:00.000Z',
    events: [],
    metrics: { claims: 0, queries: 0, rounds: '', sources: 0 },
    phaseState: { activePhase: 'answer', completedPhases: [] },
    runId: id,
    source: 'api',
    stack: 'default',
    status: 'completed',
    submittedAt: '2026-11-20T10:00:00.000Z',
    summary: { title: `Frage ${id}` },
    ...overrides,
  }
}

const METRICS: Partial<ResearchMetrics> = {
  cited_reference_count: 17,
  claims: { quality_score: 0.2, status_counts: { attributed: 7, contested: 0, unverified: 32, verified: 0 } },
  confidence: 6,
  elapsed_seconds: 410.04,
  rounds: 2,
  sources: { quality_score: 0.5, tier_counts: { low: 0, mainstream: 1, primary: 5, stakeholder: 3, unknown: 14 } },
  total_queries: 12,
}

const REPORT = [
  '## Executive Summary',
  '',
  'Stand heute liegt **kein** Gesetzentwurf vor [E13](https://example.org/a). Die Diskussion bewegt sich [E2](https://example.org/b).',
  '',
  'Ein zweiter Absatz.',
  '',
  '## Analyse',
  '',
  'Text.',
].join('\n')

describe('the figures of a report of the earlier research surface', () => {
  it('come from its result: confidence, statements by state, sources by level, citations, searches, rounds, minutes', () => {
    const figures = earlierRunFigures(run('a', {
      result: { markdown: REPORT, metrics: METRICS, references: [], topClaims: [], topSources: [] },
      snapshot: { total_sources: 23 },
    }))
    expect(figures).toEqual({
      cited: 17,
      claimStates: { attributed: 7, contested: 0, unverified: 32, verified: 0 },
      claims: 39,
      confidence: 6,
      minutes: 7,
      rounds: 2,
      searches: 12,
      sources: 23,
      tiers: { low: 0, mainstream: 1, primary: 5, stakeholder: 3, unknown: 14 },
    })
  })

  it('fall back to the last state the run reported, and to the result\'s claims and references', () => {
    const figures = earlierRunFigures(run('b', {
      durationSeconds: 20,
      result: {
        markdown: REPORT,
        references: [
          { label: 'E1', tier: 'primary', url: 'https://a.example' },
          { cited: false, label: 'E2', tier: 'low', url: 'https://b.example' },
        ],
        topClaims: [
          { claim_type: 'fact', contradict_count: 0, needs_primary: false, source_tier_counts: {}, sources: [], status: 'verified', status_reason: '', support_count: 2, text: 'a' },
          { claim_type: 'fact', contradict_count: 0, needs_primary: false, source_tier_counts: {}, sources: [], status: 'odd', status_reason: '', support_count: 0, text: 'b' },
        ],
        topSources: [],
      },
      snapshot: { completed_rounds: 1, confidence: 7.6, executed_queries: 5, total_queries: 6 },
    }))
    expect(figures.claimStates).toEqual({ attributed: 0, contested: 0, unverified: 0, verified: 1 })
    expect(figures.claims).toBe(1)
    expect(figures.cited).toBe(1)
    expect(figures.sources).toBe(2)
    expect(figures.confidence).toBe(8)
    expect(figures.rounds).toBe(1)
    expect(figures.searches).toBe(5)
    // A run shorter than a minute took a minute, not none.
    expect(figures.minutes).toBe(1)
  })

  it('leave empty what the run did not report', () => {
    const figures = earlierRunFigures(run('c'))
    expect(figures).toMatchObject({ cited: null, claims: 0, confidence: null, minutes: null, rounds: null, searches: null, sources: null })
  })
})

describe('the gist of a report', () => {
  it('is its summary\'s first paragraph in plain words, without the citations', () => {
    expect(reportGist(REPORT)).toBe('Stand heute liegt kein Gesetzentwurf vor. Die Diskussion bewegt sich.')
  })

  it('is the first paragraph that is no heading where the report has no summary, and empty without a report', () => {
    expect(reportGist('# Titel\n\n## Einleitung\n\nErster *Absatz*.\n\nZweiter.')).toBe('Erster Absatz.')
    expect(reportGist(undefined)).toBe('')
  })
})

describe('the researches of the place', () => {
  const runs = {
    agent: run('agent', { kind: 'agent', submittedAt: '2026-11-24T10:00:00.000Z' }),
    cancelled: run('cancelled', { status: 'cancelled', submittedAt: '2026-11-22T10:00:00.000Z' }),
    deep: run('deep', { agentOverrides: { report_profile: 'deep' }, submittedAt: '2026-11-23T10:00:00.000Z' }),
    failed: run('failed', { status: 'failed', submittedAt: '2026-10-01T10:00:00.000Z' }),
    knowledge: run('knowledge', { mode: 'knowledge' }),
    running: run('running', { status: 'running' }),
    shared: run('shared', {
      access: { mode: 'shared', permission: 'view' },
      submittedAt: '2026-11-21T10:00:00.000Z',
      summary: { title: 'Geteilte Recherche zur Wärmepumpe' },
    }),
  }
  const entries = earlierResearchEntries(runs, Object.keys(runs))

  it('are the runs of the earlier surface that ended, newest first; agent and knowledge runs and running ones are not', () => {
    expect(entries.map((entry) => entry.id)).toEqual(['deep', 'cancelled', 'shared', 'failed'])
    expect(entries.map((entry) => entry.end)).toEqual(['done', 'cancelled', 'done', 'failed'])
    expect(entries.find((entry) => entry.id === 'deep')?.depth).toBe('tief')
    expect(entries.find((entry) => entry.id === 'cancelled')?.depth).toBeNull()
    expect(entries.find((entry) => entry.id === 'shared')?.shared).toBe(true)
  })

  it('narrow to own or shared ones, and to those whose title or question holds every word of a search', () => {
    expect(filterResearch(entries, 'own', '').map((entry) => entry.id)).toEqual(['deep', 'cancelled', 'failed'])
    expect(filterResearch(entries, 'shared', '').map((entry) => entry.id)).toEqual(['shared'])
    expect(filterResearch(entries, 'all', 'WÄRMEPUMPE geteilte').map((entry) => entry.id)).toEqual(['shared'])
    expect(filterResearch(entries, 'all', 'wärmepumpe fehlt')).toEqual([])
  })

  it('stand in the group of the last seven days or in the earlier one, and an empty group is left out', () => {
    const now = Date.parse('2026-11-25T09:00:00.000Z')
    const groups = researchTimeGroups(entries, now)
    expect(groups.map((group) => [group.key, group.entries.map((entry) => entry.id)])).toEqual([
      ['week', ['deep', 'cancelled', 'shared']],
      ['earlier', ['failed']],
    ])
    expect(researchTimeGroups(entries.slice(0, 1), now).map((group) => group.key)).toEqual(['week'])
  })

  it('carry a note only where something needs attention: how it ended, or statements not supported enough', () => {
    const weak = earlierResearchEntries({
      weak: run('weak', { result: { markdown: REPORT, metrics: METRICS, references: [], topClaims: [], topSources: [] } }),
    }, ['weak'])[0]
    expect(researchAttention(weak)).toEqual({ count: 32, kind: 'weak' })
    expect(researchAttention(entries.find((entry) => entry.id === 'failed')!)).toEqual({ kind: 'failed' })
    expect(researchAttention(entries.find((entry) => entry.id === 'cancelled')!)).toEqual({ kind: 'cancelled' })
    expect(researchAttention(entries.find((entry) => entry.id === 'deep')!)).toBeNull()
  })
})
