import { describe, expect, it } from 'vitest'

import { applyRunEnvelope } from './events'
import { agentRunFromSummary, mergeAgentRunSummary } from './model'
import type { ResearchRunEvent, ResearchRunSummary } from '@/features/researchRuns/types'

function summary(overrides: Partial<ResearchRunSummary> = {}): ResearchRunSummary {
  return {
    access: { mode: 'owner' },
    run_id: 'run_agent_1',
    status: 'waiting_for_approval',
    queue_position: null,
    question: 'Erstelle eine Marktanalyse.',
    stack: 'default',
    mode: 'agent_kernel',
    kind: 'agent',
    agent_overrides: { autonomy: 'balanced' },
    created_at: 1_700_000_000,
    started_at: 1_700_000_001,
    finished_at: null,
    elapsed_seconds: null,
    snapshot: { current_node: 'agent_kernel', last_message: '' },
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

describe('a summary never regresses a run the stream has moved past', () => {
  // The decision endpoints answer with a summary read INSIDE the
  // transaction that re-queues the run, so it says `queued` while the
  // worker has already picked the run up. The resumed row follows within
  // milliseconds, while the next lifecycle event can be minutes away — so
  // the regression is not a flicker, it is the whole wait.
  function resumedRun() {
    let run = agentRunFromSummary(summary())
    run = applyRunEnvelope(run, event(15, 'inqtrix.run.queued', {
      queue_position: 1,
      resumed: true,
      status: 'queued',
    }))
    return applyRunEnvelope(run, event(17, 'inqtrix.run.resumed', { status: 'running' }))
  }

  it('keeps the streamed status when the summary is behind', () => {
    const run = resumedRun()
    expect(run.status).toBe('running')

    const merged = mergeAgentRunSummary(run, summary({
      last_event_sequence: 15,
      queue_position: 1,
      status: 'queued',
    }))

    expect(merged.status).toBe('running')
    expect(merged.queuePosition).toBeNull()
  })

  it('uses the completed interval even if a running summary arrives before or after the last row', () => {
    const running = summary({ status: 'running', last_event_sequence: 4, elapsed_seconds: 0.1 })
    const last = event(8, 'inqtrix.run.completed')
    const fromStart = applyRunEnvelope(agentRunFromSummary(running), last)
    const fromStream = applyRunEnvelope(agentRunFromSummary(summary()), last)
    const delayed = mergeAgentRunSummary(fromStream, running)
    expect([fromStart.elapsedSeconds, delayed.elapsedSeconds]).toEqual([107, 107])
    const final = mergeAgentRunSummary(delayed, summary({
      last_event_sequence: 8, status: 'completed', elapsed_seconds: 106.75, finished_at: 1_700_000_107.75,
    }))
    expect(final.elapsedSeconds).toBe(106.75)
  })

  it('takes the summary when it is AHEAD of the stream', () => {
    // The polling fallback and a reload both deliver the truth this way;
    // the guard must not turn a live record deaf to it.
    const merged = mergeAgentRunSummary(resumedRun(), summary({
      finished_at: 1_700_000_400,
      last_event_sequence: 42,
      status: 'completed',
    }))

    expect(merged.status).toBe('completed')
  })

  it('takes a summary from a server that sends no position', () => {
    // Older servers omit the key; without a position there is nothing to
    // compare, and the summary is the only source.
    const merged = mergeAgentRunSummary(resumedRun(), summary({ status: 'completed' }))

    expect(merged.status).toBe('completed')
  })

  it('still merges what the event stream does not carry', () => {
    const merged = mergeAgentRunSummary(resumedRun(), summary({
      last_event_sequence: 15,
      session_id: 'ses_1',
      status: 'queued',
    }))

    expect(merged.sessionId).toBe('ses_1')
    expect(merged.status).toBe('running')
  })
})

describe('a listed summary keeps the execution part the record holds', () => {
  // The run list carries the snapshot without its execution part: the
  // stream, the replay and the single-run read bring it.
  const execution = { effective_mode: 'agent_kernel', model: 'listed-model' }

  it('takes the list snapshot and keeps the execution part beside it', () => {
    const run = applyRunEnvelope(
      agentRunFromSummary(summary({ status: 'running' })),
      event(20, 'inqtrix.run.snapshot', {
        snapshot: { current_node: 'agent_kernel', last_message: 'sucht', execution },
      }),
    )

    const merged = mergeAgentRunSummary(run, summary({
      last_event_sequence: 42,
      snapshot: { current_node: 'agent_kernel', last_message: 'fertig' },
      status: 'completed',
    }))

    expect(merged.status).toBe('completed')
    expect(merged.snapshot?.last_message).toBe('fertig')
    expect(merged.snapshot?.execution).toEqual(execution)
  })

  it('takes the execution part a summary brings itself', () => {
    const run = agentRunFromSummary(summary({
      snapshot: { current_node: 'agent_kernel', last_message: '', execution },
      status: 'running',
    }))

    const merged = mergeAgentRunSummary(run, summary({
      snapshot: { current_node: 'agent_kernel', last_message: '', execution: { ...execution, model: 'other-model' } },
      status: 'running',
    }))

    expect(merged.snapshot?.execution?.model).toBe('other-model')
  })
})

describe('the checklist stops claiming a step is running when the run ends', () => {
  // `write_todos` costs the model a turn, and the last entry is the one
  // it finishes BY answering — there is no turn left after that to tick
  // it. Otherwise a completed run's box reads "2/3 erledigt" with a live
  // dot beside a step that is over.
  function runWithOpenTodo() {
    return applyRunEnvelope(
      agentRunFromSummary(summary({ status: 'running' })),
      event(80, 'inqtrix.agent.todo.updated', {
        todos: [
          { content: 'Evidenz auswerten', status: 'completed' },
          { content: 'Ergebnisse strukturieren', status: 'completed' },
          { content: 'Einschaetzung geben', status: 'in_progress' },
        ],
      }),
    )
  }

  it('ticks the entry the model was on when the run completed', () => {
    const done = applyRunEnvelope(
      runWithOpenTodo(),
      event(90, 'inqtrix.run.completed', {}),
    )

    expect(done.todos?.map((todo) => todo.status))
      .toEqual(['completed', 'completed', 'completed'])
  })

  it('leaves a cancelled run saying where it stopped', () => {
    const stopped = applyRunEnvelope(
      runWithOpenTodo(),
      event(90, 'inqtrix.run.cancelled', {}),
    )

    expect(stopped.todos?.[2]?.status).toBe('in_progress')
  })

  // The planner's texts tell the model that its answer finishes the last
  // step; the step its last working call started is ticked by nobody.
  function planned(statuses: string[], rows: { todoIndex: number; status: string }[] = []) {
    let run = applyRunEnvelope(
      agentRunFromSummary(summary({ status: 'running' })),
      event(80, 'inqtrix.agent.todo.updated', {
        todos: statuses.map((status, index) => ({ content: `Punkt ${index + 1}`, status })),
      }),
    )
    rows.forEach((row, index) => {
      const call = { tool: 'search_project_knowledge', tool_call_id: `call_${index}` }
      run = applyRunEnvelope(run, event(81 + 2 * index, 'inqtrix.agent.tool.started', { ...call, todo_index: row.todoIndex }))
      run = applyRunEnvelope(run, event(82 + 2 * index, 'inqtrix.agent.tool.finished', { ...call, status: row.status }))
    })
    return applyRunEnvelope(run, event(90, 'inqtrix.run.completed', {}))
  }

  it('lets the answer finish the last step, never a step in between the model had not started', () => {
    expect(planned(['in_progress', 'pending', 'pending']).todos?.map((todo) => todo.status))
      .toEqual(['in_progress', 'pending', 'completed'])
  })

  it('ticks the step in progress once the tool rows that served it completed', () => {
    const done = planned(['completed', 'in_progress', 'pending'], [{ todoIndex: 1, status: 'success' }])

    expect(done.todos?.map((todo) => todo.status)).toEqual(['completed', 'completed', 'completed'])
  })

  it('keeps a step in progress open when one of its tool rows failed', () => {
    const done = planned(
      ['in_progress', 'pending'],
      [{ todoIndex: 0, status: 'success' }, { todoIndex: 0, status: 'error' }],
    )

    expect(done.todos?.map((todo) => todo.status)).toEqual(['in_progress', 'completed'])
  })
})
