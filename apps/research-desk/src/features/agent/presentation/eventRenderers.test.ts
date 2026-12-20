import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { ResearchRunEvent, ResearchRunSummary, RunEventCatalogEntry } from '@/features/researchRuns/types'
import { applyRunEnvelope } from '../events'
import { agentRunFromSummary, type AgentRunOutcome, type AgentStepEntry } from '../model'
import { narrationText, registerEventCatalog } from './eventRenderers'

/** A type of a plugin the desk has no handler for: its row comes from its presentation. */
const NOTED = 'inqtrix.probe.noted'
const HIDDEN = 'inqtrix.probe.counted'

function summary(): ResearchRunSummary {
  return {
    access: { mode: 'owner' },
    run_id: 'run_presented',
    status: 'running',
    queue_position: null,
    question: 'Was steht an?',
    stack: 'default',
    mode: 'agent_kernel',
    kind: 'agent',
    agent_overrides: {},
    created_at: 1_700_000_000,
    started_at: 1_700_000_001,
    finished_at: null,
    elapsed_seconds: null,
    snapshot: { current_node: 'agent_kernel', last_message: '' },
    error: null,
    events_url: '/v1/runs/run_presented/events',
  }
}

function envelope(sequence: number, type: string, data: Record<string, unknown>): ResearchRunEvent {
  return { type, run_id: 'run_presented', sequence, created_at: 1_700_000_100 + sequence, data }
}

function entry(type: string, overrides: Partial<RunEventCatalogEntry> = {}): RunEventCatalogEntry {
  return {
    type,
    owner: 'probe',
    durability: 'durable',
    schema_version: 1,
    schema_hash: '0000000000000000',
    entity_key: null,
    child_visible: false,
    projected_fields: [],
    presentation: { timeline: 'hidden', label_key: null, detail_fields: [] },
    ...overrides,
  }
}

describe('a type the desk has no handler for', () => {
  beforeEach(() => {
    registerEventCatalog([
      entry(NOTED, {
        entity_key: 'item_id',
        presentation: { timeline: 'step', label_key: 'agent.timeline.childRun', detail_fields: ['label'] },
      }),
      entry(HIDDEN),
    ])
    vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  })
  afterEach(() => {
    registerEventCatalog(undefined)
    vi.restoreAllMocks()
  })

  it('shows as its catalog entry presents it, one row per entity', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, envelope(1, NOTED, { item_id: 'a', label: 'Erster Stand' }))
    record = applyRunEnvelope(record, envelope(2, NOTED, { item_id: 'a', label: 'Zweiter Stand' }))
    record = applyRunEnvelope(record, envelope(3, NOTED, { item_id: 'b', label: 'Anderer Stand' }))
    record = applyRunEnvelope(record, envelope(4, HIDDEN, { item_id: 'c', label: 'nie gezeigt' }))

    expect(record.stepLog.map((step) => [step.kind, step.labelKey, step.detail])).toEqual([
      ['presented', 'agent.timeline.childRun', 'Zweiter Stand'],
      ['presented', 'agent.timeline.childRun', 'Anderer Stand'],
    ])
    expect([record.lastSequence, record.unknownEvents]).toEqual([4, undefined])
  })

  it('applies nothing of a type the catalog does not name, counts it and moves on', () => {
    const before = agentRunFromSummary(summary())
    const after = applyRunEnvelope(before, envelope(7, 'inqtrix.probe.unheard_of', { item_id: 'a', label: 'x' }))

    expect([after.stepLog, after.lastSequence, after.unknownEvents]).toEqual([[], 7, 1])
  })
})

describe('a transcript line of the runtime', () => {
  const NARRATION = 'inqtrix.agent.narration'

  /** A line as a row of *version*: the second names its template, a row of the first stored its prose. */
  function line(data: Record<string, unknown>, version = 2): AgentStepEntry {
    const record = applyRunEnvelope(agentRunFromSummary(summary()), {
      ...envelope(1, NARRATION, { narration_id: 'n-1', final: true, related: [], ...data }),
      schema_version: version,
    })
    return record.stepLog[0]
  }

  const OUTCOME: AgentRunOutcome = {
    outcomeId: 'run_presented:outcome', final: 'completed', review: 'completed',
    summary: 'Geprüft · ohne Befund', applied: 0, lines: [], marks: [],
  }

  it('is worded in the language the line carries, whatever the interface speaks', () => {
    // The function takes no locale of the interface: the line names its own.
    const compacted = { kind: 'change', template_key: 'kernel_context_compacted', params: { count: 1234 } }

    expect([
      narrationText(line({ ...compacted, language: 'de' })),
      narrationText(line({ ...compacted, language: 'en' })),
      narrationText(line({ ...compacted, params: { count: 1 }, language: 'de' })),
    ]).toEqual([
      'Kontext komprimiert: 1.234 ältere Nachrichten zusammengefasst und im Lauf-Archiv gesichert.',
      'Context compacted: 1,234 older messages summarized and kept in the run archive.',
      'Kontext komprimiert: 1 ältere Nachricht zusammengefasst und im Lauf-Archiv gesichert.',
    ])
  })

  it('names the tier that omits the review in the language of the run', () => {
    const waived = { kind: 'decision', template_key: 'kernel_review_waived', params: { tier: 'schnell' } }
    expect(narrationText(line({ ...waived, language: 'de' }))).toBe('Schnell · Ohne zusätzliche Prüfung')
    expect(narrationText(line({ ...waived, language: 'en' }))).toBe('Quick · No additional review')
    expect(narrationText(line({ ...waived, language: 'de', params: { tier: 'unlisted_tier' } })))
      .toBe('Unbekannte Stufe · Ohne zusätzliche Prüfung')
  })

  it('words a code and keeps a title as the server guarded it', () => {
    const child = { kind: 'finding', template_key: 'kernel_child_finished', language: 'de' }

    expect([
      narrationText(line({ ...child, params: { title: 'EU-Recht', coverage: 'partial' } })),
      narrationText(line({ ...child, params: { title: 'EU-Recht', coverage: 'most' } })),
    ]).toEqual(['Unterauftrag „EU-Recht“: abgeschlossen, Belege nur teilweise ausgewertet.', ''])
  })

  it('says the closing line of the review as the outcome record it names, once that record is there', () => {
    const closing = line({
      kind: 'finding', template_key: 'kernel_review_finished', language: 'de',
      related: [{ kind: 'phase', key: 'review' }, { kind: 'entity', key: 'run_presented:outcome' }],
    })

    expect([
      narrationText(closing),
      narrationText(closing, OUTCOME),
      narrationText(closing, { ...OUTCOME, outcomeId: 'run_other:outcome' }),
    ]).toEqual(['', 'Verifikations-Durchlauf: Geprüft · ohne Befund', ''])
  })

  it('shows a line stored with its text as it came, and says nothing for a template it does not know', () => {
    const stored = line({ kind: 'limit', text: 'Das feste serverseitige Tokenlimit ist erreicht.', phase: 'execution' }, 1)

    expect([
      narrationText(stored),
      stored.templateKey,
      narrationText(line({ kind: 'change', template_key: 'kernel_unheard_of', language: 'de' })),
      narrationText(line({ kind: 'change', template_key: 'constructor', language: 'de' })),
    ]).toEqual(['Das feste serverseitige Tokenlimit ist erreicht.', undefined, '', ''])
  })
})
