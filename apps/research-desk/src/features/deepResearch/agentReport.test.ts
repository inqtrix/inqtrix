import { describe, expect, it, vi } from 'vitest'

import { createAgentDemo } from '@/features/agent/demo'
import type { AgentArtifactRecord, AgentRunOutcome, AgentRunRecord, AgentSessionRecord } from '@/features/agent/model'
import type { ResearchDeskAction } from '@/features/researchDesk/state'
import type { ResearchRunEvent } from '@/features/researchRuns/types'
import { translations } from '@/i18n/translations'
import { agentReportView, agentSourceRows } from './agentReport'
import { figureWords } from './ResearchFigures'
import { agentResearchEntries, agentReportOf, researchAttention, reviewState } from './researchLibrary'

// The questions: which text is the report of a research of the Agent Desk,
// do its citations become links and its marks stay with that text, do its
// sources say where they come from, is a report no review read ever passed
// off as reviewed, and does the demo ask back first and stop when stopped?

const t = translations.de

function artifact(overrides: Partial<AgentArtifactRecord> = {}): AgentArtifactRecord {
  return {
    artifactId: 'deliverable-run-1',
    contentMarkdown: 'Die Pflicht gilt ab August 2026 [K1]. Anbieter suchen Partner [W1] und Beratung [W1].',
    createdAt: 1,
    kind: 'deliverable',
    refs: [
      { document_id: 'doc-1', excerpt: 'Artikel 113 regelt den Beginn.', label: 'K1', title: 'EU-AI-Act.pdf' },
      // A page of the web shows what the provider said, not a text the app never read.
      { excerpt: 'Text der Seite', label: 'W1', provider_snippet: 'Konsolidierung im Markt', title: 'Marktbericht', url: 'https://www.example.com/markt' },
    ],
    refsCount: 2,
    revision: 2,
    status: 'ready',
    title: 'Bericht',
    updatedAt: 2,
    updatedBy: 'agent',
    ...overrides,
  }
}

function outcome(overrides: Partial<AgentRunOutcome> = {}): AgentRunOutcome {
  return {
    applied: 0,
    final: 'completed',
    lines: [],
    marks: [
      { note: 'Nicht ausreichend belegt: W1 nennt keine Partner.', outputId: 'deliverable-run-1', quote: 'Anbieter suchen Partner [W1]', state: 'insufficient' },
      { note: 'Gehört zur Antwort.', outputId: 'chat', quote: 'Kurz', state: 'insufficient' },
    ],
    outcomeId: 'run-1:outcome',
    review: 'completed',
    summary: 'Geprüft · 3 Aussagen',
    ...overrides,
  }
}

function run(overrides: Partial<AgentRunRecord> = {}): AgentRunRecord {
  const report = artifact()
  return {
    approvals: [],
    approvalsStale: false,
    artifactOrder: [report.artifactId],
    artifacts: { [report.artifactId]: report },
    artifactsStale: false,
    childGates: {},
    children: {},
    clarifications: [],
    clarificationsStale: false,
    createdAt: '2026-11-25T08:00:01.000Z',
    kind: 'agent',
    lastSequence: 0,
    outcome: outcome(),
    phase: 'done',
    question: 'Welche Pflichten bringt der EU AI Act?',
    runId: 'run-1',
    status: 'completed',
    stepLog: [],
    touchedArtifacts: [],
    ...overrides,
  }
}

function session(runIds: string[]): AgentSessionRecord {
  return {
    createdAt: '2026-11-25T08:00:00.000Z',
    groupId: null,
    id: 'session-1',
    kind: 'deep-research',
    runIds,
    sourcePolicy: { knowledge: 'available', web: 'available' },
    title: 'Pflichten',
    updatedAt: '2026-11-25T08:00:00.000Z',
  }
}

describe('the report of a research of the Agent Desk', () => {
  it('is the newest document the runs wrote, else their answer, never a text still being written', () => {
    const answer = artifact({ artifactId: 'answer-run-1', kind: 'answer' })
    const writing = artifact({ artifactId: 'deliverable-run-2', status: 'writing' })
    const first = run({ artifactOrder: ['answer-run-1', 'deliverable-run-1'], artifacts: { 'answer-run-1': answer, 'deliverable-run-1': artifact() } })
    const second = run({ artifactOrder: ['deliverable-run-2'], artifacts: { 'deliverable-run-2': writing }, runId: 'run-2' })
    expect(agentReportOf([first, second])?.artifact.artifactId).toBe('deliverable-run-1')
    const onlyAnswer = run({ artifactOrder: ['answer-run-1'], artifacts: { 'answer-run-1': answer } })
    expect(agentReportOf([onlyAnswer])?.artifact.kind).toBe('answer')
    expect(agentReportOf([run({ artifactOrder: [], artifacts: {} })])).toBeNull()
  })

  it('makes its citations links, keeps the marks of its own text and passes the review on', () => {
    const view = agentReportView({ artifact: artifact(), run: run() })
    expect(view.markdown).toContain('[K1](#kref-K1)')
    expect(view.markdown).toContain('[W1](#kref-W1)')
    expect(view.marks).toEqual([{ note: 'Nicht ausreichend belegt: W1 nennt keine Partner.', quote: 'Anbieter suchen Partner [W1]', state: 'insufficient' }])
    expect(view.outcome?.summary).toBe('Geprüft · 3 Aussagen')
    // Not loaded yet: no text, and nothing pretends it is there.
    expect(agentReportView({ artifact: artifact({ contentMarkdown: undefined }), run: run() }).markdown).toBeNull()
    // Edited by the person since, the marks describe another text.
    expect(agentReportView({ artifact: artifact({ updatedBy: 'user' }), run: run() }).marks).toEqual([])
  })

  it('lists its sources by label: a page of the web with the provider\'s words, a passage of the knowledge with its own', () => {
    const rows = agentSourceRows(agentReportView({ artifact: artifact(), run: run() }))
    expect(rows.map((row) => [row.label, row.kind, row.domain, row.url, row.snippet, row.times])).toEqual([
      ['K1', 'knowledge', '', null, 'Artikel 113 regelt den Beginn.', 1],
      ['W1', 'web', 'example.com', 'https://www.example.com/markt', 'Konsolidierung im Markt', 2],
    ])
  })

  it('recognises a document even when its reader has an HTTP address', () => {
    const item = artifact({
      contentMarkdown: 'Passage [K1].',
      refs: [
        { document_id: 'doc', url: 'https://reader.example/v1/sources/doc', label: 'K1', title: 'Book' },
        { label: 'W1', url: 'https://example.org/', title: 'Previously used' },
      ],
    })
    const rows = agentSourceRows(agentReportView({ artifact: item, run: run() }))
    expect(rows).toHaveLength(1)
    expect(rows[0]).toMatchObject({ kind: 'knowledge', url: null, domain: '', times: 1 })
  })

  it('orders a repeated linked page by its first occurrence and skips an examined entry', () => {
    const item = artifact({
      contentMarkdown: 'First [E9](https://a.example/x), then [E2](https://b.example/y), last [E1](https://a.example/x).',
      refs: [{ label: 'E1', url: 'https://a.example/x' }, { label: 'E2', url: 'https://b.example/y' }],
    })
    expect(agentSourceRows(agentReportView({ artifact: item, run: run() })).map(s => [s.label, s.times]))
      .toEqual([['E1', 2], ['E2', 1]])
    const basis = artifact({
      contentMarkdown: 'Uncited.',
      refs: [{ label: 'E1', url: 'https://a.example/x', cited: false }],
    })
    expect(agentSourceRows(agentReportView({ artifact: basis, run: run() }))).toEqual([])
  })

  it('is never passed off as reviewed: no review that ran to its end says "Ohne Prüfung", an unknown one says nothing', () => {
    expect(reviewState(outcome())).toBe('checked')
    for (const review of ['unavailable', 'waived', 'not_run', 'none']) expect(reviewState(outcome({ review }))).toBe('unchecked')
    expect(reviewState(undefined)).toBeNull()

    const entry = (record: AgentRunRecord) => agentResearchEntries({ 'session-1': session([record.runId]) }, ['session-1'], { [record.runId]: record }, Date.now())[0]
    const reviewed = entry(run())
    expect(reviewed.review).toBe('checked')
    // The sources the report carries are those it cites.
    expect(reviewed.figures.cited).toBe(2)
    const unreviewed = entry(run({ outcome: outcome({ review: 'unavailable' }) }))
    expect(unreviewed.review).toBe('unchecked')
    expect(researchAttention(unreviewed)).toEqual({ kind: 'unreviewed' })
    // Its figure of the statements says so first, before any count.
    expect(figureWords(unreviewed.figures, t, true).claims).toEqual({ text: 'Ohne Prüfung', tone: 'attention' })
    // Every number has its words: the sources the report cites; while it runs,
    // how many are primary, or that none has been seen yet.
    expect(figureWords(reviewed.figures, t).sources).toBe('2 im Bericht zitiert')
    const running = { ...reviewed.figures, cited: null }
    expect(figureWords({ ...running, sources: 0 }, t).sources).toBe('keine gesichtet')
    expect(figureWords({ ...running, sources: 9, tiers: { ...running.tiers, primary: 3 } }, t).sources).toBe('3 primär')
    // Before its record arrived nothing is claimed either way.
    expect(entry(run({ outcome: undefined })).review).toBeNull()
    // A research that runs or failed has no review to name.
    expect(entry(run({ status: 'running' })).review).toBeNull()
    expect(researchAttention(entry(run({ outcome: outcome({ review: 'unavailable' }), status: 'failed' })))).toEqual({ kind: 'failed' })
  })
})

describe('the demo of a Deep Research', () => {
  function play(steps: (demo: ReturnType<typeof createAgentDemo>, runId: () => string) => void): ResearchRunEvent[] {
    const dispatched: ResearchDeskAction[] = []
    // The run the demo started last, as its summary named it.
    const runId = () => {
      const started = dispatched.findLast((action) => action.type === 'upsertAgentRunSummary')
      return started?.type === 'upsertAgentRunSummary' ? started.summary.run_id : ''
    }
    vi.useFakeTimers()
    vi.stubGlobal('window', globalThis)
    try {
      steps(createAgentDemo((action) => { dispatched.push(action) }), runId)
    } finally {
      vi.useRealTimers()
      vi.unstubAllGlobals()
    }
    return dispatched.flatMap((action) => (action.type === 'appendApiRunEvent' ? [action.event] : []))
  }
  const base = { agentTier: 'gruendlich', question: 'Welche Pflichten?', research: true, responseForm: 'canvas', sessionId: 'session-r' }
  const researchProgress = (events: ResearchRunEvent[]) => events.filter((event) => (
    event.type === 'inqtrix.agent.child.progress' && event.data.task_id === 'demo-research'
  ))

  it('asks back first, as "Gründlich" does at its gate, and researches once answered', () => {
    const waiting = play((demo) => {
      demo.submit({ ...base, autonomy: 'balanced' })
      vi.advanceTimersByTime(60_000)
    })
    expect(waiting.map((event) => event.type)).toContain('inqtrix.run.waiting')
    expect(researchProgress(waiting)).toEqual([])

    const answered = play((demo, runId) => {
      demo.submit({ ...base, autonomy: 'balanced' })
      vi.advanceTimersByTime(5_000)
      void demo.answerClarification(runId(), `clr-${runId()}`, { answer: 'Nur EU' })
      vi.advanceTimersByTime(60_000)
    })
    expect(researchProgress(answered).length).toBeGreaterThan(0)
    // The review marks a passage of the report, the text the research delivers.
    const record = answered.find((event) => event.type === 'inqtrix.agent.outcome')
    const marks = record?.data.marks as { output_id: string; quote: string }[]
    expect(marks.map((mark) => mark.output_id)).toEqual([`deliverable-${record?.run_id}`])
    expect(answered.map((event) => event.type).at(-1)).toBe('inqtrix.run.completed')
  })

  it('researches straight away for a run that decides for itself', () => {
    const events = play((demo) => {
      demo.submit({ ...base, autonomy: 'autonomous' })
      vi.advanceTimersByTime(60_000)
    })
    expect(events.map((event) => event.type)).not.toContain('inqtrix.run.waiting')
    expect(researchProgress(events).length).toBeGreaterThan(0)
  })

  it('plays nothing more of a run once it is stopped', () => {
    const stopped = play((demo, runId) => {
      demo.submit({ ...base, autonomy: 'autonomous' })
      vi.advanceTimersByTime(1_500)
      demo.cancel(runId())
      vi.advanceTimersByTime(60_000)
    })
    const types = stopped.map((event) => event.type)
    expect(types.at(-1)).toBe('inqtrix.run.cancelled')
    expect(types).not.toContain('inqtrix.run.completed')
  })
})
