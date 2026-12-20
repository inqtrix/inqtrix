import { describe, expect, it } from 'vitest'

import type { AgentArtifactRecord, AgentRunOutcome } from './model'
import type { ResearchRunSnapshot } from '@/features/researchRuns/types'
import { translations } from '@/i18n/translations'
import {
  agentRunCompletionRecap,
  answerReviewLocation,
  artifactClaimMarks,
  retainHydratedAgentRunIds,
  runClockSeconds,
  runQuietMinutes,
  runSettingsSummary,
  runTierBadge,
  shouldAnimateAgentNarration,
} from './runPresentation'

describe('agent run completion recap', () => {
  const outcome = (review: string, summary: string): AgentRunOutcome => ({
    outcomeId: 'run_recap:outcome', final: 'completed', review, summary, applied: 0, lines: [], marks: [],
  })
  const completed = {
    elapsedSeconds: 38, kind: 'agent' as const, lastSequence: 12,
    status: 'completed' as const,
  }

  it('locates the verdict only where the complete review can be shown', () => {
    const answer = { kind: 'answer', status: 'ready', updatedBy: 'agent' } as AgentArtifactRecord
    const location = (overrides: Partial<AgentArtifactRecord>, status: 'running' | 'completed' = 'running') =>
      answerReviewLocation({
        status, artifacts: { answer: { ...answer, ...overrides } }, artifactOrder: ['answer'],
        outcome: outcome('completed', 'Geprüft'),
      })
    const pending = { publicationNeedsReconcile: true, contentMarkdown: '' }
    expect(location(pending)).toBeUndefined()
    expect(location(pending, 'completed')).toBe('recap')
    expect(location({ contentMarkdown: undefined })).toBeUndefined()
    expect(location({ contentMarkdown: 'Published' })).toBe('answer')
    expect(location({ contentMarkdown: 'Edited', updatedBy: 'user' }, 'completed')).toBeUndefined()
    expect(answerReviewLocation({
      status: 'completed', artifacts: {}, artifactOrder: [], outcome: outcome('completed', 'Geprüft'),
    })).toBeUndefined()
  })

  it('the recap takes its words from the record', () => {
    // A phase or an activity says only that a review step ran; how it
    // ended is the record's own sentence, word for word.
    const recap = agentRunCompletionRecap({
      ...completed,
      outcome: outcome('completed', 'Geprüft · 2 Punkte nicht geprüft'),
    }, undefined)
    expect(recap.outcome).toEqual({ summary: 'Geprüft · 2 Punkte nicht geprüft' })
  })

  it.each([
    ['completed', { summary: 'Geprüft · ohne Befund' }],
    ['unavailable', { summary: 'Geprüft · ohne Befund' }],
    ['waived', 'none'],
    ['not_run', 'none'],
  ] as const)('shows a %s review only when one ran or was owed', (review, expected) => {
    // A Stufe that waives the review and a run that ended without one
    // owe the reader nothing; their records stay quiet.
    const recap = agentRunCompletionRecap({
      ...completed, outcome: outcome(review, 'Geprüft · ohne Befund'),
    }, undefined)
    expect(recap.outcome).toEqual(expected)
  })

  it('a completed agent run without a record reads ohne Ausgang', () => {
    expect(agentRunCompletionRecap(completed, undefined).outcome).toBe('missing')
  })

  it.each([
    ['a run whose stream was not read yet', { lastSequence: 0 }],
    ['a run of the standard kind', { kind: 'standard' as const }],
    ['a run that did not complete', { status: 'failed' as const }],
  ])('says nothing about %s without a record', (_case, overrides) => {
    // A run hydrated from its summary alone has read none of its events:
    // its record may still be on the way, so it claims no absence.
    expect(agentRunCompletionRecap({ ...completed, ...overrides }, undefined).outcome)
      .toBe('none')
  })

  it('uses artifact metadata for a substantive return state', () => {
    const memo = { refsCount: 38 } as AgentArtifactRecord
    expect(agentRunCompletionRecap({
      ...completed,
      elapsedSeconds: 863,
      outcome: outcome('completed', 'Geprüft · ohne Befund'),
    }, memo)).toEqual({
      elapsedSeconds: 863,
      waitedSeconds: undefined,
      referenceCount: 38,
      outcome: { summary: 'Geprüft · ohne Befund' },
    })
  })

  it('counts only work as the run time and names the wait for the person apart', () => {
    const recap = agentRunCompletionRecap({ ...completed, elapsedSeconds: 116.7, waitedSeconds: 30.6 }, undefined)
    expect(recap.elapsedSeconds).toBeCloseTo(86.1)
    expect(recap.waitedSeconds).toBe(30.6)
    // A wait that does not make a whole second is not named.
    expect(agentRunCompletionRecap({ ...completed, waitedSeconds: 0.4 }, undefined).waitedSeconds).toBeUndefined()
  })
})

describe('run settings line', () => {
  const t = translations.de
  const execution = (overrides: Record<string, unknown> = {}): ResearchRunSnapshot => ({
    execution: {
      effective_mode: 'agent_kernel',
      response_form: 'chat',
      depth: 'normal',
      model: 'gpt-5.4',
      reasoning_effort: 'medium',
      source_policy: { web: 'disabled', knowledge: 'available' },
      knowledge_scope: 'all',
      knowledge_collection_count: 3,
      consent_reason: 'permission_policy',
      tool_use_counts: { web: 0, knowledge: 7 },
      ...overrides,
    } as ResearchRunSnapshot['execution'],
  })

  it('names every recorded condition of a kernel turn, in reading order', () => {
    expect(runSettingsSummary({
      agentTier: 'gruendlich', autonomy: 'balanced', snapshot: execution(),
    }, t)).toEqual([
      'Automatisch', 'Nachfragen', 'Gründlich', 'gpt-5.4', 'Aufwand mittel',
      'Web aus', 'Wissen 7 Suchen (alle Sammlungen)',
    ])
    const detail = runSettingsSummary({
      snapshot: execution({
        consent_reason: 'autonomous_policy',
        limits: { steps: { used: 7, limit: 30, ceiling: 60, recoverable: true, extendable: true } },
      }),
    }, t)
    expect(detail).toContain('Automatische Freigabe')
    expect(detail).toContain('Ausführungsschritte 7 / 30')
    expect(detail.join(' ')).not.toContain('autonomous_policy')
  })

  it('counts the web searches its subtasks ran in a snapshot from before the search count', () => {
    // The regression: "Web 1 Suche" while the research subtask ran
    // six searches — the line counted the kernel's own web calls only. A
    // snapshot without `web_searches` keeps this reading: its budget
    // counter and the child's planned queries are all it recorded.
    const parts = runSettingsSummary({
      agentTier: 'gruendlich',
      autonomy: 'balanced',
      children: {
        child_a: { childRunId: 'child_a', taskId: 'call_a', snapshot: { total_queries: 6 } },
        child_b: { childRunId: 'child_b', taskId: 'call_b' },
      },
      snapshot: execution({
        source_policy: { web: 'available', knowledge: 'disabled' },
        tool_use_counts: { web: 1, knowledge: 0 },
      }),
    }, t)
    expect(parts).toContain('Web 7 Suchen')
    expect(parts).not.toContain('Web 1 Suche')
  })

  it('counts the searches the provider ran and names the research it delegated', () => {
    // The regression: "Web 7 Suchen" for one delegated research whose provider ran
    // six searches. The budget counter takes the delegation as a web use,
    // and the child's planned queries are no searches.
    const parts = runSettingsSummary({
      agentTier: 'gruendlich',
      autonomy: 'balanced',
      children: {
        child_a: {
          childRunId: 'child_a', taskId: 'call_a',
          snapshot: { total_queries: 8, executed_queries: 6 },
        },
        role: { childRunId: 'role', taskId: 'role-review', snapshot: { current_node: 'agent_kernel' } },
      },
      snapshot: execution({
        source_policy: { web: 'available', knowledge: 'disabled' },
        tool_use_counts: { web: 1, knowledge: 0 },
        web_searches: 0,
      }),
    }, t)
    expect(parts).toContain('Web 1 Recherche · 6 Suchen')
  })

  it("adds the run's own instant searches to those of its research", () => {
    const parts = runSettingsSummary({
      autonomy: 'balanced',
      children: {
        child_a: { childRunId: 'child_a', taskId: 'call_a', snapshot: { total_queries: 4, executed_queries: 4 } },
        child_b: { childRunId: 'child_b', taskId: 'call_b', snapshot: { total_queries: 3, executed_queries: 1 } },
      },
      snapshot: execution({
        source_policy: { web: 'available', knowledge: 'disabled' },
        tool_use_counts: { web: 4, knowledge: 0 },
        web_searches: 2,
      }),
    }, t)
    expect(parts).toContain('Web 2 Recherchen · 7 Suchen')
  })

  it('names only the searches of a run that delegated no research', () => {
    const parts = runSettingsSummary({
      autonomy: 'balanced',
      snapshot: execution({
        source_policy: { web: 'available', knowledge: 'disabled' },
        tool_use_counts: { web: 1, knowledge: 0 },
        web_searches: 1,
      }),
    }, t)
    expect(parts).toContain('Web 1 Suche')
  })

  it('counts the searches of the knowledge base, not every use of it', () => {
    // The regression: "Wissen 3 Suchen" for one search and two document
    // reads, in a tier that allows one search. The counter of source uses
    // takes a read like a search; the run reports its searches beside it.
    const searched = runSettingsSummary({
      agentTier: 'schnell', autonomy: 'balanced',
      snapshot: execution({ tool_use_counts: { web: 0, knowledge: 3 }, knowledge_searches: 1 }),
    }, t)
    expect(searched).toContain('Wissen 1 Suche (alle Sammlungen)')
    // A run that only read documents searched nothing, and says so.
    const read = runSettingsSummary({
      agentTier: 'schnell', autonomy: 'balanced',
      snapshot: execution({ tool_use_counts: { web: 0, knowledge: 2 }, knowledge_searches: 0 }),
    }, t)
    expect(read).toContain('Wissen 0 Suchen (alle Sammlungen)')
  })

  it('adds the searches its knowledge subtasks ran to its own', () => {
    // The regression: two knowledge assignments searched the base, and the
    // line read "Wissen 0 Suchen" while the trace showed their searches.
    const parts = runSettingsSummary({
      autonomy: 'balanced',
      children: {
        child_a: { childRunId: 'child_a', taskId: 'call_a:0', snapshot: { total_queries: 1, knowledge_queries: 1 } },
        child_b: { childRunId: 'child_b', taskId: 'call_a:1', snapshot: { total_queries: 3, knowledge_queries: 3 } },
      },
      snapshot: execution({ tool_use_counts: { web: 0, knowledge: 2 }, knowledge_searches: 1 }),
    }, t)
    expect(parts).toContain('Wissen 5 Suchen (alle Sammlungen)')
  })

  it('names no engine for a stored mission run, and the pinned chips with their count', () => {
    const parts = runSettingsSummary({
      agentTier: 'tief', autonomy: 'autonomous',
      snapshot: execution({
        effective_mode: 'workspace_agent',
        knowledge_scope: 'pinned',
        knowledge_collection_count: 2,
        tool_use_counts: { web: 3, knowledge: 1 },
        source_policy: { web: 'available', knowledge: 'available' },
      }),
    }, t)
    expect(parts.slice(0, 2)).toEqual(['Auto', 'Tief'])
    expect(parts).not.toContain(t.agent.composer.engineAuto)
    expect(parts).toContain('Web 3 Suchen')
    expect(parts).toContain('Wissen 1 Suche (2 Sammlungen)')
  })

  it('never guesses: no snapshot leaves permission and Stufe, an inherited scope adds nothing', () => {
    expect(runSettingsSummary({ agentTier: 'schnell', autonomy: 'strict' }, t))
      .toEqual(['Strikt', 'Schnell'])
    // Available but unused reads as zero, not as absent.
    expect(runSettingsSummary({
      autonomy: 'balanced',
      snapshot: execution({
        model: '', reasoning_effort: '',
        source_policy: { web: 'available', knowledge: 'available' },
        knowledge_scope: 'inherited', knowledge_collection_count: 0,
        tool_use_counts: { web: 0, knowledge: 0 },
      }),
    }, t)).toEqual(['Automatisch', 'Nachfragen', 'Web 0 Suchen', 'Wissen 0 Suchen'])
    // A knowledge-off run says so instead of dropping the source.
    expect(runSettingsSummary({
      autonomy: 'balanced',
      snapshot: execution({ source_policy: { web: 'available', knowledge: 'disabled' } }),
    }, t)).toContain('Wissen aus')
  })

  it('falls back to the live model resolution when the snapshot carries no model', () => {
    const parts = runSettingsSummary({
      autonomy: 'balanced',
      modelResolution: { model: 'claude-opus-4-8', effort: 'high', tier: 'high', modelSource: 'tier:high' },
      snapshot: execution({ model: '', reasoning_effort: '' }),
    }, t)
    expect(parts).toContain('claude-opus-4-8')
    expect(parts).toContain('Aufwand hoch')
  })

  it('does not infer an execution tier from missing or unknown values', () => {
    expect(runSettingsSummary({ autonomy: 'balanced' }, t)).toEqual(['Nachfragen'])
    expect(runSettingsSummary({ agentTier: 'unknown', autonomy: 'balanced' }, t)).toEqual(['Nachfragen'])
  })
})

describe('the Stufe a run names in its header and its settings line', () => {
  const t = translations.de

  it.each([
    ['schnell', { deep: false, label: 'Schnell' }],
    ['standard', { deep: false, label: 'Standard' }],
    ['gruendlich', { deep: false, label: 'Gründlich' }],
    ['tief', { deep: true, label: 'Tief' }],
    [undefined, null],
  ] as const)('names the recorded tier %s as %o', (agentTier, badge) => {
    expect(runTierBadge({ agentTier }, t)).toEqual(badge)
  })
})

describe('agent transcript presentation provenance', () => {
  it('adds runs observed during hydration but not later live turns', () => {
    const initial = new Set(['cached'])
    const hydrating = retainHydratedAgentRunIds(
      initial,
      ['cached', 'persisted-page'],
      false,
    )
    expect([...hydrating]).toEqual(['cached', 'persisted-page'])

    const settled = retainHydratedAgentRunIds(
      hydrating,
      ['cached', 'persisted-page', 'new-live-turn'],
      true,
    )
    expect(settled).toBe(hydrating)
    expect(settled.has('new-live-turn')).toBe(false)
  })

  it('animates only the newest genuinely live narration', () => {
    expect(shouldAnimateAgentNarration({
      entry: { arrivedLive: false },
      historicalRun: false,
      isLatest: true,
    })).toBe(false)
    expect(shouldAnimateAgentNarration({
      entry: { arrivedLive: undefined },
      historicalRun: true,
      isLatest: true,
    })).toBe(false)
    expect(shouldAnimateAgentNarration({
      entry: { arrivedLive: true },
      historicalRun: true,
      isLatest: true,
    })).toBe(true)
    expect(shouldAnimateAgentNarration({
      entry: { arrivedLive: true },
      historicalRun: false,
      isLatest: false,
    })).toBe(false)
  })
})

describe('run clock', () => {
  const startedAt = new Date(1_700_000_000 * 1000).toISOString()
  const at = (seconds: number) => 1_700_000_000 + seconds

  it('counts the work since the server start, the ended waits for the person left out', () => {
    expect(runClockSeconds({ now: at(72.6), startedAt, waitedSeconds: undefined, waitingSince: undefined }))
      .toBe(72)
    expect(runClockSeconds({ now: at(72.6), startedAt, waitedSeconds: 30.2, waitingSince: undefined }))
      .toBe(42)
  })

  it('counts the wait itself while the run waits for the person', () => {
    expect(runClockSeconds({ now: at(300), startedAt, waitedSeconds: 30, waitingSince: at(290.5) })).toBe(9)
  })

  it('shows nothing before the run has a start', () => {
    expect(runClockSeconds({ now: at(5), startedAt: undefined, waitedSeconds: undefined, waitingSince: undefined }))
      .toBeNull()
  })
})

describe('the quiet line', () => {
  const at = (seconds: number) => 1_700_000_000 + seconds

  it('says nothing while a minute has not passed since the newest event', () => {
    expect(runQuietMinutes({ lastProgressAt: at(10), now: at(69.9), waiting: false })).toBeNull()
  })

  it('counts whole minutes from the newest event once a minute passed', () => {
    expect(runQuietMinutes({ lastProgressAt: at(10), now: at(70), waiting: false })).toBe(1)
    expect(runQuietMinutes({ lastProgressAt: at(10), now: at(189), waiting: false })).toBe(2)
  })

  it('says nothing while the run waits for the person, or before any event', () => {
    expect(runQuietMinutes({ lastProgressAt: at(10), now: at(300), waiting: true })).toBeNull()
    expect(runQuietMinutes({ lastProgressAt: undefined, now: at(300), waiting: false })).toBeNull()
  })
})

describe('the claim marks of a delivered text', () => {
  const mark = (outputId: string, quote: string) => ({
    outputId, quote, state: 'insufficient', note: 'Nicht ausreichend belegt.',
  })
  const outcome = { marks: [mark('chat', 'Antwortsatz.'), mark('art_doc', 'Dokumentsatz.')] }

  it('gives the answer the marks of the chat output and a canvas its own', () => {
    expect([
      artifactClaimMarks(outcome, { artifactId: 'art_run_answer', kind: 'answer' }).map((item) => item.quote),
      artifactClaimMarks(outcome, { artifactId: 'art_doc', kind: 'deliverable' }).map((item) => item.quote),
      artifactClaimMarks(outcome, { artifactId: 'art_other', kind: 'deliverable' }),
    ]).toEqual([['Antwortsatz.'], ['Dokumentsatz.'], []])
  })

  it('gives no marks without a shown outcome', () => {
    expect(artifactClaimMarks(undefined, { artifactId: 'art_doc', kind: 'deliverable' })).toEqual([])
  })
})
