import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DEMO_OPERATION_DESCRIPTORS } from './demoOperationDescriptors'
import { PUBLISHED_EVENT_CATALOG } from './eventCatalog.fixture'
import { registerEventCatalog } from './presentation/eventRenderers'
import { registerOperationDescriptors } from './presentation/operationDescriptors'

import { applyRunEnvelope, RETIRED_AGENT_EVENT_TYPES } from './events'
import { agentRunFromSummary, draftRevisionToRead, withAnswerDraftText } from './model'
import type { ResearchRunEvent, ResearchRunSummary } from '@/features/researchRuns/types'

function summary(overrides: Partial<ResearchRunSummary> = {}): ResearchRunSummary {
  return {
    access: { mode: 'owner' },
    run_id: 'run_agent_1',
    status: 'running',
    queue_position: null,
    question: 'Erstelle eine Marktanalyse.',
    stack: 'default',
    mode: 'workspace_agent',
    kind: 'agent',
    agent_overrides: { autonomy: 'balanced' },
    created_at: 1_700_000_000,
    started_at: 1_700_000_001,
    finished_at: null,
    elapsed_seconds: null,
    snapshot: { current_node: 'agent', last_message: '' },
    error: null,
    events_url: '/v1/runs/run_agent_1/events',
    ...overrides,
  }
}

function event(
  sequence: number,
  type: string,
  data: Record<string, unknown> = {},
): ResearchRunEvent {
  return { type, run_id: 'run_agent_1', sequence, created_at: 1_700_000_100 + sequence, data }
}

// The desk shows every tool through the descriptors the server publishes.
beforeEach(() => registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS))
afterEach(() => registerOperationDescriptors([]))

describe('applyRunEnvelope', () => {
  it('marks a run whose person took the partial state at the limit', () => {
    const base = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    const partial = applyRunEnvelope(base, event(1, 'inqtrix.agent.limit.decided', { choice: 'partial', state: 'decided' }))
    expect(partial.partialResult).toBe(true)
    const cancelled = applyRunEnvelope(base, event(1, 'inqtrix.agent.limit.decided', { choice: 'cancel', state: 'decided' }))
    expect(cancelled.partialResult).not.toBe(true)
  })

  it('keeps the reason a cancelled run ended with', () => {
    const ended = applyRunEnvelope(
      agentRunFromSummary(summary({ mode: 'agent_kernel' })),
      event(1, 'inqtrix.run.cancelled', {
        status: 'cancelled',
        reason: 'workflow_contract_changed',
        bound_contract: 1,
        worker_contract: 2,
      }),
    )

    expect(ended.status).toBe('cancelled')
    expect(ended.cancelReason).toBe('workflow_contract_changed')
  })

  it('preserves the precise budget refusal in both streamed and stored runs', () => {
    const error = { type: 'budget_exhausted', message: 'Price unavailable', code: 'price_unknown' }
    const streamed = applyRunEnvelope(
      agentRunFromSummary(summary({ mode: 'agent_kernel' })),
      event(1, 'inqtrix.run.failed', { error }),
    )
    const stored = agentRunFromSummary(summary({ mode: 'agent_kernel', status: 'failed', error }))
    expect(streamed.errorCode).toBe('price_unknown')
    expect(stored.errorCode).toBe('price_unknown')
  })

  it('retains the same typed model failure through SSE and stored run loading', () => {
    const error = { type: 'model_tool_arguments', message: 'Invalid provider arguments.' }
    const streamed = applyRunEnvelope(
      agentRunFromSummary(summary({ mode: 'agent_kernel' })),
      event(1, 'inqtrix.run.failed', { error }),
    )
    const stored = agentRunFromSummary(summary({ mode: 'agent_kernel', status: 'failed', error }))
    expect(streamed.errorCode).toBe('model_tool_arguments')
    expect(stored.errorCode).toBe('model_tool_arguments')
    expect(streamed.error).toBe('Invalid provider arguments.')
    expect(stored.error).toBe('Invalid provider arguments.')
  })

  it('reads a stored run\'s phase row as its one phase with its heading, by the row\'s first version', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.phase.changed', { phase: 'execution' }))
    record = applyRunEnvelope(record, { ...event(2, 'inqtrix.agent.phase.changed', { phase: 'done' }), schema_version: 1 })

    expect(record.phase).toBe('done')
    expect(record.stepLog.map((entry) => [entry.kind, entry.phase])).toEqual([['phase', 'execution'], ['phase', 'done']])
    expect(record.phases).toBeUndefined()
  })

  it('reads a phase row of the second version as where one declared phase stands', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    const changed = (sequence: number, data: Record<string, unknown>): ResearchRunEvent => (
      { ...event(sequence, 'inqtrix.agent.phase.changed', data), schema_version: 2 }
    )
    record = applyRunEnvelope(record, changed(1, { phase_id: 'research', state: 'active', count: 0, total: 1, started_at: 10 }))
    record = applyRunEnvelope(record, changed(2, { phase_id: 'read_evidence', state: 'active', count: 0, total: 1 }))
    record = applyRunEnvelope(record, changed(3, { phase_id: 'research', state: 'done', count: 1, total: 1, started_at: 10, finished_at: 12 }))

    expect(record.phases).toEqual([
      { phase_id: 'research', state: 'done', count: 1, total: 1, started_at: 10, finished_at: 12, openedSeq: 1 },
      { phase_id: 'read_evidence', state: 'active', count: 0, total: 1, started_at: null, finished_at: null, openedSeq: 2 },
    ])
    // No heading and no run phase from a phase of the workflow.
    expect(record.stepLog).toEqual([])
    expect(record.phase).toBe('intake')
  })

  it('reads a phase its row ended stopped as stopped, and a research child\'s stop as its last counts', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, {
      ...event(1, 'inqtrix.agent.phase.changed', { phase_id: 'write', state: 'active', started_at: 10 }), schema_version: 2,
    })
    record = applyRunEnvelope(record, {
      ...event(2, 'inqtrix.agent.phase.changed', { phase_id: 'write', state: 'stopped', started_at: 10, finished_at: 14 }),
      schema_version: 2,
    })
    expect(record.phases).toEqual([
      { phase_id: 'write', state: 'stopped', count: null, total: null, started_at: 10, finished_at: 14, openedSeq: 1 },
    ])
    // The child's row of its stop carries the searches of the round it stopped in.
    const child = (sequence: number, state: string, queries: number) => event(sequence, 'inqtrix.agent.child.progress', {
      child_run_id: 'run_child', task_id: 'call_1', event_type: 'inqtrix.agent.phase.changed',
      phase_id: 'search', state, counts: { rounds: 0, queries },
    })
    record = applyRunEnvelope(record, child(3, 'active', 0))
    record = applyRunEnvelope(record, child(4, 'stopped', 1))
    expect(record.children.run_child?.counts).toEqual({ rounds: 0, queries: 1 })
  })

  it('takes the run\'s snapshot from the event that carries it, not from a row of its own', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    const snapshot = { current_node: 'agent_kernel', phase: 'execution', phases: [{ phase_id: 'research', state: 'active' }] }
    record = applyRunEnvelope(record, {
      ...event(1, 'inqtrix.agent.phase.changed', { phase_id: 'research', state: 'active', snapshot }),
      schema_version: 2,
    })

    expect(record.snapshot).toEqual(snapshot)
    expect(record.phase).toBe('execution')
    // A child's row carries the child's snapshot, never the parent's.
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.child.progress', {
      child_run_id: 'run_child', task_id: 'call_1', snapshot: { current_node: 'search' },
    }))
    expect(record.snapshot).toEqual(snapshot)
  })

  it('ignores replayed frames (sequence gate)', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(5, 'inqtrix.agent.phase.changed', { phase: 'execution' }))
    const replay = applyRunEnvelope(record, event(5, 'inqtrix.agent.phase.changed', { phase: 'intake' }))
    expect(replay).toBe(record)
    expect(replay.phase).toBe('execution')
  })

  it('flips stale flags on control-row signals instead of copying payloads', () => {
    let record = agentRunFromSummary(summary())
    record = { ...record, approvalsStale: false, clarificationsStale: false }
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.approval.requested', { approval_id: 'a1', kind: 'tool' }))
    expect(record.approvalsStale).toBe(true)
    expect(record.approvals).toEqual([])
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.clarification.requested', { clarification_id: 'c1' }))
    expect(record.clarificationsStale).toBe(true)
  })

  it('keeps a stored plan line, auto-approval included, as its own entry', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.plan.proposed', { plan_id: 'p1', version: 1 }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.plan.revised', { version: 2, auto_approved: true }))
    expect(record.stepLog.map((entry) => [entry.kind, entry.version, entry.autoApproved])).toEqual([
      ['plan', 1, false],
      ['plan', 2, true],
    ])
  })

  it('reads the artifacts again on a stored patch proposal, with no line of its own', () => {
    const record = { ...agentRunFromSummary(summary()), artifactsStale: false }
    const after = applyRunEnvelope(record, event(1, 'inqtrix.agent.patch.proposed', { patch_id: 'p1' }))
    expect(after.artifactsStale).toBe(true)
    expect(after.stepLog).toEqual([])
  })

  it('settles a decided approval row and marks the decision in the transcript', () => {
    let record = agentRunFromSummary(summary())
    record = {
      ...record,
      approvalsStale: false,
      approvals: [{
        approvalId: 'apr-tool',
        kind: 'tool',
        status: 'pending',
        subjectType: 'tool',
        subjectId: 'call-1',
        payload: {},
        decision: '',
        note: '',
        createdAt: 1,
        decidedAt: null,
      }],
    }
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.approval.decided', {
      approval_id: 'apr-tool',
      status: 'approved',
    }))
    expect(record.approvals[0]?.status).toBe('approved')
    expect(record.approvalsStale).toBe(true)
    expect(record.stepLog.at(-1)).toMatchObject({ approvalId: 'apr-tool', detail: 'approved', kind: 'approval_decided' })
  })

  it('keeps a stored mission task as lines that carry their own text', () => {
    // The plan and task rows behind them are no longer read: the start and
    // the outcome line say what their events said.
    let record = agentRunFromSummary(summary())
    const before = record.stepLog
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.task.started', {
      task_id: 't1', ordinal: 0, tool_kind: 'web_research', attempt: 1, title: 'Marktlage erfassen',
    }))
    expect(record.stepLog).not.toBe(before)
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.child.progress', {
      task_id: 't1',
      child_run_id: 'run_child_1',
      snapshot: { current_node: 'search' },
    }))
    expect(record.children.run_child_1.snapshot?.current_node).toBe('search')
    record = applyRunEnvelope(record, event(3, 'inqtrix.agent.task.finished', {
      task_id: 't1',
      title: 'Marktlage erfassen',
      status: 'completed',
      child_run_id: 'run_child_1',
      result_summary: 'Drei Anbieter teilen den Markt.',
    }))
    expect(record.stepLog.map(({ kind, result, status, taskId, title }) => ({ kind, result, status, taskId, title })))
      .toEqual([
        { kind: 'task_started', result: undefined, status: undefined, taskId: 't1', title: 'Marktlage erfassen' },
        {
          kind: 'task_finished', result: 'Drei Anbieter teilen den Markt.', status: 'completed',
          taskId: 't1', title: 'Marktlage erfassen',
        },
      ])
  })

  it('marks failed tasks with their error and outcome', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.task.failed', {
      task_id: 't2',
      status: 'failed',
      error: 'Deadline erreicht',
    }))
    expect(record.stepLog.at(-1)).toMatchObject({
      error: 'Deadline erreicht', kind: 'task_failed', status: 'failed', taskId: 't2',
    })
  })

  it('keeps cancellation requested on the start line until the task settles', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.task.started', {
      task_id: 't-cancel',
      attempt: 1,
    }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.task.cancel_requested', {
      task_id: 't-cancel',
      status: 'cancel_requested',
    }))
    expect(record.stepLog.map((entry) => [entry.kind, entry.status])).toEqual([
      ['task_started', 'cancel_requested'],
    ])
    record = applyRunEnvelope(record, event(3, 'inqtrix.agent.task.finished', {
      task_id: 't-cancel',
      status: 'cancelled',
    }))
    expect(record.stepLog.at(-1)).toMatchObject({ kind: 'task_finished', status: 'cancelled' })
  })

  it('keeps insufficient evidence distinct from failure and completion', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.task.finished', {
      task_id: 't3',
      status: 'insufficient_evidence',
      error: 'Only one source met the evidence contract.',
    }))
    expect(record.stepLog.at(-1)).toMatchObject({
      kind: 'task_finished',
      status: 'insufficient_evidence',
    })
  })

  it('reads every retired type as retired, never as unknown', () => {
    // The list is spelled out: a type that falls out of it would turn a
    // stored mission run's lines into silence.
    expect([...RETIRED_AGENT_EVENT_TYPES].sort()).toEqual([
      'inqtrix.agent.patch.proposed',
      'inqtrix.agent.plan.proposed',
      'inqtrix.agent.plan.revised',
      'inqtrix.agent.task.cancel_requested',
      'inqtrix.agent.task.failed',
      'inqtrix.agent.task.finished',
      'inqtrix.agent.task.started',
    ])
    // An unknown type adds no line and no signal; each retired type does.
    const before = agentRunFromSummary(summary())
    for (const [index, type] of [...RETIRED_AGENT_EVENT_TYPES].entries()) {
      const after = applyRunEnvelope({ ...before, artifactsStale: false }, event(index + 1, type, {
        task_id: 't1', version: 1,
      }))
      const changed = after.stepLog.length > 0 || after.artifactsStale
      expect(changed || type === 'inqtrix.agent.task.cancel_requested', type).toBe(true)
    }
    const unknown = applyRunEnvelope({ ...before, artifactsStale: false }, event(99, 'inqtrix.agent.unheard_of', {
      task_id: 't1',
    }))
    expect([unknown.stepLog, unknown.artifactsStale]).toEqual([[], false])
  })

  it('keeps identity-only child progress in preparing state and consumes its projection', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.child.progress', {
      task_id: 't1',
      child_run_id: 'run_child_1',
      snapshot: {},
      run_status: 'running',
      current_node: 'search',
      message: 'Searching primary sources',
      metrics: { sources: 4, queries: 2 },
      attempt: 2,
      updated_at: 1_700_000_101,
      error: { type: 'provider_error', message: 'Child provider unavailable' },
    }))
    expect(record.children.run_child_1.snapshot).toBeUndefined()
    expect(record.children.run_child_1).toMatchObject({
      currentNode: 'search',
      message: 'Searching primary sources',
      metrics: { sources: 4, queries: 2 },
      attempt: 2,
      error: 'Child provider unavailable',
      errorCode: 'provider_error',
      taskId: 't1',
    })
  })

  it('artifact events only flag staleness — cached rows stay untouched', () => {
    let record = agentRunFromSummary(summary())
    const cached = {
      artifactId: 'art1', kind: 'memo' as const, title: 'Memo',
      status: 'writing' as const, revision: 1, updatedBy: 'agent' as const,
      refsCount: 0, createdAt: 1, updatedAt: 1, contentMarkdown: 'rev-1 body',
    }
    record = {
      ...record,
      artifactOrder: ['art1'],
      artifacts: { art1: cached },
      artifactsStale: false,
    }
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.artifact.updated', {
      artifact_id: 'art1',
      revision: 3,
      updated_by: 'agent',
    }))
    // Adopting the bumped revision over the OLD body would defeat the
    // list-refetch staleness check and let the cached body silently
    // overwrite the newer server revision.
    expect(record.artifacts.art1).toBe(cached)
    expect(record.artifacts.art1.revision).toBe(1)
    expect(record.artifactsStale).toBe(true)
  })

  it('publishes an answer whose text the artifact brings: writing from its start, fetched once it is ready', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.answer.started', {
      artifact_id: 'art-answer',
      publication_id: 'pub-answer',
      status: 'writing',
    }))
    expect(record.artifacts['art-answer']).toMatchObject({
      contentMarkdown: '',
      publicationId: 'pub-answer',
      status: 'writing',
    })
    expect(record.artifactsStale).toBe(false)

    const ready = applyRunEnvelope(record, event(2, 'inqtrix.answer.ready', {
      artifact_id: 'art-answer',
      publication_id: 'pub-answer',
      bytes: 16,
      status: 'ready',
    }))
    expect(ready.artifacts['art-answer']).toMatchObject({
      publicationNeedsReconcile: true,
      status: 'ready',
    })
    // The finished body and its references come with the artifact's fetch.
    expect(ready.artifactsStale).toBe(true)
  })

  it('does not fetch a completed answer ahead of its streaming publication', () => {
    const record = {
      ...agentRunFromSummary(summary()),
      artifactsStale: false,
    }
    const signalled = applyRunEnvelope(record, event(
      1,
      'inqtrix.agent.artifact.created',
      { artifact_id: 'art-answer', kind: 'answer', revision: 1 },
    ))
    expect(signalled.artifactsStale).toBe(false)

    const failed = applyRunEnvelope(signalled, event(
      2,
      'inqtrix.run.failed',
      { error: { message: 'publication failed', type: 'server_error' } },
    ))
    expect(failed.artifactsStale).toBe(true)
  })

  it('maps waiting and terminal run events onto the status', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.run.waiting', { status: 'waiting_for_approval' }))
    expect(record.status).toBe('waiting_for_approval')
    record = applyRunEnvelope(record, event(2, 'inqtrix.run.waiting', { status: 'waiting_for_input' }))
    expect(record.status).toBe('waiting_for_input')
    record = applyRunEnvelope(record, event(3, 'inqtrix.run.completed', { status: 'completed' }))
    expect(record.status).toBe('completed')
    expect(record.artifactsStale).toBe(true)
    expect(record.finishedAt).toBe('2023-11-14T22:15:03.000Z')
    expect(record.elapsedSeconds).toBe(102)
  })

  it('starts the run stopwatch from the live boundary when the queued summary had no start', () => {
    let record = agentRunFromSummary(summary({ started_at: null }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.run.started'))
    record = applyRunEnvelope(record, event(9, 'inqtrix.run.completed'))

    expect(record.startedAt).toBe('2023-11-14T22:15:01.000Z')
    expect(record.elapsedSeconds).toBe(8)
  })

  it('times only the latest queue interval across a resume and a summary refresh', () => {
    const current = agentRunFromSummary(summary({ status: 'queued', queue_position: 17, timing: {
      active_seconds: 45, waiting_seconds: 12, queued_seconds: 90, total_seconds: 147,
      segment_count: 2, resume_count: 1, current_segment_id: 'seg2', queued_since: 1_700_000_052,
    } }))
    expect(current.queuedSince).toBe(1_700_000_052)
    const working = applyRunEnvelope(current, event(1, 'inqtrix.run.resumed'))
    expect(working.queuedSince).toBeUndefined()
    const parked = applyRunEnvelope(working, event(2, 'inqtrix.run.waiting', { status: 'waiting_for_input' }))
    const queued = applyRunEnvelope(parked, event(3, 'inqtrix.run.queued', { queue_position: 2, resumed: true }))
    expect(queued.waitingSince).toBeUndefined()
    expect(queued.queuedSince).toBe(1_700_000_103)
    expect(queued.queuePosition).toBe(2)
  })

  it('marks a resumed segment running without replacing the first start', () => {
    let record = agentRunFromSummary(summary())
    const firstStartedAt = record.startedAt
    record = applyRunEnvelope(record, event(1, 'inqtrix.run.queued', {
      resumed: true,
      segment_id: 'seg_agent_1_2',
    }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.run.resumed', {
      status: 'running',
      segment_id: 'seg_agent_1_2',
      segment_ordinal: 2,
    }))

    expect(record.status).toBe('running')
    expect(record.startedAt).toBe(firstStartedAt)
  })

  it('preserves authoritative terminal timing while replaying persisted events', () => {
    let record = agentRunFromSummary(summary({
      elapsed_seconds: 77,
      finished_at: 1_700_000_078,
      status: 'completed',
    }))
    record = applyRunEnvelope(record, event(9, 'inqtrix.run.completed'))

    expect(record.finishedAt).toBe('2023-11-14T22:14:38.000Z')
    expect(record.elapsedSeconds).toBe(77)
  })

  it('maps kernel tool events onto the ONE activity-step protocol', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.started', {
      tool: 'web_instant',
      tool_call_id: 'call_1',
      args_preview: 'WM 2026 Spielplan',
    }))

    // Live line: operation + literal query, running.
    expect(record.activity).toMatchObject({
      detail: 'WM 2026 Spielplan',
      operationCode: 'web_instant',
      status: 'running',
    })
    const running = record.stepLog.filter((item) => item.kind === 'activity')
    expect(running).toHaveLength(1)
    expect(running[0]).toMatchObject({
      activityOperationCode: 'web_instant',
      detail: 'WM 2026 Spielplan',
      status: 'running',
    })

    // finished SETTLES the same row (no second line) and keeps the query.
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.tool.finished', {
      tool: 'web_instant',
      tool_call_id: 'call_1',
      status: 'success',
    }))
    const settled = record.stepLog.filter((item) => item.kind === 'activity')
    expect(settled).toHaveLength(1)
    expect(settled[0]).toMatchObject({
      detail: 'WM 2026 Spielplan',
      status: 'completed',
    })
  })

  it('settles a tool row by its call id and keeps the document it read', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.started', {
      tool: 'read_canvas',
      tool_call_id: 'call_2',
      args_preview: '',
      artifact_id: 'art_1',
    }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.tool.finished', {
      tool: 'read_canvas',
      tool_call_id: 'call_2',
      status: 'error',
    }))
    const rows = record.stepLog.filter((item) => item.kind === 'activity')
    expect(rows).toHaveLength(1)
    // The settled row still knows which document it read.
    expect(rows[0]).toMatchObject({ artifactId: 'art_1', activityOperationCode: 'read_canvas', status: 'failed' })
  })

  it('settles the calls a stopped run had open as stopped, never as done', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.started', {
      tool: 'web_instant', tool_call_id: 'call_read', args_preview: '',
    }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.tool.started', {
      tool: 'read_canvas', tool_call_id: 'call_write', args_preview: '',
    }))
    // The end of the stopped run ends both: one cut off, one that may have taken effect.
    record = applyRunEnvelope(record, event(3, 'inqtrix.agent.tool.finished', {
      tool: 'web_instant', tool_call_id: 'call_read', status: 'cancelled',
    }))
    record = applyRunEnvelope(record, event(4, 'inqtrix.agent.tool.finished', {
      tool: 'read_canvas', tool_call_id: 'call_write', status: 'outcome_unknown',
    }))
    const rows = record.stepLog.filter((item) => item.kind === 'activity')
    expect(rows.map((row) => [row.activityOperationCode, row.status])).toEqual([
      ['web_instant', 'cancelled'],
      ['read_canvas', 'cancelled'],
    ])
  })

  it('shows no preview for a legacy JSON args_preview without a query, never its id', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.started', {
      tool: 'read_research_report',
      tool_call_id: 'call_r',
      args_preview: '{"report_id": "run_8198"}',
    }))
    expect(record.activity?.detail ?? '').toBe('')
  })

  it('unwraps a legacy JSON args_preview to the bare query', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.started', {
      tool: 'search_project_knowledge',
      tool_call_id: 'call_3',
      args_preview: '{"query": "Compliance-Last Anbieter"}',
    }))
    expect(record.activity).toMatchObject({
      detail: 'Compliance-Last Anbieter',
      operationCode: 'search_project_knowledge',
    })
  })

  it('settles a tool row across a phase flip and by bare call id', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.started', {
      tool: 'web_instant',
      tool_call_id: 'call_9',
      args_preview: 'Marktlage',
    }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.phase.changed', {
      phase: 'done', previous_phase: 'execution',
    }))
    // finished after the phase flip AND with a lost tool name: the call
    // id alone must settle the SAME row.
    record = applyRunEnvelope(record, event(3, 'inqtrix.agent.tool.finished', {
      tool: '',
      tool_call_id: 'call_9',
      status: 'success',
    }))
    const rows = record.stepLog.filter((item) => item.kind === 'activity')
    expect(rows).toHaveLength(1)
    expect(rows[0]).toMatchObject({
      detail: 'Marktlage',
      status: 'completed',
      activityOperationCode: 'web_instant',
    })
    expect(record.activity).toMatchObject({
      operationCode: 'web_instant',
      status: 'completed',
    })
  })

  it('settles still-running tool rows at a terminal run event', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.started', {
      tool: 'web_instant',
      tool_call_id: 'call_10',
      args_preview: 'Abbruch mitten im Call',
    }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.run.failed', {
      error: { code: 'iteration_limit', message: 'Limit erreicht.' },
    }))
    const rows = record.stepLog.filter((item) => item.kind === 'activity')
    expect(rows).toHaveLength(1)
    expect(rows[0]?.status).toBe('failed')
  })

  it.each(['write_todos', 'ask_user'])('keeps %s completions off the activity log even without a reply name', (tool) => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.started', {
      tool,
      tool_call_id: 'call_4',
      args_preview: '{"todos": []}',
    }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.tool.finished', {
      tool: '', tool_call_id: 'call_4', status: 'error',
    }))
    expect(record.stepLog).toHaveLength(0)
    expect(record.activity).toBeUndefined()
  })

  it('does not invent a search from an anonymous orphan completion', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.finished', {
      tool: '', tool_call_id: 'unseen_call', status: 'error',
    }))
    expect(record.stepLog).toHaveLength(0)
    expect(record.activity).toBeUndefined()
  })

  it('reads structured run.failed errors with the legacy message fallback', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.run.failed', {
      error: { code: 'iteration_limit', message: 'Der Lauf hat sein Schritt-Limit erreicht.' },
    }))
    expect(record.status).toBe('failed')
    expect(record.error).toBe('Der Lauf hat sein Schritt-Limit erreicht.')

    let legacy = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    legacy = applyRunEnvelope(legacy, event(1, 'inqtrix.run.failed', {
      message: 'Serverfehler.',
    }))
    expect(legacy.error).toBe('Serverfehler.')
  })

  it('carries the findings a review sends as their own type into one review row', () => {
    // Data only: the row's words come from the desk's texts, so the row
    // keeps the full count when the list it shows is bounded or a half
    // finding is dropped.
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.review.findings', {
      findings: [
        { target: 'chat', finding: 'Ohne Beleg.', quote: 'Der Markt wuchs um 12 %.', marked: false },
        { target: 'art_1', finding: 'Nur am Anbietertext messbar.', quote: 'Die Quelle ist eindeutig.', marked: true },
        { target: 'chat', finding: 'Ohne Zitat.', quote: '', marked: false },
      ],
      unapplied: [],
      revision: null,
    }))
    expect(record.stepLog.map(({ activityKind, findingCount, findings, kind, unapplied }) => (
      { activityKind, findingCount, findings, kind, unapplied }
    ))).toEqual([{
      activityKind: 'deep_review_findings',
      findingCount: 3,
      findings: [
        { quote: 'Der Markt wuchs um 12 %.', finding: 'Ohne Beleg.', target: 'chat' },
        { quote: 'Die Quelle ist eindeutig.', finding: 'Nur am Anbietertext messbar.', target: 'art_1' },
      ],
      kind: 'activity',
      unapplied: undefined,
    }])
  })

  it('carries the findings a revision left standing, each with the code of why', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.review.findings', {
      findings: [],
      unapplied: [
        { target: 'chat', finding: 'Gliederung ergänzen.', reason: 'write_conflict' },
        { target: 'chat', finding: '', reason: 'anchor_missing' },
      ],
      revision: 'partially_discarded',
    }))
    expect(record.stepLog.map(({ activityKind, findings, kind, revisionState, unapplied }) => (
      { activityKind, findings, kind, revisionState, unapplied }
    ))).toEqual([{
      activityKind: 'critic_revision_discarded',
      findings: undefined,
      kind: 'activity',
      revisionState: 'partially_discarded',
      unapplied: [{ finding: 'Gliederung ergänzen.', reason: 'write_conflict' }],
    }])
  })

  it('keeps the result a stored task reported on its outcome line', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.task.finished', {
      task_id: 'k1',
      status: 'completed',
      metrics: { sources: 7, queries: 3, claims: 4 },
      result_summary: 'Seven relevant sources support the finding.',
    }))
    expect(record.stepLog.at(-1)?.result).toBe('Seven relevant sources support the finding.')
  })


  it('keeps a retried child running on a queued projection, with the earlier error', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.child.progress', {
      task_id: 't1',
      child_run_id: 'child-1',
      run_status: 'failed',
      attempt: 1,
      error: { code: 'timeout', message: 'First attempt timed out' },
    }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.child.progress', {
      task_id: 't1',
      child_run_id: 'child-1',
      run_status: 'queued',
      attempt: 2,
    }))
    expect(record.children['child-1']).toMatchObject({
      runStatus: 'queued',
      attempt: 2,
      error: 'First attempt timed out',
      errorCode: 'timeout',
    })
  })

  it('keeps a child asked to stop apart until its end arrives, from the request in the parent log', () => {
    const progress = (sequence: number, runStatus: string, childEvent: string) =>
      event(sequence, 'inqtrix.agent.child.progress', {
        task_id: 'call_batch:0',
        child_run_id: 'child-1',
        run_status: runStatus,
        event_type: childEvent,
      })
    let record = applyRunEnvelope(agentRunFromSummary(summary()), progress(1, 'running', 'inqtrix.run.started'))
    expect(record.children['child-1'].cancelRequested).toBeUndefined()

    record = applyRunEnvelope(record, progress(2, 'running', 'inqtrix.run.cancel_requested'))
    expect(record.children['child-1']).toMatchObject({ cancelRequested: true, runStatus: 'running' })
    // A step the child still reports keeps the request.
    record = applyRunEnvelope(record, progress(3, 'running', 'inqtrix.node.finished'))
    expect(record.children['child-1'].cancelRequested).toBe(true)
    record = applyRunEnvelope(record, progress(4, 'cancelled', 'inqtrix.run.cancelled'))
    expect(record.children['child-1']).toMatchObject({ cancelRequested: true, runStatus: 'cancelled' })
  })
})

describe('stepLog (transcript lines)', () => {
  it('appends ordered entries for phases, activity, plan and tasks', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(
      record,
      event(1, 'inqtrix.agent.phase.changed', { phase: 'discovery' }),
    )
    record = applyRunEnvelope(
      record,
      event(2, 'inqtrix.agent.tool.started', {
        tool: 'web_instant',
        tool_call_id: 'call_1',
        args_preview: 'EU AI Act Anforderungen',
      }),
    )
    record = applyRunEnvelope(
      record,
      event(3, 'inqtrix.agent.plan.proposed', {
        plan_id: 'plan_1',
        version: 1,
      }),
    )
    record = applyRunEnvelope(
      record,
      event(4, 'inqtrix.agent.task.started', { task_id: 't1', attempt: 1 }),
    )
    record = applyRunEnvelope(
      record,
      event(5, 'inqtrix.agent.task.failed', {
        task_id: 't1',
        status: 'failed',
        error: 'Sammlung nicht sichtbar oder unbekannt: kc_x',
      }),
    )
    expect(record.stepLog.map((entry) => entry.kind)).toEqual([
      'phase',
      'activity',
      'plan',
      'task_started',
      'task_failed',
    ])
    expect(record.stepLog[1].detail).toBe('EU AI Act Anforderungen')
    expect(record.stepLog[2].version).toBe(1)
    expect(record.stepLog[4].error).toContain('kc_x')
    // Entries carry the event sequence for stable keys/ordering.
    expect(record.stepLog.map((entry) => entry.seq)).toEqual([1, 2, 3, 4, 5])
  })

  it('appends decision markers that join with the control rows', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(
      record,
      event(1, 'inqtrix.agent.clarification.answered', {
        clarification_id: 'cl_1',
      }),
    )
    record = applyRunEnvelope(
      record,
      event(2, 'inqtrix.agent.approval.decided', {
        approval_id: 'apr_1',
        status: 'approved',
      }),
    )
    expect(record.stepLog).toEqual([
      expect.objectContaining({
        clarificationId: 'cl_1',
        kind: 'clarification_answered',
      }),
      expect.objectContaining({
        approvalId: 'apr_1',
        detail: 'approved',
        kind: 'approval_decided',
      }),
    ])
  })

  it('captures narration prose from the narration event', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(
      record,
      event(1, 'inqtrix.agent.narration', {
        kind: 'discovery',
        narration_id: 'n-discovery',
        phase: 'discovery',
        text: 'Ich habe eine Sammlung mit 12 Dokumenten gefunden.',
      }),
    )
    expect(record.stepLog[0]).toEqual(
      expect.objectContaining({
        kind: 'narration',
        narrationId: 'n-discovery',
        phase: 'discovery',
        text: 'Ich habe eine Sammlung mit 12 Dokumenten gefunden.',
      }),
    )
  })

  it('preserves catch-up versus live provenance on transcript entries', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(
      record,
      event(1, 'inqtrix.agent.narration', {
        narration_id: 'n-discovery',
        text: 'Persistierte Zwischenmeldung.',
      }),
      { arrivedLive: false },
    )
    expect(record.stepLog[0].arrivedLive).toBe(false)

    record = applyRunEnvelope(
      record,
      event(2, 'inqtrix.agent.narration', {
        narration_id: 'n-discovery',
        text: 'Neue Live-Fortsetzung.',
      }),
      { arrivedLive: true },
    )
    expect(record.stepLog[0]).toMatchObject({
      arrivedLive: true,
      seq: 1,
      text: 'Neue Live-Fortsetzung.',
    })
  })

  it('upserts a re-emitted narration id in place instead of duplicating', () => {
    // The critic replan loop re-runs synthesis and re-emits the stable
    // narration_id 'n-synthesis' with a FRESH higher sequence — the
    // sequence guard does not suppress it, so without id-dedup the line
    // would multiply in the transcript.
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(
      record,
      event(1, 'inqtrix.agent.narration', {
        narration_id: 'n-synthesis',
        text: 'Ich schreibe das Memo mit 3 Abschnitten.',
      }),
    )
    record = applyRunEnvelope(
      record,
      event(2, 'inqtrix.agent.tool.started', { tool: 'web_instant', tool_call_id: 'call_x', args_preview: 'x' }),
    )
    record = applyRunEnvelope(
      record,
      event(9, 'inqtrix.agent.narration', {
        narration_id: 'n-synthesis',
        text: 'Ich schreibe das Memo mit 4 Abschnitten.',
      }),
    )
    const narrations = record.stepLog.filter(
      (entry) => entry.kind === 'narration',
    )
    expect(narrations).toHaveLength(1)
    // Text updated in place; seq stays at the original for key stability.
    expect(narrations[0].text).toBe('Ich schreibe das Memo mit 4 Abschnitten.')
    expect(narrations[0].seq).toBe(1)
    // The intervening activity line kept its position (no reordering).
    expect(record.stepLog.map((entry) => entry.kind)).toEqual([
      'narration',
      'activity',
    ])
  })

  it('keeps a runtime line as its template, parameters, language and references, updated in place', () => {
    // The server names a template and its data; the desk words it when it
    // shows the line. The slot's next line replaces the template and its
    // parameters with its own. Template lines are rows of the second version.
    const line = (sequence: number, data: Record<string, unknown>) => ({
      ...event(sequence, 'inqtrix.agent.narration', data), schema_version: 2,
    })
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, line(1, {
      narration_id: 'kernel_deep_review', kind: 'change', text: null,
      template_key: 'kernel_review_findings_revising', params: { count: 2, dropped: { nested: true } },
      language: 'de', phase_id: 'review', related: [{ kind: 'phase', key: 'review' }, { kind: 'run', key: 'x' }],
      final: false,
    }))
    record = applyRunEnvelope(record, line(2, {
      narration_id: 'kernel_deep_review', kind: 'finding', text: null,
      template_key: 'kernel_review_finished', params: {}, language: 'de', phase_id: 'review',
      related: [{ kind: 'phase', key: 'review' }, { kind: 'entity', key: 'run_1:outcome' }], final: true,
    }))

    expect(record.stepLog).toEqual([expect.objectContaining({
      kind: 'narration',
      detail: 'finding',
      narrationId: 'kernel_deep_review',
      open: undefined,
      text: undefined,
      templateKey: 'kernel_review_finished',
      params: {},
      language: 'de',
      related: [{ kind: 'phase', key: 'review' }, { kind: 'entity', key: 'run_1:outcome' }],
      seq: 1,
    })])
    const revising = applyRunEnvelope(agentRunFromSummary(summary()), line(1, {
      narration_id: 'kernel_deep_review', kind: 'change', template_key: 'kernel_review_findings_revising',
      params: { count: 2, dropped: { nested: true } }, language: 'de',
      related: [{ kind: 'phase', key: 'review' }, { kind: 'run', key: 'x' }], final: false,
    }))
    expect([revising.stepLog[0].params, revising.stepLog[0].related, revising.stepLog[0].open])
      .toEqual([{ count: 2 }, [{ kind: 'phase', key: 'review' }], true])
  })

  it('replays are no-ops for the log too', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(
      record,
      event(3, 'inqtrix.agent.phase.changed', { phase: 'planning' }),
    )
    const replay = applyRunEnvelope(
      record,
      event(3, 'inqtrix.agent.phase.changed', { phase: 'planning' }),
    )
    expect(replay).toBe(record)
    expect(record.stepLog).toHaveLength(1)
  })
})

describe('model_resolution events', () => {
  it('keeps only ANSWER-node resolutions on the record', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(
      record,
      event(1, 'inqtrix.node.model_resolution', {
        node: 'agent_intake',
        model: 'fast-model',
        effort: '',
        tier: 'fast',
        model_source: 'tier:fast',
      }),
    )
    // Assembly-line provenance never drives the chip.
    expect(record.modelResolution).toBeUndefined()
    record = applyRunEnvelope(
      record,
      event(2, 'inqtrix.node.model_resolution', {
        node: 'agent_synthesis',
        model: 'opus-x',
        effort: 'xhigh',
        tier: 'high',
        model_source: 'explicit_request',
      }),
    )
    expect(record.modelResolution).toEqual({
      model: 'opus-x',
      effort: 'xhigh',
      tier: 'high',
      modelSource: 'explicit_request',
    })
    // A later answer-node resolution wins (the kernel/answer call is
    // the one the chip should describe).
    record = applyRunEnvelope(
      record,
      event(3, 'inqtrix.node.model_resolution', {
        node: 'agent_answer',
        model: 'opus-x',
        effort: 'high',
        tier: 'high',
        model_source: 'explicit_request',
      }),
    )
    expect(record.modelResolution?.effort).toBe('high')
  })
})

/**
 * File chips: artifact.created/updated events (kinds memo|deliverable)
 * collect into the turn's touchedArtifacts — deduped by artifact, first
 * touch keeps its position and its `created` provenance, an update
 * refreshes revision/title in place. Everything else never chips.
 */
describe('touchedArtifacts (file chips)', () => {
  it('collects a created memo and dedupes its later update in place', () => {
    const base = agentRunFromSummary(summary())
    const created = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.artifact.created', {
        artifact_id: 'art_memo',
        kind: 'memo',
        revision: 1,
        updated_by: 'agent',
      }),
      { arrivedLive: true },
    )
    expect(created.touchedArtifacts).toHaveLength(1)
    expect(created.touchedArtifacts[0]).toMatchObject({
      arrivedLive: true,
      artifactId: 'art_memo',
      created: true,
      kind: 'memo',
      revision: 1,
    })

    const withDeliverable = applyRunEnvelope(
      created,
      event(2, 'inqtrix.agent.artifact.created', {
        artifact_id: 'art_report',
        kind: 'deliverable',
        revision: 1,
        title: 'Marktbericht',
      }),
      { arrivedLive: true },
    )
    const updated = applyRunEnvelope(
      withDeliverable,
      event(3, 'inqtrix.agent.artifact.updated', {
        artifact_id: 'art_memo',
        kind: 'memo',
        revision: 2,
        updated_by: 'agent',
      }),
      { arrivedLive: true },
    )
    // Still two chips; the memo kept its FIRST position and its created
    // provenance while the revision advanced.
    expect(updated.touchedArtifacts.map((item) => item.artifactId)).toEqual([
      'art_memo',
      'art_report',
    ])
    expect(updated.touchedArtifacts[0].revision).toBe(2)
    expect(updated.touchedArtifacts[0].created).toBe(true)
    expect(updated.touchedArtifacts[1].title).toBe('Marktbericht')
  })

  it('never chips other kinds, kindless user PUTs, or conflict markers', () => {
    const base = agentRunFromSummary(summary())
    let record = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.artifact.created', {
        artifact_id: 'art_evidence',
        kind: 'evidence_bundle',
        revision: 1,
      }),
      { arrivedLive: true },
    )
    // A user PUT emits artifact.updated WITHOUT a kind field.
    record = applyRunEnvelope(
      record,
      event(2, 'inqtrix.agent.artifact.updated', {
        artifact_id: 'art_memo',
        revision: 5,
        updated_by: 'user',
      }),
      { arrivedLive: true },
    )
    record = applyRunEnvelope(
      record,
      event(3, 'inqtrix.agent.artifact.edit_conflict', {
        artifact_id: 'art_memo',
        kind: 'memo',
      }),
      { arrivedLive: true },
    )
    expect(record.touchedArtifacts).toEqual([])
    // The invalidation signal itself still fired: the list refetch that
    // reloads the rows is unaffected by the chip decision.
    expect(record.artifactsStale).toBe(true)
  })

  it('marks replayed chips as not live (no entrance motion)', () => {
    const base = agentRunFromSummary(summary())
    const replayed = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.artifact.created', {
        artifact_id: 'art_memo',
        kind: 'memo',
        revision: 1,
      }),
      { arrivedLive: false },
    )
    expect(replayed.touchedArtifacts[0].arrivedLive).toBe(false)
  })

  it('accumulates the server line delta and keeps from_revision sticky', () => {
    const base = agentRunFromSummary(summary())
    const first = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.artifact.updated', {
        artifact_id: 'art_doc',
        from_revision: 3,
        kind: 'deliverable',
        lines_added: 4,
        lines_removed: 1,
        revision: 4,
        title: 'Bericht',
      }),
      { arrivedLive: true },
    )
    expect(first.touchedArtifacts[0]).toMatchObject({
      created: false,
      fromRevision: 3,
      linesAdded: 4,
      linesRemoved: 1,
      revision: 4,
    })
    const second = applyRunEnvelope(
      first,
      event(2, 'inqtrix.agent.artifact.updated', {
        artifact_id: 'art_doc',
        from_revision: 4,
        kind: 'deliverable',
        lines_added: 2,
        lines_removed: 5,
        revision: 5,
        title: 'Bericht',
      }),
      { arrivedLive: true },
    )
    // The turn diff spans FIRST touch -> latest revision; numbers sum.
    expect(second.touchedArtifacts[0]).toMatchObject({
      fromRevision: 3,
      linesAdded: 6,
      linesRemoved: 6,
      revision: 5,
    })
  })

  it('drops the sum honestly when one contributor carries no numbers', () => {
    const base = agentRunFromSummary(summary())
    const counted = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.artifact.updated', {
        artifact_id: 'art_doc',
        from_revision: 1,
        kind: 'deliverable',
        lines_added: 4,
        lines_removed: 1,
        revision: 2,
      }),
      { arrivedLive: true },
    )
    const degraded = applyRunEnvelope(
      counted,
      // A row from a server that sends no line counts, or the size
      // guard: the revision advances without any numbers.
      event(2, 'inqtrix.agent.artifact.updated', {
        artifact_id: 'art_doc',
        kind: 'deliverable',
        revision: 3,
      }),
      { arrivedLive: true },
    )
    expect(degraded.touchedArtifacts[0].revision).toBe(3)
    expect(degraded.touchedArtifacts[0].fromRevision).toBe(1)
    expect(degraded.touchedArtifacts[0].linesAdded).toBeUndefined()
    expect(degraded.touchedArtifacts[0].linesRemoved).toBeUndefined()

    // A HALF payload (only one side present) is just as unsummable —
    // never a NaN, never a partial number.
    const half = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.artifact.updated', {
        artifact_id: 'art_half',
        kind: 'deliverable',
        lines_removed: 2,
        revision: 2,
      }),
      { arrivedLive: true },
    )
    expect(half.touchedArtifacts[0].linesAdded).toBeUndefined()
    expect(half.touchedArtifacts[0].linesRemoved).toBeUndefined()
  })

  it('derives from_revision when the event carries none (revision - 1)', () => {
    const base = agentRunFromSummary(summary())
    const legacy = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.artifact.updated', {
        artifact_id: 'art_doc',
        kind: 'memo',
        revision: 4,
      }),
      { arrivedLive: true },
    )
    expect(legacy.touchedArtifacts[0].fromRevision).toBe(3)
  })

  it('rebuilds the sent-comments record from the attached event', () => {
    const base = agentRunFromSummary(summary())
    const attached = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.canvas_context.attached', {
        artifact_id: 'art_doc',
        comments: [
          { comment: 'Bitte kuerzen.', quote_preview: 'Erster Satz\u2026' },
          { comment: 'Zahl ergaenzen.', quote_preview: 'Umsatz stieg' },
        ],
        revision: 3,
      }),
      { arrivedLive: false },
    )
    expect(attached.canvasContextMeta).toEqual({
      artifactId: 'art_doc',
      comments: [
        { comment: 'Bitte kuerzen.', quotePreview: 'Erster Satz\u2026' },
        { comment: 'Zahl ergaenzen.', quotePreview: 'Umsatz stieg' },
      ],
      revision: 3,
    })
  })

  it('records the rules a run works under, with their frozen revision', () => {
    // The revision is the one thing the typed question does not show.
    const base = agentRunFromSummary(summary())
    const attached = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.requirement.attached', {
        free_text_chars: 0,
        review: 'assignment',
        rules: [
          { label: 'Executive Briefing', revision: 3, template_id: 'pt_brief' },
          { label: 'Lektor', revision: 1, template_id: 'pt_lektor' },
        ],
      }),
      { arrivedLive: false },
    )
    expect(attached.requirementMeta).toEqual({
      freeTextChars: 0,
      review: 'assignment',
      rules: [
        { label: 'Executive Briefing', revision: 3, templateId: 'pt_brief' },
        { label: 'Lektor', revision: 1, templateId: 'pt_lektor' },
      ],
    })
  })

  it('keeps a role child\'s last settled step and the server\'s count', () => {
    const base = agentRunFromSummary(summary())
    const stepped = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.child.progress', {
        child_run_id: 'run_role', event_type: 'inqtrix.agent.tool.finished',
        run_status: 'running', task_id: 'call_review', tool: 'read_evidence', tool_calls: 5,
      }),
    )
    expect(stepped.children.run_role).toMatchObject({ lastTool: 'read_evidence', toolCalls: 5 })
    // A later lifecycle projection carries no step and keeps the last one.
    const later = applyRunEnvelope(
      stepped,
      event(2, 'inqtrix.agent.child.progress', {
        child_run_id: 'run_role', event_type: 'inqtrix.agent.phase.changed',
        run_status: 'running', snapshot: { phase: 'execution' }, task_id: 'call_review',
      }),
    )
    expect(later.children.run_role).toMatchObject({ lastTool: 'read_evidence', toolCalls: 5 })
  })

  it('keeps the title a rule was attached under, and invents none', () => {
    // The title is what the pill showed when the rule was attached; a part
    // stored before titles were kept has none, and the reader falls back.
    const attached = applyRunEnvelope(
      agentRunFromSummary(summary()),
      event(1, 'inqtrix.agent.requirement.attached', {
        free_text_chars: 0,
        review: 'assignment',
        rules: [
          { label: 'briefing', revision: 3, template_id: 'pt_brief', title: 'Executive Briefing' },
          { label: 'lektor', revision: 1, template_id: 'pt_lektor' },
        ],
      }),
      { arrivedLive: false },
    )
    expect(attached.requirementMeta?.rules).toEqual([
      { label: 'briefing', revision: 3, templateId: 'pt_brief', title: 'Executive Briefing' },
      { label: 'lektor', revision: 1, templateId: 'pt_lektor' },
    ])
  })

  it('keeps an unknown typed length and an unknown review value as they came', () => {
    const base = agentRunFromSummary(summary())
    const attached = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.requirement.attached', {
        free_text_chars: null,
        review: 'per_section',
        rules: [{ label: 'Lektor', revision: 2, template_id: 'pt_lektor' }],
      }),
      { arrivedLive: true },
    )
    expect(attached.requirementMeta).toMatchObject({ freeTextChars: null, review: 'per_section' })
  })

  it('says so, once, when it drops a rule part that is not whole', () => {
    // Half a rule name is no record — but dropping it silently would
    // hide a server that sends broken parts.
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    try {
      const base = agentRunFromSummary(summary())
      const attached = applyRunEnvelope(
        base,
        event(1, 'inqtrix.agent.requirement.attached', {
          free_text_chars: 0,
          review: 'assignment',
          rules: [
            { label: 'Lektor', revision: 2, template_id: 'pt_lektor' },
            { label: '', revision: 1, template_id: 'pt_x' },
            { label: 'Kaputt', template_id: 'pt_y' },
          ],
        }),
        { arrivedLive: true },
      )
      expect(attached.requirementMeta?.rules).toEqual([
        { label: 'Lektor', revision: 2, templateId: 'pt_lektor' },
      ])
      expect(warn).toHaveBeenCalledTimes(1)
      expect(String(warn.mock.calls[0][0])).toContain(base.runId)
    } finally {
      warn.mockRestore()
    }
  })

  it('stays quiet when every rule part is whole', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    try {
      applyRunEnvelope(
        agentRunFromSummary(summary()),
        event(1, 'inqtrix.agent.requirement.attached', {
          free_text_chars: 0,
          review: 'assignment',
          rules: [{ label: 'Lektor', revision: 2, template_id: 'pt_lektor' }],
        }),
        { arrivedLive: true },
      )
      expect(warn).not.toHaveBeenCalled()
    } finally {
      warn.mockRestore()
    }
  })

  it('never chips a kind-less rename signal despite its title', () => {
    const base = agentRunFromSummary(summary())
    const renamed = applyRunEnvelope(
      base,
      event(1, 'inqtrix.agent.artifact.updated', {
        artifact_id: 'art_doc',
        renamed: true,
        revision: 2,
        title: 'Neuer Titel',
        updated_by: 'user',
      }),
      { arrivedLive: true },
    )
    expect(renamed.touchedArtifacts).toEqual([])
    // The staleness signal still refreshes names everywhere.
    expect(renamed.artifactsStale).toBe(true)
  })
})

describe('answer.started announces the citation labels', () => {
  it('keeps them so the STREAMED text can render its citations', () => {
    // Without them the body streams with plain `[W1]` and is rewritten
    // wholesale the moment the answer settles — which reads as the
    // message being re-inserted.
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.answer.started', {
      artifact_id: 'art-answer',
      publication_id: 'pub-answer',
      reference_labels: ['W1', 'W2', 'W3'],
      status: 'writing',
    }))
    expect(record.artifacts['art-answer']?.publicationRefLabels).toEqual([
      'W1',
      'W2',
      'W3',
    ])
  })

  it('stays undefined when an older server announces none', () => {
    // Degrade to unlinked citations, never invent links.
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.answer.started', {
      artifact_id: 'art-answer',
      publication_id: 'pub-answer',
      status: 'writing',
    }))
    expect(
      record.artifacts['art-answer']?.publicationRefLabels,
    ).toBeUndefined()
  })
})

describe('phase headings fold when a segment re-enters the same phase', () => {
  const phases = (record: ReturnType<typeof agentRunFromSummary>) =>
    record.stepLog.filter((item) => item.kind === 'phase').map((item) => item.phase)

  it('appends one heading for execution, execution', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.phase.changed', { phase: 'execution' }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.phase.changed', { phase: 'execution' }))
    expect(phases(record)).toEqual(['execution'])
    expect(record.phase).toBe('execution')
  })

  it('keeps a genuine return to an earlier phase', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.phase.changed', { phase: 'execution' }))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.phase.changed', { phase: 'synthesis' }))
    record = applyRunEnvelope(record, event(3, 'inqtrix.agent.phase.changed', { phase: 'execution' }))
    expect(phases(record)).toEqual(['execution', 'synthesis', 'execution'])
  })
})

describe('tool rows remember the todo they served and when they started', () => {
  it('stamps todoIndex and startedAt, and keeps startedAt across the settle', () => {
    let record = agentRunFromSummary(summary())
    record = applyRunEnvelope(record, event(1, 'inqtrix.agent.tool.started', {
      tool: 'run_deep_mission', invocation_id: 'inv_1', args_preview: 'Memo', todo_index: 1,
    }))
    const row = record.stepLog.find((item) => item.activityKey === 'tool:inv_1')
    expect(row?.todoIndex).toBe(1)
    expect(row?.startedAt).toBe(1_700_000_101)
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.tool.finished', {
      tool: 'run_deep_mission', invocation_id: 'inv_1', status: 'success',
    }))
    const settled = record.stepLog.find((item) => item.activityKey === 'tool:inv_1')
    expect(settled?.status).toBe('completed')
    expect(settled?.startedAt).toBe(1_700_000_101)
    expect(settled?.at).toBe(1_700_000_102)
    expect(settled?.todoIndex).toBe(1)
  })

  it('remembers the first child projection', () => {
    let record = agentRunFromSummary(summary())
    const progress = (sequence: number, data: Record<string, unknown>) =>
      event(sequence, 'inqtrix.agent.child.progress', {
        child_run_id: 'run_child', task_id: 'call_1', run_status: 'running', ...data,
      })
    record = applyRunEnvelope(record, progress(1, { event_type: 'inqtrix.agent.phase.changed' }))
    expect(record.children.run_child.startedAt).toBe(1_700_000_101)
    record = applyRunEnvelope(record, progress(2, { event_type: 'inqtrix.agent.tool.finished', tool: 'read_evidence', tool_calls: 1 }))
    expect(record.children.run_child.startedAt).toBe(1_700_000_101)
  })

})

describe('the outcome record', () => {
  const record = (sequence: number, data: Record<string, unknown>) => event(sequence, 'inqtrix.agent.outcome', {
    outcome_id: 'run_agent_1:outcome', final: 'completed', review: 'completed', round: 1,
    revision: 'none', accounting: 'complete', applied: 0, codes: [], limits: [],
    open: { by_code: {}, by_kind: {} }, lines: [], summary: 'Geprüft · ohne Befund', ...data,
  })

  it('keeps the latest outcome record per run', () => {
    // A redelivered segment repeats its record; the later one is the one
    // the run ended with.
    let run = agentRunFromSummary(summary())
    run = applyRunEnvelope(run, record(1, { summary: 'Vor der Prüfung beendet', review: 'not_run' }))
    run = applyRunEnvelope(run, record(2, { summary: 'Geprüft · 1 Punkt nicht geprüft' }))
    expect(run.outcome?.summary).toBe('Geprüft · 1 Punkt nicht geprüft')
  })

  it('keeps the outcome out of the step log', () => {
    // The step log is bounded; the record is run state the recap must
    // never lose to that bound.
    let run = agentRunFromSummary(summary())
    run = applyRunEnvelope(run, event(1, 'inqtrix.agent.phase.changed', { phase: 'critic' }))
    const steps = run.stepLog.length
    run = applyRunEnvelope(run, record(2, {}))
    expect([run.stepLog.length, run.outcome?.summary]).toEqual([steps, 'Geprüft · ohne Befund'])
  })

  it('does not read a record without its summary', () => {
    let run = agentRunFromSummary(summary())
    run = applyRunEnvelope(run, record(1, { summary: undefined }))
    expect(run.outcome).toBeUndefined()
  })

  it('reads the lines as whole lines only', () => {
    let run = agentRunFromSummary(summary())
    run = applyRunEnvelope(run, record(1, {
      lines: [
        { kind: 'not_checked', text: 'Quelle A nicht gelesen.', reasons: [] },
        { kind: 'limit', text: 'Lesegrenze erreicht.', reasons: ['extraction_limit', 7] },
        { kind: 'finding', text: '' , reasons: [] },
        'kein Objekt',
      ],
    }))
    expect(run.outcome?.lines).toEqual([
      { kind: 'not_checked', text: 'Quelle A nicht gelesen.', reasons: [] },
      { kind: 'limit', text: 'Lesegrenze erreicht.', reasons: ['extraction_limit'] },
    ])
  })

  it('reads the details and every whole mark', () => {
    let run = agentRunFromSummary(summary())
    run = applyRunEnvelope(run, record(1, {
      summary: 'Geprüft · 2 Aussagen: 1 vom Anbieter zugeschrieben, 1 nicht ausreichend belegt',
      details: 'ohne Befund · 0 von 2 zitierten Belegen nachgelesen',
      marks: [
        { output_id: 'chat', quote: 'Der Bonus beträgt 16 Prozent [W1].', state: 'insufficient',
          reason: 'finding', note: 'Nicht ausreichend belegt: W1 nennt keinen Prozentsatz.' },
        { output_id: 'chat', quote: '', state: 'insufficient', reason: 'uncited', note: 'x' },
        { output_id: 'chat', quote: 'Ohne Grund.', state: 'insufficient', reason: 'uncited' },
        'kein Objekt',
      ],
    }))
    expect([run.outcome?.details, run.outcome?.marks]).toEqual([
      'ohne Befund · 0 von 2 zitierten Belegen nachgelesen',
      [{
        outputId: 'chat', quote: 'Der Bonus beträgt 16 Prozent [W1].', state: 'insufficient',
        note: 'Nicht ausreichend belegt: W1 nennt keinen Prozentsatz.',
      }],
    ])
  })

  it('reads a record without details or marks as having none', () => {
    let run = agentRunFromSummary(summary())
    run = applyRunEnvelope(run, record(1, {}))
    expect([run.outcome?.details, run.outcome?.marks]).toEqual([undefined, []])
  })

  it("keeps a delegated mission's projected record on its child", () => {
    let run = agentRunFromSummary(summary())
    const child = (sequence: number, data: Record<string, unknown>) =>
      event(sequence, 'inqtrix.agent.child.progress', {
        child_run_id: 'run_child_1', task_id: 'call_1', run_status: 'running', ...data,
      })
    run = applyRunEnvelope(run, child(1, { event_type: 'inqtrix.agent.outcome', final: 'completed', review: 'completed', applied: 2, summary: 'Geprüft · 2 Befunde überarbeitet, nicht nachgeprüft' }))
    run = applyRunEnvelope(run, child(2, { event_type: 'inqtrix.agent.phase.changed', snapshot: { phase: 'done' } }))
    expect(run.children.run_child_1?.outcome).toEqual({
      final: 'completed', review: 'completed', applied: 2,
      summary: 'Geprüft · 2 Befunde überarbeitet, nicht nachgeprüft',
    })
  })
})

describe('run clock inputs', () => {
  it('records the server time of the newest event, a child\'s included', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.run.started'))
    record = applyRunEnvelope(record, event(2, 'inqtrix.agent.child.progress', {
      child_run_id: 'run_child', task_id: 'call_a', run_status: 'running',
    }))
    expect(record.lastProgressAt).toBe(1_700_000_102)
    // A replayed frame is a no-op and moves nothing back.
    expect(applyRunEnvelope(record, event(1, 'inqtrix.run.started')).lastProgressAt)
      .toBe(1_700_000_102)
  })

  it('measures the clock offset from live arrivals only, keeping the smallest', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    // History replay carries no arrival time: no offset from it.
    record = applyRunEnvelope(record, event(1, 'inqtrix.run.started'), { arrivedLive: false })
    expect(record.clockOffsetSeconds).toBeUndefined()
    // A client clock 30 s ahead; the second frame arrived faster.
    record = applyRunEnvelope(record, event(2, 'inqtrix.run.resumed'), {
      arrivedLive: true, receivedAt: 1_700_000_102 + 31.5,
    })
    record = applyRunEnvelope(record, event(3, 'inqtrix.run.resumed'), {
      arrivedLive: true, receivedAt: 1_700_000_103 + 30.2,
    })
    expect(record.clockOffsetSeconds).toBeCloseTo(30.2)
  })

  it('counts each wait for the person from the row that parks the run to the first row after it', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.run.started'))
    record = applyRunEnvelope(record, event(2, 'inqtrix.run.waiting', { status: 'waiting_for_approval' }))
    expect([record.waitingSince, record.waitedSeconds]).toEqual([1_700_000_102, undefined])
    // A row that leaves the run waiting moves nothing.
    record = applyRunEnvelope(record, event(5, 'inqtrix.agent.approval.requested', { approval_id: 'apr_1' }))
    record = applyRunEnvelope(record, event(9, 'inqtrix.run.queued', { status: 'queued' }))
    expect([record.waitingSince, record.waitedSeconds]).toEqual([undefined, 7])
    // A wait for the children is the work of the run, never the person's.
    record = applyRunEnvelope(record, event(10, 'inqtrix.run.waiting', { status: 'waiting_for_children' }))
    record = applyRunEnvelope(record, event(20, 'inqtrix.run.waiting', { status: 'waiting_for_input' }))
    record = applyRunEnvelope(record, event(23, 'inqtrix.run.cancelled', {}))
    expect([record.waitingSince, record.waitedSeconds]).toEqual([undefined, 10])
  })

  it('counts only the time a child decision blocks all remaining work', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    const child = (seq: number, id: string, status: string) => {
      record = applyRunEnvelope(record, event(seq, 'inqtrix.agent.child.progress', {
        child_run_id: id, path: [id], task_id: id, run_status: status,
      }))
    }
    record = applyRunEnvelope(record, event(1, 'inqtrix.run.started'))
    child(2, 'a', 'running')
    child(3, 'b', 'running')
    record = applyRunEnvelope(record, event(4, 'inqtrix.run.waiting', { status: 'waiting_for_children' }))
    child(5, 'a', 'waiting_for_input')
    expect(record.waitingSince).toBeUndefined()
    child(7, 'b', 'waiting_for_approval')
    expect(record.waitingSince).toBe(1_700_000_107)
    child(9, 'a', 'running')
    child(14, 'a', 'completed')
    child(17, 'b', 'queued')
    child(21, 'b', 'completed')
    expect([record.waitingSince, record.waitedSeconds]).toEqual([undefined, 5])
  })

  it('takes the own time of a live text frame and of a progress frame, never their arrival', () => {
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, event(1, 'inqtrix.run.started'))
    const frame = (type: string, data: Record<string, unknown>) => (
      { type, run_id: 'run_agent_1', segment_id: 'seg_1', attempt: 1, data } as unknown as ResearchRunEvent
    )
    record = applyRunEnvelope(record, frame('inqtrix.answer.delta', {
      message: { message_id: 'msg_1', attempt: 1 }, ordinal: 0, offset: 0, delta: 'Text', received_at: 1_700_000_140,
    }), { arrivedLive: true, receivedAt: 1_700_000_400 })
    expect(record.lastProgressAt).toBe(1_700_000_140)
    record = applyRunEnvelope(record, frame('inqtrix.operation.progress', {
      scope: 'run', scope_id: 'model_turn', seq: 1, stage: 'thinking',
      liveness: { provider_calls: 1, retries: 0, last_attempt_at: 1_700_000_150 },
    }), { arrivedLive: true, receivedAt: 1_700_000_400 })
    expect(record.lastProgressAt).toBe(1_700_000_150)
    // A frame without a time of its own, and an older one, move nothing back.
    record = applyRunEnvelope(record, frame('inqtrix.operation.progress', {
      scope: 'run', scope_id: 'model_turn', seq: 2, stage: 'thinking',
    }), { arrivedLive: true, receivedAt: 1_700_000_400 })
    record = applyRunEnvelope(record, frame('inqtrix.answer.delta', {
      message: { message_id: 'msg_1', attempt: 1 }, ordinal: 1, offset: 4, delta: ' mehr', received_at: 1_700_000_120,
    }))
    expect(record.lastProgressAt).toBe(1_700_000_150)
  })

  it('keeps the phase a child runs, as its change of a phase names it', () => {
    const child = (sequence: number, data: Record<string, unknown>) => event(sequence, 'inqtrix.agent.child.progress', {
      child_run_id: 'run_child', task_id: 'call_d', event_type: 'inqtrix.agent.phase.changed', ...data,
    })
    let record = agentRunFromSummary(summary({ mode: 'agent_kernel' }))
    record = applyRunEnvelope(record, child(1, { phase_id: 'search', state: 'active' }))
    expect(record.children.run_child?.phase).toBe('search')
    // The end of another phase leaves it; its own end clears it.
    record = applyRunEnvelope(record, child(2, { phase_id: 'plan', state: 'done' }))
    expect(record.children.run_child?.phase).toBe('search')
    record = applyRunEnvelope(record, child(3, { phase_id: 'search', state: 'done', counts: { queries: 6 } }))
    expect(record.children.run_child?.phase).toBeUndefined()
    expect(record.children.run_child?.counts).toEqual({ queries: 6 })
  })
})

describe('the answer draft', () => {
  const draft = (markdown = 'Erster Stand [W1].') => event(1, 'inqtrix.answer.draft', {
    artifact_id: 'art-answer',
    draft_id: 'drf-answer',
    markdown,
    reference_labels: ['W1'],
  })

  it('keeps the draft on the run, not as an answer artifact', () => {
    // The artifact list reconcile replaces artifact rows from the server;
    // a draft held there would be discarded before the review ends.
    const record = applyRunEnvelope(agentRunFromSummary(summary()), draft())
    expect([record.answerDraft, record.artifactOrder]).toEqual([
      {
        artifactId: 'art-answer',
        createdAt: 1_700_000_101,
        draftId: 'drf-answer',
        markdown: 'Erster Stand [W1].',
        referenceLabels: ['W1'],
      },
      [],
    ])
  })

  it('keeps the draft while the reviewed answer starts and is ready', () => {
    let record = applyRunEnvelope(agentRunFromSummary(summary()), draft())
    record = applyRunEnvelope(record, event(2, 'inqtrix.answer.started', {
      artifact_id: 'art-answer', publication_id: 'pub-answer', status: 'writing',
    }))
    record = applyRunEnvelope(record, event(3, 'inqtrix.answer.ready', {
      artifact_id: 'art-answer', publication_id: 'pub-answer', bytes: 28, status: 'ready',
    }))
    expect([
      record.answerDraft?.markdown,
      record.artifacts['art-answer']?.status,
    ]).toEqual(['Erster Stand [W1].', 'ready'])
  })

  it('takes a repeated draft of the run as the newer one', () => {
    let record = applyRunEnvelope(agentRunFromSummary(summary()), draft())
    record = applyRunEnvelope(record, { ...draft('Neuer Stand [W1].'), sequence: 2 })
    expect(record.answerDraft?.markdown).toBe('Neuer Stand [W1].')
  })

  it('ignores a draft without its text', () => {
    const record = applyRunEnvelope(agentRunFromSummary(summary()), draft(''))
    expect(record.answerDraft).toBeUndefined()
  })

  it('reads a draft of the second version from the revision it names, and one of the first from its event', () => {
    // The second version carries no text: the draft is a revision of the
    // answer artifact, and the run hook reads that revision.
    const second = {
      ...event(1, 'inqtrix.answer.draft', {
        artifact_id: 'art-answer', draft_id: 'drf-answer', revision: 1, reference_labels: ['W1'],
      }),
      schema_version: 2,
    }
    let record = applyRunEnvelope(agentRunFromSummary(summary()), second)
    expect([record.answerDraft, draftRevisionToRead(record)]).toEqual([undefined, {
      artifactId: 'art-answer', createdAt: 1_700_000_101, draftId: 'drf-answer', referenceLabels: ['W1'], revision: 1,
    }])
    record = withAnswerDraftText(record, 1, 'Erster Stand [W1].')
    expect([record.answerDraft, draftRevisionToRead(record)]).toEqual([{
      artifactId: 'art-answer', createdAt: 1_700_000_101, draftId: 'drf-answer',
      markdown: 'Erster Stand [W1].', referenceLabels: ['W1'], revision: 1,
    }, undefined])
    // A text read for an older revision than the run now names stays out.
    expect(withAnswerDraftText(record, 0, 'Älter.').answerDraft?.markdown).toBe('Erster Stand [W1].')
    // A stored run of the first version keeps its text in the event.
    expect(applyRunEnvelope(agentRunFromSummary(summary()), draft()).answerDraft?.markdown)
      .toBe('Erster Stand [W1].')
  })
})

describe('a stored run of the retired types', () => {
  // The catalog the server publishes keeps every retired type, with how a
  // stored row of it shows.
  beforeEach(() => registerEventCatalog(PUBLISHED_EVENT_CATALOG))
  afterEach(() => {
    registerEventCatalog(undefined)
    vi.restoreAllMocks()
  })

  it('replays its activity rows, its research nodes, its snapshots and its mission rows, none of them unknown', () => {
    const stored = [
      event(1, 'inqtrix.run.snapshot', { snapshot: { current_node: 'agent_kernel', phase: 'execution' } }),
      event(2, 'inqtrix.agent.activity', {
        activity_id: 'model-turn', kind: 'working', scope: 'run', phase: 'execution',
        operation: 'agent.model.turn', status: 'started',
      }),
      event(3, 'inqtrix.agent.activity', {
        activity_id: 'model-turn', kind: 'working', scope: 'run', phase: 'execution',
        operation: 'agent.model.turn', status: 'completed',
      }),
      event(4, 'inqtrix.agent.activity', {
        kind: 'deep_review_waived', scope: 'run', phase: 'execution', verify: 'labels',
        label: 'Verifikation: in der Stufe „schnell“ nicht vorgesehen', detail: '',
      }),
      event(5, 'inqtrix.agent.activity', {
        kind: 'memory_unavailable', label: 'Memory nicht verfügbar',
        detail: 'Memory-Kandidaten konnten nicht erzeugt werden.',
      }),
      event(6, 'inqtrix.node.started', { node: 'plan', snapshot: { current_node: 'plan' } }),
      event(7, 'inqtrix.node.finished', { node: 'plan', snapshot: { current_node: 'plan' } }),
      event(8, 'inqtrix.node.failed', { node: 'search', snapshot: { current_node: 'search' } }),
      event(9, 'inqtrix.agent.plan.proposed', { plan_id: 'plan_1', version: 1 }),
      event(10, 'inqtrix.agent.task.started', { task_id: 't1', title: 'Marktlage' }),
      event(11, 'inqtrix.agent.task.finished', { task_id: 't1', status: 'completed' }),
      event(12, 'inqtrix.agent.activity', {
        kind: 'deep_review_findings', label: 'Verifikation: 1 Befund', detail: '',
        findings: [{ quote: 'Der Markt wuchs um 12 %.', finding: 'Ohne Beleg.', target: 'chat' }],
      }),
    ]
    vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    const record = stored.reduce((current, item) => applyRunEnvelope(current, item), agentRunFromSummary(summary()))

    expect([record.unknownEvents, record.lastSequence]).toEqual([undefined, 12])
    expect(console.warn).not.toHaveBeenCalled()
    // An activity row shows as the catalog presents it: its label and its
    // detail; the rows of one activity id stay one row.
    expect(record.stepLog.map((entry) => [entry.kind, entry.labelKey ?? '', entry.detail ?? ''])).toEqual([
      ['presented', 'agent.timeline.storedActivity', ''],
      ['presented', 'agent.timeline.storedActivity', 'Verifikation: in der Stufe „schnell“ nicht vorgesehen'],
      [
        'presented', 'agent.timeline.storedActivity',
        'Memory nicht verfügbar · Memory-Kandidaten konnten nicht erzeugt werden.',
      ],
      ['plan', '', ''],
      ['task_started', '', ''],
      ['task_finished', '', ''],
      // A stored review's findings row shows its label; the passages it
      // quoted stay out of the row.
      ['presented', 'agent.timeline.storedActivity', 'Verifikation: 1 Befund'],
    ])
    expect(JSON.stringify(record.stepLog)).not.toContain('Der Markt wuchs um 12 %.')
    // The snapshot a research node's row carried is the run's, as of any type.
    expect(record.snapshot?.current_node).toBe('search')
  })
})

describe('the version of a narration row', () => {
  it('reads a row of the first version as its prose, also where it names a template', () => {
    const record = applyRunEnvelope(agentRunFromSummary(summary()), event(1, 'inqtrix.agent.narration', {
      narration_id: 'n-1', kind: 'finding', text: 'Der Bericht ist fertig.', template_key: 'kernel_review_finished',
    }))
    expect(record.stepLog[0]).toMatchObject({ text: 'Der Bericht ist fertig.', templateKey: undefined })
  })

  it('reads a runtime row of the second version as its template only, and a model row as its prose', () => {
    const second = (sequence: number, data: Record<string, unknown>) => ({
      ...event(sequence, 'inqtrix.agent.narration', data), schema_version: 2,
    })
    let record = applyRunEnvelope(agentRunFromSummary(summary()), second(1, {
      narration_id: 'kernel_deep_review', kind: 'finding', text: 'Nicht von hier.', template_key: 'kernel_review_finished',
      params: {}, language: 'de',
    }))
    record = applyRunEnvelope(record, second(2, {
      narration_id: 'n-intent', kind: 'intent', text: 'Ich suche zuerst die Fristen.', language: 'de',
    }))
    expect(record.stepLog.map((entry) => [entry.text, entry.templateKey])).toEqual([
      [undefined, 'kernel_review_finished'],
      ['Ich suche zuerst die Fristen.', undefined],
    ])
  })
})


it('keeps the last account through a workflow snapshot and separates child spending', () => {
  const meter = (used: number) => ({ meters: { model_calls: { limit: 10, committed: used } }, cost_known: false })
  let record = agentRunFromSummary(summary())
  record = applyRunEnvelope(record, event(1, 'inqtrix.budget.updated', meter(4)))
  record = applyRunEnvelope(record, event(2, 'inqtrix.run.snapshot', { snapshot: { phase: 'write' } }))
  record = applyRunEnvelope(record, event(3, 'inqtrix.agent.child.progress', {
    child_run_id: 'kid', task_id: 'task', event_type: 'inqtrix.budget.updated', ...meter(2),
  }))
  expect(record.snapshot?.budget).toMatchObject(meter(4))
  expect(record.children.kid.snapshot?.budget).toMatchObject(meter(2))
  expect(record.stepLog).toHaveLength(0)
})
