import { isValidElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DEMO_OPERATION_DESCRIPTORS } from '../demoOperationDescriptors'
import { registerOperationDescriptors } from '../presentation/operationDescriptors'

import { createEmptyProjectState } from '@/features/project/seedProject'
import { researchDeskReducer } from '@/features/researchDesk/state'
import {
  ANSWER_DELTA_TYPE,
  applyAnswerFrame,
  applyLiveGap,
  liveAfterRow,
  liveDegraded,
  type LiveAnswer,
} from '@/features/researchRuns/liveFrames'
import type { ResearchRunEvent, ResearchRunStatus, ResearchRunSummary } from '@/features/researchRuns/types'
import { translations } from '@/i18n/translations'
import { createRunEventCoalescer } from '../deltaCoalescer'
import { agentRunFromSummary, type AgentChildProgressRecord, type AgentRunOutcome } from '../model'
import { currentAgentControlFetchFailures } from '../useAgentControlApi'
import {
  activityText,
  AgentRunTurn,
  DelegatedChildRows,
  EvidenceReadGroup,
  type AgentTimelineActions,
} from './AgentTimeline'

const localeState = vi.hoisted(() => ({ locale: 'de' as 'de' | 'en' }))
// The lane renders without a DOM, so no click can open a disclosure: a
// test that needs its content expands every disclosure through this flag.
const disclosureState = vi.hoisted(() => ({ expanded: false }))

vi.mock('@/i18n/LocaleProvider', () => ({
  useLocale: () => ({ locale: localeState.locale, t: translations[localeState.locale] }),
}))

vi.mock('../AgentDisclosure', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../AgentDisclosure')>()
  return {
    AgentDisclosure: (props: Parameters<typeof actual.AgentDisclosure>[0]) => (
      disclosureState.expanded
        ? <div data-testid={props.testId}>{props.summary}{props.children}</div>
        : <actual.AgentDisclosure {...props} />
    ),
  }
})

function run() {
  return agentRunFromSummary({
    run_id: 'run_activity', status: 'running', queue_position: null,
    question: 'Vergleiche die vorhandenen Quellen.', stack: 'default',
    access: { mode: 'owner' },
    mode: 'agent_kernel', kind: 'agent', agent_overrides: { autonomy: 'balanced' },
    created_at: 1_700_000_000, started_at: 1_700_000_001, finished_at: null,
    elapsed_seconds: null, snapshot: { current_node: 'agent_kernel', last_message: '' },
    error: null, events_url: '/v1/runs/run_activity/events',
  })
}

const actions = {} as AgentTimelineActions

/** The summary of a running agent run, as the run list brings it. */
function agentSummary(runId: string): ResearchRunSummary {
  return {
    access: { mode: 'owner' }, run_id: runId, status: 'running', queue_position: null,
    question: 'Wie hoch sind die Zölle?', stack: 'default', mode: 'agent_kernel', kind: 'agent',
    session_id: `s-${runId}`, agent_overrides: {}, created_at: 1_700_000_000, started_at: 1_700_000_001,
    finished_at: null, elapsed_seconds: null, snapshot: {}, error: null, events_url: `/v1/runs/${runId}/events`,
  }
}

/** A live text frame of the first attempt of `msg_1`, as the stream hands it on. */
function liveFrame(runId: string, ordinal: number, offset: number, delta: string): ResearchRunEvent {
  return {
    type: ANSWER_DELTA_TYPE, run_id: runId, segment_id: 'seg_1', attempt: 1,
    data: { message: { message_id: 'msg_1', attempt: 1 }, ordinal, offset, delta, after_sequence: 0, received_at: 1 },
  } as unknown as ResearchRunEvent
}

function addAnswer(record: ReturnType<typeof run>, withSources = true, writing = false) {
  record.artifactOrder = ['answer']
  record.artifacts.answer = {
    artifactId: 'answer', kind: 'answer', title: 'Ergebnis',
    status: writing ? 'writing' : 'ready', revision: 1, updatedBy: 'agent',
    refsCount: withSources ? 1 : 0, createdAt: 1, updatedAt: 2,
    contentMarkdown: 'Abschließende Einordnung des Auftrags.',
    refs: withSources ? [{ label: 'W1', url: 'https://example.org/source', title: 'Beleg' }] : [],
  }
}


beforeEach(() => registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS))
afterEach(() => registerOperationDescriptors([]))

describe('who asked the question of a turn', () => {
  const turn = (access: { mode: 'owner' } | { mode: 'shared'; permission: 'edit' | 'view' }) => {
    const record = run()
    record.access = access
    return renderToStaticMarkup(<AgentRunTurn actions={actions} historical run={record} />)
  }
  afterEach(() => {
    localeState.locale = 'de'
  })

  it('calls the reader the author of their own run', () => {
    expect(turn({ mode: 'owner' })).toContain('<span>Du</span>')
    expect(turn({ mode: 'owner' })).not.toContain('<span>Inhaber</span>')
  })

  it('never calls the reader the author of a run someone shared with them', () => {
    // A recipient's own question opens their own session, so a shared turn
    // always carries the owner's words. The server sends no name for it.
    for (const permission of ['view', 'edit'] as const) {
      const html = turn({ mode: 'shared', permission })
      expect(html).toContain('<span>Inhaber</span>')
      expect(html).not.toContain('<span>Du</span>')
    }
  })

  it('says the same in English', () => {
    localeState.locale = 'en'
    const html = turn({ mode: 'shared', permission: 'view' })
    expect(html).toContain('<span>Owner</span>')
    expect(html).not.toContain('<span>You</span>')
  })
})

describe('the failure line of a turn', () => {
  it('keeps a $ pattern in the failure text as written', () => {
    const record = run()
    record.status = 'failed'
    record.error = 'Budget $& Plan'
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} historical run={record} />)
    expect(html).toContain('Fehlgeschlagen: Budget $&amp; Plan')
  })
})

/** The buttons of an element tree that carry a name and a click: pressed without a DOM. */
function pressable(node: unknown): Array<{ label: string; press: () => void }> {
  if (Array.isArray(node)) return node.flatMap(pressable)
  if (!isValidElement(node)) return []
  const props = node.props as { 'aria-label'?: string; children?: unknown; onClick?: () => void }
  const own = props.onClick && props['aria-label'] ? [{ label: props['aria-label'], press: props.onClick }] : []
  return [...own, ...pressable(props.children)]
}

describe('the children of a delegation', () => {
  // A batch starts its children at once: each has a row of its own, in the
  // order of its assignments, with a stop of its own while it works.
  const child = (
    childRunId: string,
    taskId: string,
    overrides: Partial<AgentChildProgressRecord> = {},
  ): AgentChildProgressRecord => ({
    childRunId,
    // Each hangs at the delegation's call, a child of the run itself.
    parentInvocationId: 'call_batch',
    path: [childRunId],
    runStatus: 'running',
    snapshot: { current_node: 'search', total_queries: 2 },
    startedAt: 1_700_000_100,
    taskId,
    ...overrides,
  })
  const delegation = (children: AgentChildProgressRecord[]) => {
    const record = run()
    record.status = 'waiting_for_children'
    record.stepLog = [{
      activityKey: 'tool:call_batch',
      activityOperationCode: 'delegate_batch',
      at: 1,
      detail: 'Zwei Stränge untersuchen',
      kind: 'activity',
      seq: 1,
      status: 'running',
    }]
    record.children = Object.fromEntries(children.map((item) => [item.childRunId, item]))
    return record
  }
  const rows = (html: string) => html.split('data-testid="agent-child-progress"').slice(1)

  it('keeps incomplete assignments numbered after their batch returns', () => {
    const record = delegation([
      child('a', 'call_batch:0', { runStatus: 'completed' }),
      child('b', 'call_batch:1', { runStatus: 'failed', errorCode: 'budget_exhausted' }),
      child('c', 'call_batch:2', { runStatus: 'cancelled' }),
      child('d', 'call_batch:3', { runStatus: 'completed', snapshot: { stop_reason: 'model_calls' } }),
    ])
    record.stepLog[0].status = 'completed'
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} historical run={record} />)
    const found = rows(html)
    expect(found).toHaveLength(3)
    expect(found[0]).toContain('Unterauftrag 2 · fehlgeschlagen')
    expect(found[0]).toContain(translations.de.agent.timeline.failureCodes.budget_exhausted)
    expect(found[1]).toContain('Unterauftrag 3 · abgebrochen')
    expect(found[2]).toContain('Unterauftrag 4 · Teilergebnis · Grenze erreicht (Modellaufrufe)')
    expect(html.split('data-testid="agent-activity-item"')[1].split('</p>')[0]).not.toContain('text-success')
  })

  it('gives each child of a batch its own row with its own stop, in the order of the assignments', () => {
    // The second assignment reported first: the rows still follow the assignments.
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} historical run={delegation([
      child('child-b', 'call_batch:1', { snapshot: { current_node: 'plan' } }),
      child('child-a', 'call_batch:0'),
    ])} />)
    const found = rows(html)
    expect(found).toHaveLength(2)
    expect(found[0]).toContain('Unterauftrag 1 · Sucht · 2 Suchanfragen')
    expect(found[0]).toContain('aria-label="Unterauftrag 1 stoppen"')
    expect(found[1]).toContain('Unterauftrag 2 · Plant die Suche')
    expect(found[1]).toContain('aria-label="Unterauftrag 2 stoppen"')
  })

  it("stops a child by the child's own id, never by its parent's", () => {
    const record = delegation([child('child-a', 'call_batch:0'), child('child-b', 'call_batch:1')])
    const cancelChildRun = vi.fn()
    const stops = pressable(DelegatedChildRows({
      actions: { ...actions, cancelChildRun },
      delegated: [record.children['child-a'], record.children['child-b']],
      locale: 'de',
      run: record,
      t: translations.de,
    }))
    expect(stops.map((stop) => stop.label)).toEqual(['Unterauftrag 1 stoppen', 'Unterauftrag 2 stoppen'])

    stops[1].press()

    expect(cancelChildRun.mock.calls).toEqual([[record.runId, 'child-b']])
  })

  it('says a stop was asked for until the child ended, then that it stopped, and offers no second stop', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} historical run={delegation([
      child('child-a', 'call_batch:0', { cancelRequested: true }),
      child('child-b', 'call_batch:1', { cancelRequested: true, runStatus: 'cancelled' }),
      child('child-c', 'call_batch:2'),
    ])} />)
    const [requested, stopped, working] = rows(html)
    expect(requested).toContain('Unterauftrag 1 · Abbruch angefordert')
    expect(requested).not.toContain('stoppen"')
    expect(stopped).toContain('Unterauftrag 2 · gestoppt')
    expect(stopped).not.toContain('stoppen"')
    expect(working).toContain('aria-label="Unterauftrag 3 stoppen"')
  })

  it('offers no stop in a run shared for viewing', () => {
    const record = delegation([child('child-a', 'call_batch:0')])
    record.access = { mode: 'shared', permission: 'view' }
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} historical run={record} />)
    expect(rows(html)[0]).toContain('Unterauftrag · Sucht · 2 Suchanfragen')
    expect(html).not.toContain('Unterauftrag stoppen')
  })
})

describe('the Stufe in the header of the question', () => {
  const tierOf = (html: string) =>
    html.match(/data-testid="agent-run-tier"[^>]*>([^<]*)</)?.[1] ?? null
  const turn = (overrides: Record<string, unknown>, status: ResearchRunStatus = 'running') => {
    const record = agentRunFromSummary({
      run_id: 'run_tier', status, queue_position: null,
      question: 'Welche Fristen gelten?', stack: 'default',
      access: { mode: 'owner' },
      mode: 'agent_kernel', kind: 'agent',
      agent_overrides: { autonomy: 'balanced', ...overrides },
      created_at: 1_700_000_000, started_at: 1_700_000_001, finished_at: null,
      elapsed_seconds: null, snapshot: { current_node: 'agent_kernel', last_message: '' },
      error: null, events_url: '/v1/runs/run_tier/events',
    })
    return renderToStaticMarkup(<AgentRunTurn actions={actions} historical run={record} />)
  }
  afterEach(() => {
    localeState.locale = 'de'
  })

  it.each(['running', 'queued', 'waiting_for_input'] as const)('names the Stufe while the run is %s', (status) => {
    // The settings line appears only once a turn has ended; the header is
    // where a running turn shows what it was started with.
    expect(tierOf(turn({ tier: 'schnell' }, status))).toBe('Schnell')
  })

  it('names the Stufe of a finished run as well', () => {
    expect(tierOf(turn({ tier: 'gruendlich' }, 'completed'))).toBe('Gründlich')
  })

  it('calls a Tief run "Tief", not "Deep"', () => {
    const html = turn({ tier: 'tief', depth: 'deep' })
    expect(tierOf(html)).toBe('Tief')
    expect(html).not.toContain('>Deep<')
  })

  it('does not infer a tier from an unrelated legacy field', () => {
    expect(tierOf(turn({ depth: 'deep' }))).toBeNull()
  })

  it('shows nothing for a run without Stufe or depth', () => {
    expect(tierOf(turn({}))).toBeNull()
  })

  it('names the Stufe in English for an English desk', () => {
    localeState.locale = 'en'
    expect(tierOf(turn({ tier: 'schnell' }))).toBe('Quick')
  })
})

describe('run settings in the transcript', () => {
  const settingsRun = (status: 'completed' | 'failed') => {
    const record = agentRunFromSummary({
      run_id: 'run_settings', status, queue_position: null,
      question: 'Welche Pflichten gelten?', stack: 'default',
      access: { mode: 'owner' },
      mode: 'agent_kernel', kind: 'agent',
      agent_overrides: { autonomy: 'balanced', tier: 'gruendlich' },
      created_at: 1_700_000_000, started_at: 1_700_000_001, finished_at: 1_700_000_090,
      elapsed_seconds: 89,
      snapshot: {
        current_node: 'agent_kernel', last_message: '',
        execution: {
          effective_mode: 'agent_kernel', response_form: 'chat', tier: 'gruendlich',
          model: 'gpt-5.4', reasoning_effort: 'medium',
          source_policy: { web: 'disabled', knowledge: 'available' },
          knowledge_scope: 'all', knowledge_collection_count: 3,
          consent_reason: 'permission_policy',
          tool_use_counts: { web: 0, knowledge: 7 },
        },
      },
      error: status === 'failed' ? { message: 'boom', type: 'run_failed' } : null,
      events_url: '/v1/runs/run_settings/events',
    })
    record.phase = status === 'completed' ? 'done' : 'failed'
    return record
  }

  it('states the conditions of a completed turn on the recap', () => {
    const record = settingsRun('completed')
    addAnswer(record)
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    const line = html.match(/data-testid="agent-run-settings"[^>]*>([^<]*)</)
    expect(line?.[1]).toBe(
      'Automatisch · Nachfragen · Gründlich · gpt-5.4 · Aufwand mittel · Web aus · Wissen 7 Suchen (alle Sammlungen)',
    )
    expect(html.indexOf('data-testid="agent-run-settings"'))
      .toBeGreaterThan(html.indexOf(translations.de.agent.timeline.recapTitle))
    expect(html).toContain(`aria-label="${translations.de.agent.timeline.recapSettingsLabel}"`)
  })

  it('states them for a failed turn as well', () => {
    const html = renderToStaticMarkup(
      <AgentRunTurn actions={actions} run={settingsRun('failed')} historical />,
    )
    expect(html.match(/data-testid="agent-run-settings"/g)).toHaveLength(1)
    expect(html).toContain('Wissen 7 Suchen (alle Sammlungen)')
  })
})

describe('the rules a turn ran under', () => {
  const line = (html: string) =>
    html.match(/data-testid="agent-run-requirement"[^>]*>([^<]*)</)?.[1] ?? null

  function withRules(
    rules: { templateId: string; label: string; revision: number; title?: string }[],
    review = 'assignment',
    ruleTitles?: Record<string, string>,
  ) {
    const record = run()
    record.requirementMeta = { freeTextChars: 0, review, rules }
    return renderToStaticMarkup(
      <AgentRunTurn actions={actions} historical run={record} ruleTitles={ruleTitles} />,
    )
  }

  it('names each rule with its frozen revision under the question', () => {
    const html = withRules([{ label: 'Executive Briefing', revision: 3, templateId: 'pt_brief' }])
    // The review is OWED when the run starts — the line names the pass,
    // never a verdict the run has not reached yet.
    expect(line(html)).toBe('Regel: Executive Briefing (Rev. 3) · Prüfdurchgang gegen den Auftrag')
    expect(html.indexOf('data-testid="agent-run-requirement"'))
      .toBeGreaterThan(html.indexOf('inqtrix-user-bubble'))
  })

  it('names a rule by the title the pill showed, by its handle once the catalog lost it', () => {
    // The event carries the template handle; before sending the user saw
    // the title. The same rule must not read differently afterwards.
    const html = withRules(
      [
        { label: 'briefing', revision: 3, templateId: 'pt_brief' },
        { label: 'lektor', revision: 1, templateId: 'pt_gone' },
      ],
      'assignment',
      { pt_brief: 'Executive Briefing' },
    )
    expect(line(html)).toBe(
      'Regeln: Executive Briefing (Rev. 3) · lektor (Rev. 1) · Prüfdurchgang gegen den Auftrag',
    )
  })

  it('names a rule by the title it was attached under, before the catalog title and the handle', () => {
    // The library renamed the rule since: the run's line keeps the name the
    // rule had when it was attached, as its frozen revision does.
    const html = withRules(
      [
        { label: 'briefing', revision: 3, templateId: 'pt_brief', title: 'Executive Briefing' },
        { label: 'ton', revision: 1, templateId: 'pt_ton' },
        { label: 'lektor', revision: 2, templateId: 'pt_gone' },
      ],
      'assignment',
      { pt_brief: 'Neuer Name', pt_ton: 'Ton und Stil' },
    )
    expect(line(html)).toBe(
      'Regeln: Executive Briefing (Rev. 3) · Ton und Stil (Rev. 1) · lektor (Rev. 2) · Prüfdurchgang gegen den Auftrag',
    )
  })

  it('says when no review pass checks the result', () => {
    const html = withRules(
      [
        { label: 'Executive Briefing', revision: 3, templateId: 'pt_brief' },
        { label: 'Lektor', revision: 1, templateId: 'pt_lektor' },
      ],
      'none',
    )
    expect(line(html)).toBe(
      'Regeln: Executive Briefing (Rev. 3) · Lektor (Rev. 1) · angewendet, ohne Prüfdurchgang',
    )
  })

  it('renders a review value it does not know without claiming one', () => {
    expect(line(withRules([{ label: 'Lektor', revision: 2, templateId: 'pt_lektor' }], 'per_section')))
      .toBe('Regel: Lektor (Rev. 2)')
  })

  it('says when the review judges each rule on its own', () => {
    expect(line(withRules([{ label: 'Lektor', revision: 2, templateId: 'pt_lektor' }], 'per_rule')))
      .toBe('Regel: Lektor (Rev. 2) · Prüfung je Regel')
    localeState.locale = 'en'
    try {
      expect(line(withRules([{ label: 'Lektor', revision: 2, templateId: 'pt_lektor' }], 'per_rule')))
        .toBe('Rule: Lektor (rev. 2) · reviewed rule by rule')
    } finally {
      localeState.locale = 'de'
    }
  })

  it('speaks English for an English desk', () => {
    localeState.locale = 'en'
    try {
      expect(line(withRules([{ label: 'Lektor', revision: 2, templateId: 'pt_lektor' }], 'none')))
        .toBe('Rule: Lektor (rev. 2) · applied, no review pass')
      expect(line(withRules([{ label: 'Lektor', revision: 2, templateId: 'pt_lektor' }])))
        .toBe('Rule: Lektor (rev. 2) · review pass against the task')
    } finally {
      localeState.locale = 'de'
    }
  })

  it('shows no line for a turn without rules', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={run()} historical />)
    expect(line(html)).toBeNull()
  })
})

describe('agent activity transcript', () => {
  it.each([true, false])('places the finished work plan after the answer and before its sources and actions (sources=%s)', (withSources) => {
    const record = run()
    record.status = 'completed'
    record.phase = 'done'
    record.todos = [{ content: 'Auftrag bearbeiten', status: 'completed' }]
    addAnswer(record, withSources)
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    const body = html.indexOf('Abschließende Einordnung des Auftrags.')
    const plan = html.indexOf('data-testid="agent-todo-list"')
    const copy = html.indexOf(`aria-label="${translations.de.agent.timeline.answerCopy}"`)
    expect(body).toBeGreaterThan(-1)
    expect(plan).toBeGreaterThan(body)
    expect(copy).toBeGreaterThan(plan)
    expect(html.match(/data-testid="agent-todo-list"/g)).toHaveLength(1)
    expect(html).toContain('aria-expanded="false"')
    const sources = html.indexOf('data-testid="agent-sources"')
    if (withSources) {
      expect(sources).toBeGreaterThan(plan)
      expect(copy).toBeGreaterThan(sources)
    } else {
      expect(sources).toBe(-1)
    }
  })

  it('folds the one work plan once the answer is written, its finished steps finished', () => {
    // The plan read "running" while the answer was already being written.
    const record = run()
    record.todos = [
      { content: 'Quellen sammeln', status: 'in_progress' },
      { content: 'Ergebnis formulieren', status: 'pending' },
    ]
    record.stepLog = [{
      seq: 1, at: 1, kind: 'activity', activityKey: 'tool:call_1', activityOperationCode: 'web_instant',
      status: 'completed', todoIndex: 0,
    }]
    const before = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(before).toContain('Quellen sammeln')
    expect(before).not.toContain('data-testid="agent-todo-toggle"')

    addAnswer(record, true, true)
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html.match(/data-testid="agent-todo-list"/g)).toHaveLength(1)
    expect(html).toMatch(/data-testid="agent-todo-toggle"[^>]*>.*1\/2 als erledigt gemeldet/)
    expect(html).not.toContain('Quellen sammeln')
    expect(html).not.toContain('data-testid="agent-sources"')
    // The reported list stays as the model wrote it.
    expect(record.todos[0].status).toBe('in_progress')
  })

  it('names an unavailable quality review in the collapsed completion recap', () => {
    const record = run()
    record.status = 'completed'
    record.phase = 'done'
    record.lastSequence = 2
    record.stepLog = [{ kind: 'activity', activityKind: 'critic_unavailable', status: 'failed', seq: 1, at: 1 }]
    record.outcome = {
      outcomeId: 'run_activity:outcome', final: 'completed', review: 'unavailable',
      summary: 'Prüfung nicht auswertbar, Ergebnis ungeprüft', applied: 0, lines: [], marks: [],
    }
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).toContain('Prüfung nicht auswertbar, Ergebnis ungeprüft')
  })
  it('keeps parallel evidence reads active until every invocation settles', () => {
    const record = run()
    record.activity = { kind: 'searching', detail: '', at: 1, operationCode: 'read_evidence', status: 'completed' }
    record.stepLog = [
      { seq: 1, at: 1, kind: 'activity', activityOperationCode: 'read_evidence', status: 'running' },
      { seq: 2, at: 1, kind: 'activity', activityOperationCode: 'read_evidence', status: 'completed' },
    ]
    expect(activityText(record, translations.de, 'de')).toBe('Belege nachlesen · 2 Abrufe · 1/2 abgeschlossen')
    record.stepLog[0].status = 'completed'
    expect(activityText(record, translations.de, 'de')).toBe('Vorhandene Belege aufgerufen · 2 Abrufe')
    record.status = 'waiting_for_approval'
    expect(activityText(record, translations.de, 'de')).toBe(translations.de.agent.activity.waitingApproval)
  })

  it('exposes long activity text as a keyboard-operable disclosure', () => {
    const record = run()
    record.stepLog = [{ seq: 1, at: 1, kind: 'activity', activityOperationCode: 'run_deep_mission', detail: 'Ein ausführlicher Auftrag', status: 'running' }]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).toMatch(/<button[^>]*aria-expanded="false"[^>]*data-testid="agent-activity-text"/)
  })

  it('summarizes retained evidence reads without filling the main transcript with ids', () => {
    const record = run()
    record.stepLog = Array.from({ length: 5 }, (_, index) => ({
      seq: index + 1, at: 1_700_000_010 + index, kind: 'activity' as const,
      activityOperationCode: 'read_evidence', activityKey: `tool:${index}`,
      detail: JSON.stringify({ reference_id: `ref_private_${index}` }), status: 'completed',
    }))
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).toContain('Vorhandene Belege aufgerufen · 5 Abrufe')
    expect(html).toContain('aria-expanded="false"')
    expect(html).not.toContain('ref_private_')
    expect(html).not.toContain('read_evidence')
  })

  it('keeps a model-reported active todo static while the real activity has its own indicator', () => {
    const record = run()
    record.todos = [{ content: 'Recherche durchführen', status: 'in_progress' }]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    const start = html.indexOf('data-testid="agent-todo-list"')
    expect(start).toBeGreaterThan(-1)
    const todo = html.slice(start, html.indexOf('</div>', start))
    expect(todo).toContain('Aufgabenplan')
    expect(todo).toContain('Recherche durchführen')
    expect(todo).not.toContain('inqtrix-running-dot')
    expect(html).toContain('role="status"')
  })

  it.each([
    ['workflow_contract_changed', translations.de.agent.timeline.cancelledWorkflowChanged],
    ['workflow_retired', translations.de.agent.timeline.cancelledWorkflowRetired],
  ])('says why its binding ended the run and offers to start again (%s)', (reason, text) => {
    const record = run()
    record.status = 'cancelled'
    record.cancelReason = reason
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).toContain(text.replace(/"/g, '&quot;'))
    expect(html).toContain('data-testid="agent-run-restart"')
    expect(html).toContain(translations.de.agent.timeline.restartRun)
  })

  it('says the restart could not read the question, next to the run it concerns', () => {
    const record = run()
    record.status = 'cancelled'
    record.cancelReason = 'cancelled_by_admin'
    const failed = { ...actions, restartNotice: { kind: 'read_failed', runId: record.runId } } as AgentTimelineActions
    const other = { ...actions, restartNotice: { kind: 'read_failed', runId: 'run_other' } } as AgentTimelineActions

    const html = renderToStaticMarkup(<AgentRunTurn actions={failed} run={record} historical />)

    expect(html).toContain('data-testid="agent-run-restart-failed"')
    expect(html).toContain(translations.de.agent.timeline.restartReadFailed)
    expect(renderToStaticMarkup(<AgentRunTurn actions={other} run={record} historical />))
      .not.toContain('data-testid="agent-run-restart-failed"')
  })

  it('asks before the restart replaces a draft, and describes the button in words', () => {
    const record = run()
    record.status = 'cancelled'
    record.cancelReason = 'cancelled_by_admin'
    const asking = {
      ...actions,
      restartNotice: { kind: 'replace', question: 'Was gilt?', runId: record.runId },
    } as AgentTimelineActions

    const html = renderToStaticMarkup(<AgentRunTurn actions={asking} run={record} historical />)

    expect(html).toContain(translations.de.agent.timeline.restartReplacePrompt)
    expect(html).toContain('data-testid="agent-run-restart-replace-confirm"')
    expect(html).toContain(translations.de.agent.timeline.restartKeepDraft)
    expect(html).toContain(`aria-describedby="agent-run-restart-hint-${record.runId}"`)
    expect(html).toContain(`id="agent-run-restart-hint-${record.runId}"`)
  })

  it.each([
    ['failed', 'server_restarted'],
    ['failed', 'provider_error'],
    ['cancelled', 'client_requested_cancel'],
  ] as const)('offers a new start after every end but completion (%s, %s)', (status, reason) => {
    // A restart of the server ends every open run of the process before,
    // parked ones too: the way on must not hang on why a run ended.
    const record = run()
    record.status = status
    if (status === 'failed') record.errorCode = reason
    else record.cancelReason = reason
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).toContain('data-testid="agent-run-restart"')
  })

  it.each([
    ['client_requested_cancel', 'data-icon="X"', 'text-muted-foreground'],
    ['cancelled_while_waiting', 'data-icon="X"', 'text-muted-foreground'],
    ['cancelled_by_admin', 'data-icon="AlertTriangle"', 'text-destructive'],
  ] as const)('marks a stop apart from an end the system made (%s)', (reason, icon, tone) => {
    // A stop the reader asked for once read as a failure: red, with a
    // warning sign.
    const record = run()
    record.status = 'cancelled'
    record.cancelReason = reason
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    const start = html.indexOf('data-testid="agent-run-end"')
    expect(start).toBeGreaterThan(-1)
    const notice = html.slice(start, html.indexOf('</p>', start))
    expect(notice).toContain(icon)
    expect(notice).toContain(tone)
  })

  it('offers no new start for a completed run', () => {
    const record = run()
    record.status = 'completed'
    addAnswer(record)
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).not.toContain('data-testid="agent-run-restart"')
  })

  it('ends a run that took its partial state without the green "work done"', () => {
    // The person took what was gathered at the step limit: the run is
    // completed, but the work is not.
    const record = run()
    record.status = 'completed'
    record.partialResult = true
    addAnswer(record)
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).toContain(translations.de.agent.timeline.recapPartialTitle)
    expect(html).not.toContain(translations.de.agent.timeline.recapTitle)
    expect(html).toContain('data-run-recap="partial"')

    record.partialResult = false
    const done = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(done).toContain(translations.de.agent.timeline.recapTitle)
    expect(done).toContain('data-run-recap="complete"')
  })

  it('labels completed model todos as reported when the run was cancelled', () => {
    const record = run()
    record.status = 'cancelled'
    record.todos = [{ content: 'Ergebnis aufbereiten', status: 'completed' }]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).toContain('Abgebrochen')
    expect(html).toContain('1/1 als erledigt gemeldet')
    expect(html).not.toContain('role="status"')
  })

  it.each([
    [{ evidenceLimit: true }, 'data-icon="Info"', 'text-muted-foreground'],
    [{ fallback: true }, 'data-icon="AlertTriangle"', 'text-warning'],
  ] as const)('marks an evidence note apart from a fallback row (%o)', (flag, icon, tone) => {
    const record = run()
    record.stepLog = [{
      seq: 1, at: 1, kind: 'activity', activityOperationCode: 'task.evidence_partial',
      detail: 'Teilaufgabe „Marktlage“: 3 Quellen nicht ausgewertet', status: 'completed', ...flag,
    }]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    const start = html.indexOf('data-testid="agent-activity-item"')
    expect(start).toBeGreaterThan(-1)
    const rowStart = html.lastIndexOf('<p', start)
    const row = html.slice(rowStart, html.indexOf('</p>', start))
    expect(row).toContain('Teilaufgabe „Marktlage“: 3 Quellen nicht ausgewertet')
    expect(row).toContain(icon)
    expect(row).toContain(tone)
    expect(row).not.toContain('data-icon="Check"')
  })

  it('keeps failed evidence reads visible in the collapsed summary', () => {
    const record = run()
    record.stepLog = [{
      seq: 1, at: 1_700_000_010, kind: 'activity', activityOperationCode: 'read_evidence',
      status: 'failed', error: 'Herkunft nicht erreichbar',
    }]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).toContain('Belegabruf fehlgeschlagen')
  })

  it.each([
    ['waiting_for_approval', 'Belegabruf noch offen'],
    ['cancelled', 'Belegabruf beendet · 0/1 abgeschlossen'],
  ] as const)('does not present unfinished reads as ongoing work in %s', (runStatus, expected) => {
    const html = renderToStaticMarkup(<EvidenceReadGroup
      entries={[{ seq: 1, at: 1, kind: 'activity', activityOperationCode: 'read_evidence', status: 'running' }]}
      historical
      runStatus={runStatus}
      t={translations.de}
    />)
    expect(html).toContain(expected)
    expect(html).not.toContain('Belege nachlesen ·')
  })
})

describe('a finished task in the transcript', () => {
  const RESULT = 'EU-Leitlinien vom 02.09. sind veröffentlicht.'
  function taskRun(summary: string, title: string | null = 'Regulierung erfassen') {
    const record = run()
    record.stepLog = [
      {
        seq: 1, at: 1, kind: 'task_finished', taskId: 't1', status: 'completed',
        ...(title ? { title } : {}), ...(summary ? { result: summary } : {}),
      },
      { seq: 2, at: 2, kind: 'narration', narrationId: 'n-task-t1', detail: 'task', text: `Regulierung erfassen: ${RESULT}` },
    ]
    return record
  }

  it('states its result once, on the task row', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={taskRun(RESULT)} historical />)
    expect(html.split(RESULT)).toHaveLength(2)
    expect(html).not.toContain(`Regulierung erfassen: ${RESULT}`)
  })

  it('keeps the narration when the row has no result to show', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={taskRun('')} historical />)
    expect(html).toContain(`Regulierung erfassen: ${RESULT}`)
  })

  it('names a task stored without its title by its result line, once', () => {
    // A run stored before task events carried titles: the result line opens
    // with the title, and where that title ends cannot be read back.
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={taskRun(RESULT, null)} historical />)
    expect(html.split(`Regulierung erfassen: ${RESULT}`)).toHaveLength(2)
    expect(html).not.toContain('>t1<')
  })
})

describe('a transcript line of the runtime', () => {
  afterEach(() => {
    localeState.locale = 'de'
  })

  it('reads in the language of the line, not of the interface', () => {
    localeState.locale = 'en'
    const record = run()
    record.stepLog = [{
      seq: 1, at: 1, kind: 'narration', narrationId: 'ctx_1_abcd1234', detail: 'change',
      templateKey: 'kernel_context_compacted', params: { count: 4 }, language: 'de',
      related: [{ kind: 'entity', key: 'art_run_activity_ctx' }],
    }]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect([
      html.includes('Kontext komprimiert: 4 ältere Nachrichten zusammengefasst und im Lauf-Archiv gesichert.'),
      html.includes('Context compacted'),
    ]).toEqual([true, false])
  })

  it('shows a line stored with the server text as before', () => {
    const record = run()
    record.stepLog = [{
      seq: 1, at: 1, kind: 'narration', narrationId: 'n-limit-tokens-run', detail: 'limit', phase: 'execution',
      text: 'Das feste serverseitige Tokenlimit ist erreicht.',
    }]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html).toContain('Das feste serverseitige Tokenlimit ist erreicht.')
  })
})

describe('the outcome line under the answer', () => {
  const LINES = [
    { kind: 'not_checked', text: 'Die Frist konnte nicht geprüft werden.', reasons: [] },
    { kind: 'limit', text: 'Ein Dokument hielt mehr Stellen, als die Analyse übernahm.', reasons: ['extraction_limit'] },
  ]
  const answered = (review?: string) => {
    const record = run()
    record.status = 'completed'
    record.phase = 'done'
    record.lastSequence = 9
    addAnswer(record)
    if (review) {
      record.outcome = {
        outcomeId: 'run_activity:outcome', final: 'completed', review,
        summary: 'Geprüft · 1 Punkt nicht geprüft · Lesegrenze', applied: 0, lines: LINES, marks: [],
      }
    }
    return record
  }

  it('shows the outcome line under the answer', () => {
    disclosureState.expanded = true
    try {
      const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={answered('completed')} historical />)
      const line = html.slice(html.indexOf('data-testid="agent-run-outcome"'))
      expect(LINES.map((item) => line.includes(item.text))).toEqual([true, true])
    } finally {
      disclosureState.expanded = false
    }
  })

  it('keeps the lines behind their disclosure until the reader opens it', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={answered('completed')} historical />)
    expect([
      html.includes('Geprüft · 1 Punkt nicht geprüft · Lesegrenze'),
      html.includes(translations.de.agent.timeline.outcomeLinesToggle),
      html.includes(LINES[0].text),
    ]).toEqual([true, true, false])
  })

  it.each(['waived', 'not_run'])('shows nothing when no review was owed (%s)', (review) => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={answered(review)} historical />)
    expect([html.includes('data-testid="agent-run-outcome"'), html.includes('Geprüft')]).toEqual([false, false])
  })

  it('keeps the complete verdict in the recap while the published answer is loading', () => {
    const record = answered('completed')
    record.artifacts.answer.publicationNeedsReconcile = true
    record.outcome!.details = 'Zwei Quellen geprüft'
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect(html.split(record.outcome!.summary)).toHaveLength(2)
    expect(html).toContain(translations.de.agent.timeline.outcomeLinesToggle)
    expect(html).toContain(translations.de.agent.timeline.outcomeDetailsToggle)
  })

  it('drops the line under an answer the user edited and keeps the recap', () => {
    // The record describes the answer the run delivered, not the user's
    // edit: its summary stays in the recap (once) and leaves the answer.
    const record = answered('completed')
    record.artifacts.answer.updatedBy = 'user'
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect([
      html.includes('data-testid="agent-run-outcome"'),
      html.split('Geprüft · 1 Punkt nicht geprüft · Lesegrenze').length - 1,
    ]).toEqual([false, 1])
  })

  it('names a missing record in the recap only, never under the answer', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={answered()} historical />)
    expect([
      html.split(translations.de.agent.timeline.recapNoOutcome).length - 1,
      html.includes('data-testid="agent-run-outcome"'),
    ]).toEqual([1, false])
  })

  const DETAILS = 'ohne Befund · 0 von 1 zitierten Beleg nachgelesen'
  const NOTE = 'Nicht ausreichend belegt: W1 nennt keine Einordnung.'
  const reviewed = (marks: AgentRunOutcome['marks']) => {
    const record = answered('completed')
    record.outcome = {
      ...record.outcome!,
      summary: 'Geprüft · 1 Aussage: 1 nicht ausreichend belegt',
      details: DETAILS,
      marks,
    }
    return record
  }
  const MARK = { outputId: 'chat', quote: 'Abschließende Einordnung des Auftrags.', state: 'insufficient', note: NOTE }

  it('keeps what the review did besides the plaque behind its own disclosure', () => {
    const closed = renderToStaticMarkup(<AgentRunTurn actions={actions} run={reviewed([])} historical />)
    disclosureState.expanded = true
    try {
      const open = renderToStaticMarkup(<AgentRunTurn actions={actions} run={reviewed([])} historical />)
      expect([
        closed.includes(translations.de.agent.timeline.outcomeDetailsToggle),
        closed.includes(DETAILS),
        open.includes(DETAILS),
      ]).toEqual([true, false, true])
    } finally {
      disclosureState.expanded = false
    }
  })

  it("marks the answer's insufficiently supported statement and keeps a live region for its note", () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={reviewed([MARK])} historical />)
    expect([
      html.includes('data-claim-state="insufficient"'),
      html.includes(`data-claim-note="${NOTE}"`),
      html.includes('data-testid="agent-claim-note"'),
    ]).toEqual([true, true, true])
  })

  it('marks nothing while the answer is not published yet', () => {
    // The record arrives before the answer settles; the draft in between
    // is not the text the marks quote.
    const record = reviewed([MARK])
    record.artifacts.answer.status = 'writing'
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect([html.includes('data-claim-state'), html.includes('data-testid="agent-claim-note"')])
      .toEqual([false, false])
  })

  it('marks nothing of a canvas on the answer, and nothing on an answer the user edited', () => {
    const foreign = renderToStaticMarkup(
      <AgentRunTurn actions={actions} run={reviewed([{ ...MARK, outputId: 'art_doc' }])} historical />,
    )
    const edited = reviewed([MARK])
    edited.artifacts.answer.updatedBy = 'user'
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={edited} historical />)
    expect([
      foreign.includes('data-claim-state'),
      foreign.includes('data-testid="agent-claim-note"'),
      html.includes('data-claim-state'),
    ]).toEqual([false, false, false])
  })
})

describe('one review sentence', () => {
  it('states the review outcome once, under the answer', () => {
    // The regression: the review's sentence stood three times — in
    // the recap, as the review's closing narration row and under the answer.
    const record = run()
    record.status = 'completed'
    record.phase = 'done'
    record.elapsedSeconds = 304
    addAnswer(record)
    const summary = 'Geprüft · 5 Befunde überarbeitet'
    record.outcome = {
      outcomeId: 'run_activity:outcome', final: 'completed', review: 'completed',
      summary, applied: 5, lines: [], marks: [],
    }
    record.stepLog = [
      { kind: 'narration', narrationId: 'kernel_deep_review', seq: 1, at: 1,
        text: `Verifikations-Durchlauf: ${summary}` },
    ]
    const markup = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    expect(markup.split(summary).length - 1).toBe(1)
    expect(markup).toContain('data-testid="agent-run-outcome"')
  })

  it('keeps the sentence in the recap when there is no answer to carry it', () => {
    const record = run()
    record.status = 'completed'
    record.phase = 'done'
    const summary = 'Geprüft · ohne Befund'
    record.outcome = {
      outcomeId: 'run_activity:outcome', final: 'completed', review: 'completed',
      summary, applied: 0, lines: [], marks: [],
    }
    const markup = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    expect(markup.split(summary).length - 1).toBe(1)
  })
})

describe('the draft while the review runs', () => {
  const DRAFT = 'Die Frist gilt ab August 2026 [W1].'
  const FINAL = 'Die Frist gilt ab August 2026, sobald die Leitlinien veröffentlicht sind [W1].'
  const timeline = translations.de.agent.timeline

  function withDraft(status: 'running' | 'completed' | 'cancelled' = 'running') {
    const record = run()
    record.status = status
    if (status === 'completed') record.phase = 'done'
    record.answerDraft = {
      artifactId: 'answer', draftId: 'drf_answer', markdown: DRAFT,
      referenceLabels: ['W1'], createdAt: 5,
    }
    return record
  }

  function publish(record: ReturnType<typeof run>, body: string, writing = false) {
    addAnswer(record, true, writing)
    record.artifacts.answer.contentMarkdown = body
  }

  it('shows the draft as being reviewed, with no copy and no export', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={withDraft()} />)
    expect([
      html.includes('Die Frist gilt ab August 2026'),
      html.includes(`>${timeline.answerDraftReviewing}<`),
      html.includes('data-answer-state="draft-reviewing"'),
      html.includes(`aria-label="${timeline.answerCopy}"`),
      html.includes(`aria-label="${timeline.answerOpenCanvas}"`),
    ]).toEqual([true, true, true, false, false])
  })

  it('shows the work plan once beside the draft, folded to its headline', () => {
    const record = withDraft()
    record.todos = [{ content: 'Kurzfazit formulieren', status: 'in_progress' }]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    expect(html.match(/data-testid="agent-todo-list"/g)).toHaveLength(1)
    expect(html.match(/data-testid="agent-todo-toggle"/g)).toHaveLength(1)
    expect(html).not.toContain('Kurzfazit formulieren')
  })

  it('keeps the draft while the reviewed answer is still being published', () => {
    const record = withDraft()
    publish(record, '## Neue Lage', true)
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    expect([
      html.includes('Die Frist gilt ab August 2026'),
      html.includes('Neue Lage'),
      html.includes('data-answer-state="draft-reviewing"'),
    ]).toEqual([true, false, true])
  })

  it('replaces the draft by the reviewed answer and marks what the review changed', () => {
    const record = withDraft('completed')
    publish(record, FINAL)
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect([
      html.includes('sobald die Leitlinien veröffentlicht sind'),
      html.includes('data-review-changed'),
      html.includes('data-answer-state="ready"'),
      html.includes(timeline.answerRevisedMarks),
      html.includes(timeline.answerShowDraft),
      html.split('Die Frist gilt ab August 2026').length - 1,
      html.includes(`aria-label="${timeline.answerCopy}"`),
    ]).toEqual([true, true, true, true, true, 1, true])
  })

  it('shows the draft text behind its disclosure', () => {
    disclosureState.expanded = true
    try {
      const record = withDraft('completed')
      publish(record, FINAL)
      const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
      const shown = html.slice(html.indexOf('data-testid="agent-answer-draft"'))
      expect([shown.includes('Die Frist gilt ab August 2026'), shown.includes('sobald')]).toEqual([true, false])
    } finally {
      disclosureState.expanded = false
    }
  })

  it('only changes the state when the review changed nothing', () => {
    const record = withDraft('completed')
    publish(record, DRAFT)
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} historical />)
    expect([
      html.includes('data-answer-state="ready"'),
      html.includes('data-review-changed'),
      html.includes(timeline.answerShowDraft),
      html.includes(timeline.answerRevisedMarks),
    ]).toEqual([true, false, false, false])
  })

  it('keeps the draft under review while the published answer of a completed run is read', () => {
    // The run published its answer and ended; the answer's text is still on
    // its way. A cancelled run's released row is no published answer.
    const completed = withDraft('completed')
    publish(completed, '')
    completed.artifacts.answer.publicationNeedsReconcile = true
    const cancelled = withDraft('cancelled')
    publish(cancelled, '')
    cancelled.artifacts.answer.contentMarkdown = undefined
    const reading = renderToStaticMarkup(<AgentRunTurn actions={actions} run={completed} />)
    const stopped = renderToStaticMarkup(<AgentRunTurn actions={actions} run={cancelled} />)
    expect([
      reading.includes('Die Frist gilt ab August 2026'),
      reading.includes('data-answer-state="draft-reviewing"'),
      reading.includes(timeline.answerDraftUnreviewed),
      stopped.includes('data-answer-state="draft-unreviewed"'),
    ]).toEqual([true, true, false, true])
  })

  it('keeps the draft as unreviewed when the run was cancelled', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={withDraft('cancelled')} historical />)
    expect([
      html.includes('Die Frist gilt ab August 2026'),
      html.includes(timeline.answerDraftUnreviewed),
      html.includes('data-answer-state="draft-unreviewed"'),
      html.includes(`aria-label="${timeline.answerCopy}"`),
      html.includes(timeline.cancelled),
    ]).toEqual([true, true, true, false, true])
  })

  it('announces the draft once, politely, while the review runs', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} reviewOwed run={withDraft()} />)
    expect(announcement(html)).toBe(timeline.answerDraftAnnouncement)
    expect(answerBlockTag(html).includes('aria-live')).toBe(false)
  })
})

/** The opening tag of the answer block. */
function answerBlockTag(html: string): string {
  return /<div[^>]*data-testid="agent-answer"[^>]*>/.exec(html)?.[0] ?? ''
}

/** What the answer block's polite announcement says. */
function announcement(html: string): string | null {
  return /data-testid="agent-answer-announcement"[^>]*>([^<]*)</.exec(html)?.[1] ?? null
}

describe('the live text of the answer', () => {
  const timeline = translations.de.agent.timeline

  /** A running turn whose model wrote *texts* so far, as its frames brought them. */
  function writing(texts: string[], outcome?: 'tool_call' | 'answer') {
    const record = run()
    let offset = 0
    record.liveAnswer = texts.reduce<LiveAnswer | undefined>((live, text, ordinal) => {
      const next = applyAnswerFrame(live, {
        message: { message_id: 'msg_1', attempt: 1 }, ordinal, offset, delta: text, after_sequence: 1,
        received_at: 1, ...(outcome && ordinal === texts.length - 1 ? { turn_outcome: outcome } : {}),
      })
      offset += new TextEncoder().encode(text).byteLength
      return next
    }, undefined)
    return record
  }

  it('shows the text as a draft under review while the model writes, busy, and announces no frame of it', () => {
    const html = renderToStaticMarkup(
      <AgentRunTurn actions={actions} reviewOwed run={writing(['Die Antwort ', 'entsteht gerade'])} />,
    )
    expect([
      html.includes('Die Antwort entsteht gerade'),
      html.includes(`>${timeline.answerDraftReviewing}<`),
      html.includes('data-answer-state="live"'),
      answerBlockTag(html).includes('aria-busy="true"'),
      answerBlockTag(html).includes('aria-live'),
      announcement(html),
      html.includes(`aria-label="${timeline.answerCopy}"`),
    ]).toEqual([true, true, true, true, false, '', false])
  })

  it('labels the text of a Stufe that owes no review as unreviewed', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={writing(['Kurz und knapp.'], 'answer')} />)
    expect([
      html.includes('Kurz und knapp.'),
      html.includes(timeline.answerDraftUnreviewed),
      html.includes(`>${timeline.answerDraftReviewing}<`),
      answerBlockTag(html).includes('aria-busy="true"'),
    ]).toEqual([true, true, false, false])
  })

  it('takes the note before tool calls out of the answer area', () => {
    const html = renderToStaticMarkup(
      <AgentRunTurn actions={actions} reviewOwed run={writing(['Ich suche zuerst die Quellen.'], 'tool_call')} />,
    )
    expect([html.includes('Ich suche zuerst die Quellen.'), html.includes('data-testid="agent-answer"')])
      .toEqual([false, false])
  })

  it('says that the live text broke off and that the answer follows whole', () => {
    const record = writing(['Die Antwort '])
    record.liveAnswer = applyLiveGap(record.liveAnswer, { message: { message_id: 'msg_1', attempt: 1 }, scope: 'live' })
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} reviewOwed run={record} />)
    expect([html.includes('Die Antwort '), html.includes(timeline.liveTextInterrupted)]).toEqual([false, true])
  })

  it('says that a run shows no live text where its stream or its stack carries none', () => {
    const degraded = run()
    degraded.liveAnswer = liveDegraded(undefined)
    const quiet = renderToStaticMarkup(<AgentRunTurn actions={actions} run={run()} />)
    const fromStream = renderToStaticMarkup(<AgentRunTurn actions={actions} run={degraded} />)
    const fromStack = renderToStaticMarkup(<AgentRunTurn actions={actions} liveTextOff run={run()} />)
    const ended = run()
    ended.status = 'completed'
    const afterTheEnd = renderToStaticMarkup(<AgentRunTurn actions={actions} historical liveTextOff run={ended} />)
    expect([quiet, fromStream, fromStack, afterTheEnd].map((html) => html.includes(timeline.liveTextOff)))
      .toEqual([false, true, true, false])
  })

  it('says so from the frames as the stream hands them on, through the coalescer and the reducer', () => {
    // A live gap and a stream without live text carry their fields in the
    // frame itself, no payload; they pass the desk's one coalescer as every
    // frame does, and nothing of the stream breaks on them.
    const runId = 'run_live_frames'
    let state = researchDeskReducer(createEmptyProjectState(), { summary: agentSummary(runId), type: 'upsertAgentRunSummary' })
    const coalescer = createRunEventCoalescer(ANSWER_DELTA_TYPE, (event) => {
      state = researchDeskReducer(state, { event, receivedAt: 1_700_000_010, type: 'appendApiRunEvent' })
    }, () => undefined)
    const render = () => renderToStaticMarkup(<AgentRunTurn actions={actions} reviewOwed run={state.agentRuns[runId]} />)
    coalescer.push(liveFrame(runId, 0, 0, 'Die Antwort '))
    coalescer.push({
      type: 'inqtrix.stream.gap', run_id: runId, scope: 'live', message: { message_id: 'msg_1', attempt: 1 },
      requested_ordinal: 1, earliest_ordinal: 3,
    } as unknown as ResearchRunEvent)
    const brokenOff = render()
    coalescer.push({
      type: 'inqtrix.stream.degraded', run_id: runId, reason: 'live_channel_unavailable',
    } as unknown as ResearchRunEvent)
    const degraded = render()
    expect([
      brokenOff.includes('Die Antwort '),
      brokenOff.includes(timeline.liveTextInterrupted),
      degraded.includes(timeline.liveTextOff),
    ]).toEqual([false, true, true])
  })

  it('keeps the text standing, without its label, until the published answer replaces it', () => {
    const record = writing(['Die fertige Antwort.'], 'answer')
    record.liveAnswer = liveAfterRow(record.liveAnswer as LiveAnswer, 'inqtrix.answer.ready')
    addAnswer(record)
    record.artifacts.answer.contentMarkdown = ''
    record.artifacts.answer.publicationNeedsReconcile = true
    const waiting = renderToStaticMarkup(<AgentRunTurn actions={actions} reviewOwed run={record} />)
    expect([
      waiting.includes('Die fertige Antwort.'),
      waiting.includes(`>${timeline.answerDraftReviewing}<`),
      waiting.includes(timeline.answerDraftUnreviewed),
    ]).toEqual([true, false, false])

    record.artifacts.answer.contentMarkdown = 'Die veröffentlichte Antwort.'
    record.artifacts.answer.publicationNeedsReconcile = undefined
    const published = renderToStaticMarkup(<AgentRunTurn actions={actions} reviewOwed run={record} />)
    expect([
      published.includes('Die veröffentlichte Antwort.'),
      published.includes('Die fertige Antwort.'),
      published.includes('data-answer-state="ready"'),
    ]).toEqual([true, false, true])
  })
})

describe('an answer the run did not publish', () => {
  const timeline = translations.de.agent.timeline

  function unpublished(current: 'interrupted' | 'draft') {
    const record = run()
    record.status = 'cancelled'
    addAnswer(record)
    record.artifacts.answer = {
      ...record.artifacts.answer,
      contentMarkdown: 'Der halbe Satz, bei dem',
      revision: 2,
      revisions: [
        { revision: 1, createdBy: 'agent', createdAt: 1, status: 'writing' },
        { revision: 2, createdBy: 'agent', createdAt: 2, status: current },
      ],
      status: 'interrupted',
    }
    return record
  }

  it('shows the text a stop cut off as stopped', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} historical run={unpublished('interrupted')} />)
    expect([
      html.includes('Der halbe Satz, bei dem'),
      html.includes(timeline.answerStopped),
      html.includes('data-answer-state="stopped"'),
      html.includes(timeline.answerInterrupted),
      html.includes(`aria-label="${timeline.answerCopy}"`),
    ]).toEqual([true, true, true, false, false])
  })

  it('shows a draft the run never published as unreviewed', () => {
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} historical run={unpublished('draft')} />)
    expect([
      html.includes('Der halbe Satz, bei dem'),
      html.includes(timeline.answerDraftUnreviewed),
      html.includes('data-answer-state="draft-unreviewed"'),
      html.includes(timeline.answerInterrupted),
      html.includes(`aria-label="${timeline.answerCopy}"`),
    ]).toEqual([true, true, true, false, false])
  })

  it('shows the text a stop kept as stopped once the run ended, without a reload', () => {
    // The stop's write keeps the text as the answer's `interrupted` revision
    // and releases the answer, signals it, and the run ends: the end makes the
    // run read its answer list, then the text of the answer the list names.
    const runId = 'run_stopped_live'
    const artifactId = `answer-${runId}`
    const stored = (sequence: number, type: string, data: Record<string, unknown>): ResearchRunEvent => ({
      type, run_id: runId, sequence, created_at: 1_700_000_010 + sequence, data,
    })
    const meta = {
      artifact_id: artifactId, run_id: runId, session_id: null, kind: 'answer' as const, title: 'Antwort',
      status: 'ready' as const, revision: 1, updated_by: 'agent' as const, refs_count: 0,
      created_at: 1_700_000_013, updated_at: 1_700_000_013,
    }
    let state = researchDeskReducer(createEmptyProjectState(), { summary: agentSummary(runId), type: 'upsertAgentRunSummary' })
    // The run's artifact list as the desk read it when the run began: none yet.
    state = researchDeskReducer(state, { artifacts: [], runId, type: 'setAgentRunArtifacts' })
    for (const event of [
      liveFrame(runId, 0, 0, 'Die Zölle '),
      liveFrame(runId, 1, 11, 'steigen'),
      stored(1, 'inqtrix.run.cancel_requested', {}),
      stored(2, 'inqtrix.agent.artifact.created', {
        artifact_id: artifactId, kind: 'answer', revision: 1, title: 'Antwort', status: 'ready',
        updated_by: 'agent', from_revision: 0,
      }),
      stored(3, 'inqtrix.run.cancelled', { reason: 'client_requested_cancel' }),
    ]) state = researchDeskReducer(state, { event, receivedAt: 1_700_000_020, type: 'appendApiRunEvent' })
    const ended = state.agentRuns[runId].artifactsStale
    state = researchDeskReducer(state, { artifacts: [meta], runId, type: 'setAgentRunArtifacts' })
    const answerKey = `${runId}:answer:${artifactId}:1`
    const read = currentAgentControlFetchFailures(state.agentRuns, new Set([answerKey]))
    state = researchDeskReducer(state, {
      artifact: {
        ...meta, content_markdown: 'Die Zölle steigen um', payload: {}, refs: [],
        revisions: [{ revision: 1, created_by: 'agent', created_at: 1_700_000_013, status: 'interrupted' }],
      },
      runId,
      type: 'setAgentRunArtifactDetail',
    })
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={state.agentRuns[runId]} />)
    expect([ended, [...read]]).toEqual([true, [answerKey]])
    expect([
      html.includes('Die Zölle steigen um'),
      html.includes(timeline.answerStopped),
      html.includes('data-answer-state="stopped"'),
      answerBlockTag(html).includes('aria-busy'),
    ]).toEqual([true, true, true, false])
  })
})

it('counts only phase headings the transcript can display without changing stored rows', () => {
  const record = run()
  record.stepLog = [
    { seq: 1, at: 1, kind: 'phase', phase: 'execution' },
    { seq: 2, at: 2, kind: 'phase', phase: 'done' },
  ]
  const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
  expect(html).toContain('Ausführung')
  record.status = 'completed'
  const recap = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
  expect(recap).toContain('Verlauf · 1 Schritt')
  expect(record.stepLog).toHaveLength(2)
})

describe('approval steps', () => {
  it.each([
    ['approved', 'ShieldCheck', 'Werkzeug freigegeben'],
    ['edited', 'PenLine', 'Werkzeug mit Änderungen freigegeben'],
    ['rejected', 'XCircle', 'Werkzeug abgelehnt'],
  ])('distinguishes the request from an %s decision without a second approval row', (detail, icon, label) => {
    const record = run()
    record.stepLog = [
      { seq: 1, at: 1, kind: 'gate_requested', approvalId: 'request', detail: 'tool' },
      { seq: 2, at: 2, kind: 'approval_decided', approvalId: 'request', detail },
    ]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    expect(html).toContain('data-icon="Shield"')
    expect(html).toContain('Werkzeug-Freigabe angefragt')
    expect(html).toContain(`data-icon="${icon}"`)
    expect(html.split(label)).toHaveLength(2)
  })
})

describe('the review row', () => {
  const FINDINGS = [
    { quote: 'Der Markt wuchs um 12 %.', finding: 'Ohne Beleg.', target: 'chat' },
    { quote: 'Die Quelle ist eindeutig.', finding: 'Widerspruch zu K2.', target: 'art_1' },
  ]

  function reviewed() {
    const record = run()
    record.stepLog = [{
      kind: 'activity', seq: 1, at: 1, activityKind: 'deep_review_findings',
      label: 'Verifikation: 2 Befunde',
      detail: 'Chat: Der Markt wuchs um 12 %. Ohne Beleg.',
      status: 'completed', findings: FINDINGS,
    }]
    return record
  }

  it('is one short line with its count, the findings folded under it', () => {
    // The row stood eight lines tall: title, the full detail and every
    // finding. The count is the row; the passages are one click away.
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={reviewed()} />)
    expect([
      html.includes('Verifikation: 2 Befunde'),
      html.includes(translations.de.agent.timeline.reviewFindingsToggle),
      html.includes('Der Markt wuchs um 12 %.'),
    ]).toEqual([true, true, false])
  })

  it('shows the passages the review objected to once opened', () => {
    disclosureState.expanded = true
    try {
      const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={reviewed()} />)
      expect(FINDINGS.map((finding) => html.includes(finding.quote))).toEqual([true, true])
    } finally {
      disclosureState.expanded = false
    }
  })

  it('words a row of the findings type itself, with the full count', () => {
    // The findings type carries no label: the count is the desk's line,
    // and it counts what the review found, not the bounded list it shows.
    const record = run()
    record.stepLog = [{
      kind: 'activity', seq: 1, at: 1, activityKind: 'deep_review_findings',
      findings: FINDINGS, findingCount: 25,
    }]
    disclosureState.expanded = true
    try {
      const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
      expect([
        html.includes('25 Hinweise aus der Prüfung'),
        html.includes(translations.de.agent.timeline.reviewFindingsToggle),
        FINDINGS.every((finding) => html.includes(finding.quote) && html.includes(finding.finding)),
      ]).toEqual([true, true, true])
    } finally {
      disclosureState.expanded = false
    }
  })

  it('names each finding a revision left standing with why, in the desk words', () => {
    const record = run()
    record.stepLog = [{
      kind: 'activity', seq: 1, at: 1, activityKind: 'critic_revision_discarded',
      unapplied: [
        { finding: 'Gliederung ergänzen.', reason: 'write_conflict' },
        { finding: 'Quelle nennen.', reason: 'reason_from_a_newer_server' },
      ],
      revisionState: 'partially_discarded',
    }]
    const render = () => renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    const closed = render()
    expect(closed).toContain('Nur ein Teil der Änderungen wurde übernommen')
    expect(closed).not.toContain('Gliederung ergänzen.')
    disclosureState.expanded = true
    try {
      const open = render()
      expect(open).toContain('Gliederung ergänzen. · Dokument wurde zwischenzeitlich geändert')
      expect(open).toContain('Quelle nennen. · Grund nicht verfügbar')
      expect(open).not.toContain('reason_from_a_newer_server')
    } finally {
      disclosureState.expanded = false
    }
  })
})

describe('the progress of a call under its row', () => {
  const tool = (status: string, invocationId = 'call_a') => ({
    kind: 'activity' as const, seq: 1, at: 1, activityKey: `tool:${invocationId}`, invocationId,
    activityKind: 'searching', activityOperationCode: 'analyze_document', detail: 'Verträge', status,
  })
  const open = (invocationId: string, done: number) => ({
    [`run_activity|invocation|${invocationId}`]: {
      runId: 'run_activity', scope: 'invocation', scopeId: invocationId, epoch: 'seg_1|1', seq: done, open: true,
      frame: { operationId: 'documents.analyze', stage: 'map', done, total: 12, unit: 'window', facts: {}, latest: [] },
    },
  })

  it('stands under the row of its call, once, while the call runs', () => {
    const record = run()
    record.stepLog = [tool('running')]
    record.progress = open('call_a', 3)
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    expect(html.match(/data-testid="agent-progress-row"/g)).toHaveLength(1)
    expect(html.indexOf('Wertet die Abschnitte aus · 3/12 Abschnitte'))
      .toBeGreaterThan(html.indexOf('data-testid="agent-activity-item"'))
  })

  it('shows the model turn as its own row with its stage and liveness, from the run progress of the turn alone', () => {
    const record = run()
    expect(renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)).not.toContain('agent-progress-row')
    record.progress = {
      'run_activity|run|model_turn': {
        runId: 'run_activity', scope: 'run', scopeId: 'model_turn', epoch: 'seg_1|1', seq: 2, open: true,
        frame: { stage: 'compacting', facts: {}, latest: [], liveness: { providerCalls: 2, retries: 1 } },
      },
    }
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    const progress = html.indexOf('data-testid="agent-progress-row"')
    expect(html.indexOf('data-testid="agent-model-turn"')).toBeGreaterThan(-1)
    expect(progress).toBeGreaterThan(html.indexOf('Überlegung'))
    expect(html.indexOf('Überlegung')).toBeGreaterThan(-1)
    expect(html.slice(progress)).toContain('2 Anfragen · 1 Wiederholung')
    // The head names the stage; the row under the turn does not say it twice.
    expect(html.match(/Verdichtet den Verlauf/g)).toHaveLength(1)
    expect(html.indexOf('Verdichtet den Verlauf')).toBeLessThan(progress)
  })

  it('shows a declined call neutrally, never as a failure', () => {
    const record = run()
    record.stepLog = [tool('declined')]
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    expect(html).toContain('Abgelehnt')
    const row = /<p class="([^"]*)" data-testid="agent-activity-item"/.exec(html)?.[1]
    expect(row).toContain('text-muted-foreground')
    expect(row).not.toContain('text-destructive')
    expect(html).not.toContain(translations.de.status.failed)
  })
})

describe('the bound of the step log', () => {
  it('says how many older steps it hides and offers to show them all', () => {
    const record = run()
    record.stepLog = [{ kind: 'notice', seq: 6, at: 1, noticeCode: 'tool_limit', current: 3, total: 9 }]
    record.stepLogHidden = 5
    const html = renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)
    expect(html).toContain('5 ältere Schritte ausgeblendet')
    expect(html).toContain('alle zeigen')
    record.stepLogHidden = 1
    expect(renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)).toContain('1 älterer Schritt ausgeblendet')
  })

  it('says nothing while it hides nothing', () => {
    const record = run()
    record.stepLog = [{ kind: 'notice', seq: 1, at: 1, noticeCode: 'tool_limit', current: 3, total: 9 }]
    expect(renderToStaticMarkup(<AgentRunTurn actions={actions} run={record} />)).not.toContain('ausgeblendet')
  })
})
