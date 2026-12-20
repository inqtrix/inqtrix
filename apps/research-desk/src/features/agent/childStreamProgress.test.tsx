import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { renderToStaticMarkup } from 'react-dom/server'

import { createEmptyProjectState } from '@/features/project/seedProject'
import { researchDeskReducer } from '@/features/researchDesk/state'
import { deliveredOn } from '@/features/researchRuns/runEventChannel'
import type { ResearchRunEvent, ResearchRunSummary } from '@/features/researchRuns/types'
import { translations } from '@/i18n/translations'

import { PUBLISHED_WORKFLOWS } from './eventCatalog.fixture'
import type { AgentRunRecord } from './model'
import { registerWorkflowPhases } from './presentation/phaseChecklist'
import { MODEL_TURN_SCOPE_ID, progressKey, runScopeProgress } from './progress'
import { DelegatedChildRows, type AgentTimelineActions } from './timeline/AgentTimeline'

const t = translations.de
const ROOT = 'run_root'
const CHILD = 'run_child'
const GRANDCHILD = 'run_grandchild'

const root = {
  access: { mode: 'owner' }, run_id: ROOT, status: 'waiting_for_children', queue_position: null,
  question: 'Prüfe die Antwort.', stack: 'default', mode: 'agent_kernel', kind: 'agent', agent_overrides: {},
  created_at: 1_700_000_000, started_at: 1_700_000_001, finished_at: null, elapsed_seconds: null,
  snapshot: {}, error: null, events_url: `/v1/runs/${ROOT}/events`,
} as ResearchRunSummary

/** A stored row of the root's own log. */
function row(sequence: number, type: string, data: Record<string, unknown>): ResearchRunEvent {
  return { type, run_id: ROOT, sequence, created_at: 1_700_000_100 + sequence, segment_id: 'seg_root', attempt: 1, data }
}

/** A frame of *runId* as the root's stream brings it: the run it comes from and its parent, no sequence. */
function frame(runId: string, parentRunId: string | null, data: Record<string, unknown>): ResearchRunEvent {
  return deliveredOn(ROOT, {
    type: 'inqtrix.operation.progress',
    run_id: runId,
    parent_run_id: parentRunId,
    segment_id: `seg_${runId}`,
    attempt: 1,
    data,
  } as unknown as ResearchRunEvent)
}

function applied(...events: ResearchRunEvent[]): AgentRunRecord {
  let state = researchDeskReducer(createEmptyProjectState(), { summary: root, type: 'upsertAgentRunSummary' })
  for (const event of events) state = researchDeskReducer(state, { event, type: 'appendApiRunEvent' })
  return state.agentRuns[ROOT]
}

beforeEach(() => registerWorkflowPhases(PUBLISHED_WORKFLOWS))
afterEach(() => registerWorkflowPhases(undefined))

describe('the progress of a child in its root', () => {
  const started = [
    row(1, 'inqtrix.agent.tool.started', { tool: 'review_role', invocation_id: 'role-review', args_preview: '' }),
    row(2, 'inqtrix.agent.child.progress', {
      task_id: 'role-review', child_run_id: CHILD, path: [CHILD], depth: 1, parent_invocation_id: 'role-review',
      run_status: 'running', event_type: 'inqtrix.run.started',
    }),
  ]
  const ownTurn = frame(ROOT, null, { scope: 'run', scope_id: MODEL_TURN_SCOPE_ID, seq: 1, stage: 'thinking' })
  const childTurn = frame(CHILD, ROOT, {
    scope: 'run', scope_id: MODEL_TURN_SCOPE_ID, seq: 1, stage: 'compacting',
    liveness: { provider_calls: 3, retries: 0, last_attempt_at: 1_700_000_300 },
  })
  const grandchildPhase = frame(GRANDCHILD, CHILD, { scope: 'phase', scope_id: 'read_evidence', seq: 1, done: 2, total: 5 })

  it('reaches the root, whose stream brought it, from a child and from a grandchild', () => {
    const record = applied(...started, ownTurn, childTurn, grandchildPhase)

    expect(Object.keys(record.progress ?? {}).sort()).toEqual([
      progressKey(CHILD, 'run', MODEL_TURN_SCOPE_ID),
      progressKey(ROOT, 'run', MODEL_TURN_SCOPE_ID),
      progressKey(GRANDCHILD, 'phase', 'read_evidence'),
    ].sort())
    // The root keeps its own model turn: the child's turn has a place of its own.
    expect(runScopeProgress(record, MODEL_TURN_SCOPE_ID)?.frame.stage).toBe('thinking')
  })

  it("shows on the child's row the counter of a phase below it and the child's liveness", () => {
    const record = applied(...started, ownTurn, childTurn, grandchildPhase)
    const html = renderToStaticMarkup(
      <DelegatedChildRows
        actions={{} as AgentTimelineActions}
        delegated={[record.children[CHILD]]}
        locale="de"
        run={record}
        t={t}
      />,
    )

    expect(html).toContain('Liest Belege · 2/5')
    expect(html).toContain('3 Anfragen')
  })
})
