import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { DEMO_OPERATION_DESCRIPTORS } from './demoOperationDescriptors'
import { registerOperationDescriptors } from './presentation/operationDescriptors'

import { translations } from '../../i18n/translations'
import { activityStepDisplayText } from './activityPresentation'
import { childProgressLine } from './childProgress'
import type { AgentStepEntry } from './model'
import { MODEL_TURN_SCOPE_ID } from './progress'
import { PUBLISHED_WORKFLOWS } from './eventCatalog.fixture'
import { registerWorkflowPhases } from './presentation/phaseChecklist'
import { runHeadline } from './runHeadline'

const t = translations.de

type HeadlineInput = Parameters<typeof runHeadline>[0]

function run(overrides: Partial<HeadlineInput> = {}): HeadlineInput {
  return {
    activity: undefined,
    artifactOrder: [],
    artifacts: {},
    children: {},
    mode: 'agent_kernel',
    phase: 'execution',
    queuePosition: null,
    status: 'running',
    stepLog: [],
    ...overrides,
  } as HeadlineInput
}

function step(seq: number, entry: Partial<AgentStepEntry>): AgentStepEntry {
  return { at: 1_700_000_000 + seq, seq, kind: 'activity', ...entry } as AgentStepEntry
}


beforeEach(() => registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS))
afterEach(() => {
  registerOperationDescriptors([])
  registerWorkflowPhases(undefined)
})

describe('runHeadline', () => {
  it('names a running delegation by its subtask at work, never by its row or the child line under it', () => {
    // The regressions: the head showed the child's line, and the same line
    // stood under the delegation row; then it named the delegation's tool,
    // and the delegation stood twice, in the head and as its row.
    const delegation = step(1, {
      activityKey: 'tool:call_d',
      activityKind: 'searching',
      activityOperationCode: 'run_web_research',
      detail: 'Omnibus-Stand prüfen',
      status: 'running',
    })
    const child = {
      childRunId: 'run_child',
      parentInvocationId: 'call_d',
      path: ['run_child'],
      runStatus: 'running',
      snapshot: { current_node: 'search', total_queries: 6 },
      taskId: 'call_d',
    }
    const headline = runHeadline(
      run({ children: { run_child: child }, status: 'waiting_for_children', stepLog: [delegation] }),
      t,
    )
    expect(headline).toBe('Teilauftrag arbeitet')
    expect(headline).not.toBe(t.agent.tools.webResearch)
    expect(headline).not.toBe(childProgressLine(child, t, 'de'))
    expect(headline).not.toBe(activityStepDisplayText(delegation, t))
    // Before its child starts, the row is the tool's call like any other.
    expect(runHeadline(run({ stepLog: [delegation] }), t)).toBe(t.agent.tools.webResearch)
  })

  it('names the answer while its text flows, though the model turn says it thinks', () => {
    const thinking = {
      [`run_head|run|${MODEL_TURN_SCOPE_ID}`]: {
        runId: 'run_head', scope: 'run', scopeId: MODEL_TURN_SCOPE_ID, epoch: 'seg_1|1', seq: 3, open: true,
        frame: { stage: 'thinking', facts: {}, latest: [] },
      },
    }
    const message = { messageId: 'msg_1', attempt: 1, nextOrdinal: 2, bytes: 20, text: 'Die Antwort entsteht' }
    const writing = run({ liveAnswer: { message }, progress: thinking, runId: 'run_head' })
    expect(runHeadline(writing, t)).toBe('Schreibt die Antwort')
    expect(runHeadline(writing, translations.en)).toBe('Writing the answer')
    const after = (outcome: 'answer' | 'tool_call') => run({
      ...writing, liveAnswer: { message: { ...message, outcome } },
    })
    expect(runHeadline(after('answer'), t)).toBe('Schreibt die Antwort')
    expect(runHeadline(after('tool_call'), t)).toBe('Denkt nach')
    registerWorkflowPhases(PUBLISHED_WORKFLOWS)
    expect(runHeadline({ ...after('answer'), phases: [{ phase_id: 'review', state: 'active' }] }, t))
      .toBe('Prüft die Antwort')
  })

  it('shows the active review before its narration arrives', () => {
    registerWorkflowPhases(PUBLISHED_WORKFLOWS)
    const review = { phase_id: 'review', state: 'active' as const, openedSeq: 4 }
    expect(runHeadline(run({ phases: [review] }), t)).toBe('Prüft die Antwort')
    expect(runHeadline(run({ phases: [{ ...review, state: 'done' }] }), t)).toBe(t.agent.activity.execution)
  })

  it('keeps the answer ahead of a lagging source phase and respects review and revision', () => {
    registerWorkflowPhases(PUBLISHED_WORKFLOWS)
    const message = { messageId: 'last', attempt: 1, bytes: 4, nextOrdinal: 1, text: 'Text', outcome: 'answer' as const }
    const last = run({ liveAnswer: { message }, phases: [{ phase_id: 'research', state: 'active' }] })
    expect(runHeadline(last, t)).toBe(t.agent.activity.writingAnswer)
    const review = { phase_id: 'review', state: 'done' as const }
    const draft = { artifactId: 'a', createdAt: 1, draftId: 'd', markdown: 'Text', referenceLabels: [] }
    const closing = run({ ...last, answerDraft: draft, phases: [review] })
    expect(runHeadline(closing, t)).toBe(t.agent.activity.reviewing)
    expect(runHeadline({ ...closing, phases: [review, { phase_id: 'revise', state: 'active' }] }, t))
      .toBe(t.agent.phases.revise.running)
    expect(runHeadline({ ...closing, status: 'waiting_for_input' }, t)).toBe(t.agent.activity.waitingInput)
    expect(runHeadline({ ...closing, phases: [{ ...review, state: 'failed' }] }, t))
      .not.toBe(t.agent.activity.reviewing)
  })

  it('names the human wait when every active child is parked on a decision', () => {
    const child = { childRunId: 'delegated', taskId: 'task', runStatus: 'waiting_for_approval' }
    expect(runHeadline(run({ status: 'waiting_for_children', children: { delegated: child } }), t))
      .toBe('Wartet auf deine Freigabe')
    const parent = { childRunId: 'parent', taskId: 'branch', runStatus: 'waiting_for_children' }
    const grandchild = { ...child, path: ['parent', 'delegated'], runStatus: 'waiting_for_input' }
    expect(runHeadline(run({ status: 'waiting_for_children', children: { parent, delegated: grandchild } }), t))
      .toBe(t.agent.activity.waitingInput)
    const working = { childRunId: 'other', taskId: 'work', runStatus: 'running' }
    expect(runHeadline(run({ status: 'waiting_for_children', children: { delegated: child, other: working } }), t))
      .toBe('Teilauftrag arbeitet')
  })

  it('says a subtask works when no row of the parent is open', () => {
    expect(runHeadline(run({ status: 'waiting_for_children' }), t)).toBe('Teilauftrag arbeitet')
  })

  it('names the review while its narration line is still being written', () => {
    const review = step(2, {
      kind: 'narration',
      narrationId: 'kernel_deep_review',
      open: true,
      text: 'Verifikations-Durchlauf: Prüfung läuft.',
    })
    expect(runHeadline(run({ stepLog: [review] }), t)).toBe('Prüft die Antwort')
    // Settled: the review no longer runs.
    expect(runHeadline(run({ stepLog: [{ ...review, open: undefined }] }), t)).not.toBe(
      'Prüft die Antwort',
    )
  })

  it('names the answer while it is being written', () => {
    const headline = runHeadline(
      run({
        artifactOrder: ['answer_1'],
        artifacts: { answer_1: { kind: 'answer', status: 'writing' } } as unknown as HeadlineInput['artifacts'],
      }),
      t,
    )
    expect(headline).toBe('Schreibt die Antwort')
  })

  it('names evidence reads without their count', () => {
    const read = step(3, {
      activityOperationCode: 'read_evidence',
      status: 'running',
    })
    expect(runHeadline(run({ stepLog: [read] }), t)).toBe(t.agent.activityOperations.evidenceRead)
  })

  it('names a search by its operation, not by its query', () => {
    const search = step(4, {
      activityKind: 'searching',
      activityOperationCode: 'web_instant',
      detail: 'EU AI Act Artikel 50 Fristen',
      status: 'running',
    })
    const headline = runHeadline(run({ stepLog: [search] }), t)
    expect(headline).toBe(t.agent.tools.webInstant)
    expect(headline).not.toContain('Artikel 50')
  })

  it('names an open model turn by the stage of its progress', () => {
    // The head says what the run does from the run's progress of the model
    // turn; no stored row says whether a turn runs.
    const turn = (stage: string) => ({
      [`run_head|run|${MODEL_TURN_SCOPE_ID}`]: {
        runId: 'run_head', scope: 'run', scopeId: MODEL_TURN_SCOPE_ID, epoch: 'seg_1|1', seq: 1, open: true,
        frame: { stage, facts: {}, latest: [] },
      },
    })
    const thinking = runHeadline(run({ progress: turn('thinking'), runId: 'run_head' }), t)
    const last = { messageId: 'finished', attempt: 1, bytes: 4, nextOrdinal: 1, text: 'Text', outcome: 'answer' as const }
    expect(runHeadline(run({ progress: turn('compacting'), runId: 'run_head', liveAnswer: { message: last } }), t))
      .toBe('Verdichtet den Verlauf')
    expect(thinking).toBe('Denkt nach')
    expect(runHeadline(run({ progress: turn('compacting'), runId: 'run_head' }), t)).toBe('Verdichtet den Verlauf')
    expect(runHeadline(run({ progress: turn('thinking'), runId: 'run_head' }), translations.en)).toBe('Thinking')
    // Without its progress there is no running turn.
    expect(runHeadline(run({ runId: 'run_head' }), t)).toBe(t.agent.activity.execution)
    // Nor does the turn of a child under the same scope.
    const child = { 'run_child|run|model_turn': { ...turn('thinking')[`run_head|run|${MODEL_TURN_SCOPE_ID}`], runId: 'run_child' } }
    expect(runHeadline(run({ progress: child, runId: 'run_head' }), t)).toBe(t.agent.activity.execution)
  })

  it('names a turn that writes a document by its stage, never by the tool', () => {
    // The stage comes from the first part of the call; the frame names no tool.
    const writing = {
      [`run_head|run|${MODEL_TURN_SCOPE_ID}`]: {
        runId: 'run_head', scope: 'run', scopeId: MODEL_TURN_SCOPE_ID, epoch: 'seg_1|1', seq: 2, open: true,
        frame: { stage: 'writing_document', facts: {}, latest: [] },
      },
    }
    expect(runHeadline(run({ progress: writing, runId: 'run_head' }), t)).toBe('Schreibt das Dokument')
    expect(runHeadline(run({ progress: writing, runId: 'run_head' }), translations.en)).toBe('Writing the document')
  })

  it('names the answer while a done run still publishes it', () => {
    // `done` comes before the answer's publication: the run is not
    // finished, so neither the phase fallback nor "Abgeschlossen" is true.
    expect(runHeadline(run({ phase: 'done' }), t)).toBe(t.agent.activity.writingAnswer)
  })

  it('names waits as waits', () => {
    expect(runHeadline(run({ status: 'waiting_for_approval' }), t)).toBe('Wartet auf deine Freigabe')
    expect(runHeadline(run({ status: 'waiting_for_input' }), t)).toBe('Wartet auf deine Antwort')
    expect(runHeadline(run({ status: 'queued' }), t)).toBe(t.agent.activity.starting)
  })

  it('speaks English for an English desk', () => {
    expect(runHeadline(run({ status: 'waiting_for_children' }), translations.en)).toBe('Subtask at work')
  })
})
