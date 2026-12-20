import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import type { ResearchRunEvent, ResearchRunSummary } from '@/features/researchRuns/types'
import { translations } from '@/i18n/translations'

import { activityStepDisplayText } from './activityPresentation'
import { DEMO_OPERATION_DESCRIPTORS } from './demoOperationDescriptors'
import { applyRunEnvelope } from './events'
import { agentRunFromSummary, MAX_STEP_LOG, type AgentRunRecord } from './model'
import { registerOperationDescriptors } from './presentation/operationDescriptors'
import { invocationProgress, MODEL_TURN_SCOPE_ID, phaseProgress, runScopeProgress } from './progress'
import { runHeadline } from './runHeadline'

const t = translations.de
const ROOT = 'run_root'

function base(): AgentRunRecord {
  return agentRunFromSummary({
    access: { mode: 'owner' },
    run_id: ROOT,
    status: 'running',
    queue_position: null,
    question: 'Werte die Verträge aus.',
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
    events_url: `/v1/runs/${ROOT}/events`,
  } as ResearchRunSummary)
}

/** A stored row of the run, written by a segment: its envelope names segment and attempt. */
function row(
  sequence: number,
  type: string,
  data: Record<string, unknown> = {},
  envelope: Partial<ResearchRunEvent> = {},
): ResearchRunEvent {
  return {
    type, run_id: ROOT, sequence, created_at: 1_700_000_100 + sequence,
    segment_id: 'seg_1', attempt: 1, data, ...envelope,
  }
}

/** A progress frame as the hub delivers it: the run it comes from, its segment and attempt, and no sequence. */
function frame(
  data: Record<string, unknown>,
  { runId = ROOT, segmentId = 'seg_1', attempt = 1 }: { runId?: string; segmentId?: string; attempt?: number } = {},
): ResearchRunEvent {
  return {
    type: 'inqtrix.operation.progress',
    run_id: runId,
    parent_run_id: runId === ROOT ? null : ROOT,
    segment_id: segmentId,
    attempt,
    data,
  } as unknown as ResearchRunEvent
}

const turn = (seq: number, extra: Record<string, unknown> = {}) => ({
  scope: 'run', scope_id: MODEL_TURN_SCOPE_ID, seq, ...extra,
})

const call = (callId: string, seq: number, extra: Record<string, unknown> = {}) => ({
  scope: 'invocation', scope_id: callId, operation_id: 'documents.analyze', seq, ...extra,
})

function apply(record: AgentRunRecord, ...events: ResearchRunEvent[]): AgentRunRecord {
  return events.reduce((current, event) => applyRunEnvelope(current, event), record)
}

beforeEach(() => registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS))
afterEach(() => {
  registerOperationDescriptors([])
  vi.useRealTimers()
})

describe('progress frames', () => {
  it('keep the newest frame of each scope and move no cursor', () => {
    const record = apply(
      base(),
      row(4, 'inqtrix.run.started'),
      frame(turn(1, { stage: 'thinking' })),
      frame(turn(2, { stage: 'compacting' })),
    )
    expect(record.lastSequence).toBe(4)
    expect(record.lastProgressAt).toBe(1_700_000_104)
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)?.frame.stage).toBe('compacting')
  })

  it('keep the model turn of a child apart from the model turn of its root', () => {
    const record = apply(
      base(),
      frame(turn(5, { stage: 'compacting' })),
      // The child's frame counts from 1 in a segment of its own, under the same scope.
      frame(turn(1, { stage: 'thinking' }), { runId: 'run_child', segmentId: 'seg_child' }),
    )
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)?.frame.stage).toBe('compacting')
    expect(Object.keys(record.progress ?? {}).sort()).toEqual([
      `run_child|run|${MODEL_TURN_SCOPE_ID}`,
      `${ROOT}|run|${MODEL_TURN_SCOPE_ID}`,
    ])
  })

  it('begin a new epoch with a new segment and attempt, so the progress goes on after a resume', () => {
    let record = apply(
      base(),
      frame(turn(1, { liveness: { provider_calls: 1, retries: 0, last_attempt_at: 1_700_000_200 } })),
      frame(turn(2, { liveness: { provider_calls: 2, retries: 0, last_attempt_at: 1_700_000_210 } })),
      frame(turn(3, { liveness: { provider_calls: 3, retries: 1, last_attempt_at: 1_700_000_220 } })),
    )
    // The resumed segment's publisher counts its frames from 1 again.
    record = apply(record, frame(turn(1, { stage: 'compacting' }), { segmentId: 'seg_2' }))
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)?.frame.stage).toBe('compacting')
    // Within one epoch an older frame stays behind the newer one.
    record = apply(
      record,
      frame(turn(2, { stage: 'thinking' }), { segmentId: 'seg_2' }),
      frame(turn(1, { stage: 'compacting' }), { segmentId: 'seg_2' }),
    )
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)?.frame.stage).toBe('thinking')
    // So does a new attempt of the same segment.
    record = apply(record, frame(turn(1, { stage: 'compacting' }), { segmentId: 'seg_2', attempt: 2 }))
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)?.frame.stage).toBe('compacting')
  })

  it('drop the frames of the old epoch once a stored row of the new one arrives, and only of its own run', () => {
    let record = apply(
      base(),
      row(1, 'inqtrix.agent.tool.started', { tool: 'analyze_document', args_preview: 'Verträge' }, { invocation_id: 'call_a' }),
      frame(call('call_a', 2, { stage: 'map', done: 3, total: 12, unit: 'window' })),
      frame(turn(4, { stage: 'thinking' }), { runId: 'run_child', segmentId: 'seg_child' }),
    )
    // A child's projected row names the child's segment: the root's progress stays.
    record = apply(record, row(2, 'inqtrix.agent.child.progress', { child_run_id: 'run_child', task_id: 'call_b' }, {
      segment_id: 'seg_child_2',
    }))
    expect(invocationProgress(record, 'call_a')?.frame.done).toBe(3)
    expect(Object.keys(record.progress ?? {})).not.toContain(`run_child|run|${MODEL_TURN_SCOPE_ID}`)
    // A row of the root's next segment ends the root's old epoch.
    record = apply(record, row(3, 'inqtrix.agent.todo.updated', { todos: [] }, { segment_id: 'seg_2' }))
    expect(invocationProgress(record, 'call_a')).toBeUndefined()
  })

  it('keep the counts of a phase for its phase list, apart from a phase of a child', () => {
    const phase = (seq: number, done: number) => ({ scope: 'phase', scope_id: 'research', seq, done, total: 4 })
    const record = apply(
      base(),
      frame(phase(1, 2)),
      frame(phase(3, 1), { runId: 'run_child', segmentId: 'seg_child' }),
    )
    expect(phaseProgress(record, 'research')?.frame.done).toBe(2)
    expect(phaseProgress(record, 'write')).toBeUndefined()
  })

  it('keep one row of an operation the desk does not know, however many frames it sends', () => {
    registerOperationDescriptors([])
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    let record = apply(base(), row(1, 'inqtrix.agent.tool.started', {
      tool: 'crunch_tables', args_preview: 'Tabellen', invocation_id: 'call_p',
    }, { invocation_id: 'call_p' }))
    for (const seq of [1, 2, 3]) {
      record = apply(record, frame({
        scope: 'invocation', scope_id: 'call_p', operation_id: 'plugin.crunch', seq, done: seq, total: 3, unit: 'item',
      }))
    }
    expect(Object.values(record.progress ?? {})).toHaveLength(1)
    expect(invocationProgress(record, 'call_p')?.frame.done).toBe(3)
  })

  it('drop a frame of a call whose stored end already arrived', () => {
    let record = apply(
      base(),
      row(1, 'inqtrix.agent.tool.started', { tool: 'analyze_document', args_preview: 'Verträge' }, { invocation_id: 'call_9' }),
      frame(call('call_9', 1, { stage: 'read', done: 2, total: 8, unit: 'window' })),
    )
    expect(invocationProgress(record, 'call_9')?.frame.done).toBe(2)
    // The end names the call in its envelope only.
    record = apply(record, row(2, 'inqtrix.agent.tool.finished', { tool: 'analyze_document', status: 'success' }, {
      invocation_id: 'call_9',
    }))
    expect(invocationProgress(record, 'call_9')).toBeUndefined()
    const late = apply(record, frame(call('call_9', 2, { stage: 'verify', done: 8, total: 8, unit: 'window' })))
    expect(invocationProgress(late, 'call_9')).toBeUndefined()
    expect(late.stepLog.find((entry) => entry.invocationId === 'call_9')?.status).toBe('completed')
  })

  it('end the model turn with the next stored row of its run, or with the run, without a timer', () => {
    vi.useFakeTimers()
    let record = apply(base(), frame(turn(1, { stage: 'thinking' })))
    expect(runHeadline(record, t)).toBe('Denkt nach')
    // The turn ended: the model's call follows as a stored row.
    record = apply(record, row(1, 'inqtrix.agent.tool.started', {
      tool: 'web_instant', args_preview: 'Lage 2026',
    }, { invocation_id: 'call_w' }))
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)).toBeUndefined()
    expect(runHeadline(record, t)).toBe(t.agent.tools.webInstant)
    // A frame the row overtook stays ended; the next turn opens again.
    record = apply(record, frame(turn(1, { stage: 'thinking' })))
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)).toBeUndefined()
    record = apply(record, frame(turn(2, { stage: 'compacting' })))
    expect(runHeadline(record, t)).toBe('Verdichtet den Verlauf')
    // The end of the run ends every scope of it.
    record = apply(record, row(2, 'inqtrix.run.completed', {}))
    expect(record.progress ?? {}).toEqual({})
    expect(vi.getTimerCount()).toBe(0)
  })

  it('keep the model turn open through a row that does not mean its end: a phase, a line', () => {
    let record = apply(base(), frame(turn(1, { stage: 'thinking' })))
    record = apply(
      record,
      row(1, 'inqtrix.agent.phase.changed', { phase_id: 'write', state: 'active' }, { schema_version: 2 }),
      row(2, 'inqtrix.agent.narration', {
        narration_id: 'kernel_context', kind: 'change', template_key: 'kernel_context_compacted',
        params: { count: 3 }, language: 'de',
      }, { schema_version: 2 }),
    )
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)?.frame.stage).toBe('thinking')
    expect(runHeadline(record, t)).toBe('Denkt nach')
  })

  it.each([
    ['the start of a call', 'inqtrix.agent.tool.started', { tool: 'web_instant', args_preview: 'Lage' }],
    ['the draft of the answer', 'inqtrix.answer.draft', { draft_id: 'd1', artifact_id: 'art_1', markdown: 'Stand.' }],
    ['the answer', 'inqtrix.answer.started', { artifact_id: 'art_1', publication_id: 'pub_1' }],
    ['a park', 'inqtrix.run.waiting', { status: 'waiting_for_approval' }],
  ])('end the model turn with %s', (_name, type, data) => {
    const record = apply(base(), frame(turn(1, { stage: 'thinking' })), row(1, type, data))
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)).toBeUndefined()
  })
})

describe('a call finished in schema version 2', () => {
  const finished = (callId: string, data: Record<string, unknown>) => row(2, 'inqtrix.agent.tool.finished', {
    invocation_id: callId, operation_id: 'documents.analyze', call_ordinal: 1, warnings: [], result_facts: {}, ...data,
  }, { invocation_id: callId, schema_version: 2 })
  const settled = (callId: string, data: Record<string, unknown>, tool = 'analyze_document') => {
    const record = apply(
      base(),
      row(1, 'inqtrix.agent.tool.started', { tool, args_preview: 'Verträge' }, { invocation_id: callId }),
      finished(callId, { tool, ...data }),
    )
    const step = record.stepLog.find((entry) => entry.invocationId === callId)!
    return { step, text: activityStepDisplayText(step, t) }
  }

  it('shows its end numbers from its last position and its result facts', () => {
    const { step, text } = settled('call_ok', {
      outcome: 'ok',
      final_progress: { stage: 'verify', done: 12, total: 12, unit: 'window' },
      result_facts: { references: 5, sources: 1 },
    })
    expect(step.status).toBe('completed')
    expect(text).toContain('12/12 Abschnitte')
    expect(text).toContain('5 Belege')
    expect(text).toContain('1 Quelle')
  })

  it('shows a declined and a cancelled call neutrally, never as failed', () => {
    const declined = settled('call_no', { outcome: 'declined' }, 'web_instant')
    const cancelled = settled('call_stop', { outcome: 'cancelled' }, 'web_instant')
    expect([declined.step.status, cancelled.step.status]).toEqual(['declined', 'cancelled'])
    expect(declined.text).toContain('Abgelehnt')
    expect(cancelled.text).toContain('Abgebrochen')
    for (const text of [declined.text, cancelled.text]) expect(text).not.toContain(t.status.failed)
  })

  it('shows a call whose effect is unknown as such, neutrally: after a stop and after an error alike', () => {
    // A call that may already have taken effect ends with outcome_unknown: cut off by a stop, not
    // repeated after a restart, or with an invalid result after its effect. Neither done nor failed.
    const unknown = settled('call_maybe', { outcome: 'outcome_unknown' }, 'web_instant')
    expect(unknown.step.status).toBe('unknown')
    expect(unknown.text).toContain('Wirkung unklar')
    expect(unknown.text).not.toContain(t.status.failed)
  })

  it('shows a failure code as failed and an empty result as such', () => {
    expect(settled('call_err', { outcome: 'provider_timeout' }).step.status).toBe('failed')
    const empty = settled('call_empty', { outcome: 'empty' }, 'web_instant')
    expect(empty.step.status).toBe('completed')
    expect(empty.text).toContain('ohne Ergebnis')
  })

  it('leaves a finished call of version 1 to its status', () => {
    const record = apply(
      base(),
      row(1, 'inqtrix.agent.tool.started', { tool: 'web_instant', args_preview: 'Lage' }, { invocation_id: 'call_v1' }),
      row(2, 'inqtrix.agent.tool.finished', { tool: 'web_instant', status: 'error' }, { invocation_id: 'call_v1' }),
    )
    expect(record.stepLog.find((entry) => entry.invocationId === 'call_v1'))
      .toMatchObject({ status: 'failed', seq: 1, finishedSeq: 2 })
  })
})

describe('a tool result in the recap', () => {
  it.each(['approved', 'edited', 'rejected'])('keeps the start but records the actual end across a decision (%s)', (decision) => {
    const start = (id: string, seq: number) => row(seq, 'inqtrix.agent.tool.started', {
      tool: 'web_instant', args_preview: id,
    }, { invocation_id: id })
    const end = (id: string, seq: number) => row(seq, 'inqtrix.agent.tool.finished', {
      tool: 'web_instant', outcome: decision === 'rejected' ? 'declined' : 'ok',
    }, { invocation_id: id, schema_version: 2, created_at: 1 })
    const record = apply(base(), start('first', 1), start('second', 2),
      row(3, 'inqtrix.agent.approval.requested', { approval_id: 'a', kind: 'tool' }),
      row(4, 'inqtrix.agent.approval.decided', { approval_id: 'a', status: decision }),
      end('second', 5), end('first', 6))
    expect(record.stepLog.map(({ seq, finishedSeq }) => [seq, finishedSeq])).toEqual([
      [1, 6], [2, 5], [3, undefined], [4, undefined],
    ])
    expect(record.stepLog[0].status).toBe(decision === 'rejected' ? 'declined' : 'completed')
  })

  it('does not make the end of the run the end event of an interrupted call', () => {
    const record = apply(base(),
      row(1, 'inqtrix.agent.tool.started', { tool: 'web_instant' }, { invocation_id: 'first' }),
      row(2, 'inqtrix.run.cancelled'))
    expect(record.stepLog[0].status).toBe('cancelled')
    expect(record.stepLog[0].finishedSeq).toBeUndefined()
  })
})

describe('the end of a run settles a tool row still open', () => {
  const statusAfter = (type: string) => apply(
    base(),
    row(1, 'inqtrix.agent.tool.started', { tool: 'web_instant', args_preview: 'Lage' }, { invocation_id: 'call_open' }),
    row(2, type),
  ).stepLog.find((entry) => entry.invocationId === 'call_open')!.status

  it('as stopped when the run was stopped, and as failed only when the run failed', () => {
    expect([statusAfter('inqtrix.run.cancelled'), statusAfter('inqtrix.run.failed')]).toEqual(['cancelled', 'failed'])
  })
})

describe('the bound of the step log', () => {
  it('counts the steps it hides', () => {
    let record = base()
    for (let sequence = 1; sequence <= MAX_STEP_LOG + 5; sequence += 1) {
      record = applyRunEnvelope(record, row(sequence, 'inqtrix.agent.tool_limit.reached', { attempted: sequence, limit: 9 }))
    }
    expect(record.stepLog).toHaveLength(MAX_STEP_LOG)
    expect(record.stepLog[0]?.seq).toBe(6)
    expect(record.stepLogHidden).toBe(5)
  })
})


it('retains the last measured budget when the turn ends and a stage opens before its first request', () => {
  const measured = { meters: { input_tokens: { committed: 110, held: 10 } }, cost_known: false }
  const started = apply(base(), frame(turn(1, { liveness: { provider_calls: 1, budget: measured } })))
  const ended = apply(started, row(4, 'inqtrix.agent.tool.started', { tool: 'read_canvas', invocation_id: 'read' }))
  expect(runScopeProgress(ended, MODEL_TURN_SCOPE_ID)).toBeUndefined()
  const reopened = apply(ended, frame(turn(2, { stage: 'thinking' })))
  expect(runScopeProgress(reopened, MODEL_TURN_SCOPE_ID)?.budget).toMatchObject(measured)
  const next = apply(reopened, frame(turn(1, { stage: 'thinking' }), { segmentId: 'seg_2' }))
  expect(runScopeProgress(next, MODEL_TURN_SCOPE_ID)?.budget).toBeUndefined()
})

it('separates provider capacity from human input, attempts and a child’s progress', () => {
  const wait = { provider_calls: 0, retries: 0, waiting_for: 'capacity', waiting_since: 1700000030 }
  const child = apply(base(), frame(turn(1, { liveness: wait }), { runId: 'other' }))
  const label = 'Wartet auf Anbieterkapazität'
  expect(runHeadline(child, t)).not.toBe(label)
  const waiting = apply(child, frame(turn(1, { liveness: wait })))
  expect(runHeadline(waiting, t)).toBe(label)
  expect(waiting.waitingSince).toBeUndefined()
  expect(runHeadline(apply(waiting, frame(turn(2, { stage: 'thinking' }))), t)).not.toBe(label)
})
