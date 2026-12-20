import { describe, expect, it } from 'vitest'

import type { ResearchRunEvent, ResearchRunSummary } from '@/features/researchRuns/types'

import { applyRunEnvelope } from './events'
import { joinStepLog, readHiddenSteps } from './hiddenSteps'
import { agentRunFromSummary, MAX_STEP_LOG, type AgentRunRecord } from './model'

const RUN = 'run_long'

function base(): AgentRunRecord {
  return agentRunFromSummary({
    access: { mode: 'owner' }, run_id: RUN, status: 'completed', queue_position: null,
    question: 'Lange Recherche.', stack: 'default', mode: 'agent_kernel', kind: 'agent', agent_overrides: {},
    created_at: 1_700_000_000, started_at: 1_700_000_001, finished_at: 1_700_000_900, elapsed_seconds: 899,
    snapshot: { current_node: 'agent_kernel', last_message: '' }, error: null, events_url: `/v1/runs/${RUN}/events`,
  } as ResearchRunSummary)
}

const notice = (sequence: number): ResearchRunEvent => ({
  type: 'inqtrix.agent.tool_limit.reached', run_id: RUN, sequence, created_at: 1_700_000_100 + sequence,
  data: { attempted: sequence, limit: 9 },
})

const call = (sequence: number, id: string, start: boolean): ResearchRunEvent => ({
  type: start ? 'inqtrix.agent.tool.started' : 'inqtrix.agent.tool.finished',
  sequence, created_at: 1_700_000_100 + sequence, run_id: RUN, invocation_id: id,
  schema_version: 2,
  data: { tool: 'web_instant', ...(start
    ? { args_preview: 'Same query', todo_index: 2 }
    : { outcome: 'declined', result_facts: { sources: 0 } }) },
})

function bounded(events: ResearchRunEvent[], stepLogLimit: number): AgentRunRecord {
  return events.reduce<AgentRunRecord>((run, event) =>
    applyRunEnvelope(run, event, { arrivedLive: false, stepLogLimit }), { ...base(), status: 'running' })
}

describe('the steps the bound of the log hid', () => {
  it('reconnects only matching invocation ids across a page boundary without mutating either page', async () => {
    const events = [call(1, 'a', true), call(2, 'b', true), notice(3), notice(4), notice(5), call(6, 'b', false), call(7, 'a', false)]
    const record = bounded(events, 3)
    const reads: number[] = []
    const older = await readHiddenSteps(record, async (after) => {
      reads.push(after)
      return { data: events.slice(after, after + 2), has_more: after < 4 }
    })
    const merged = joinStepLog(older, record.stepLog, record.status)
    expect(merged).toMatchObject([
      { seq: 1, invocationId: 'a', finishedSeq: 7, status: 'declined', detail: 'Same query', todoIndex: 2,
        startedAt: 1_700_000_101, at: 1_700_000_107, facts: { sources: 0 } },
      { seq: 2, invocationId: 'b', finishedSeq: 6, status: 'declined', startedAt: 1_700_000_102 },
      { seq: 3, kind: 'notice' }, { seq: 4, kind: 'notice' }, { seq: 5, kind: 'notice' },
    ])
    expect(older.slice(0, 2).map((step) => step.status)).toEqual(['running', 'running'])
    expect(record.stepLog.map((step) => step.seq)).toEqual([5, 6, 7])
    // The second page ends immediately before the retained window. Both results are already there.
    expect(reads).toEqual([0, 2])
  })

  it('recovers a displaced end but never replays a retained result twice', async () => {
    const events = [
      call(1, 'b', true), notice(2), call(3, 'a', true), notice(4), notice(5),
      call(6, 'b', false), call(7, 'a', false), notice(8),
    ]
    const run = bounded(events, 4)
    expect(run.stepLog.map((row) => row.seq)).toEqual([4, 5, 6, 8])
    const reads: number[] = []
    const older = await readHiddenSteps(run, async (after) => {
      reads.push(after)
      return { data: events.slice(after, after === 0 ? 6 : after + 1), has_more: after < 7 }
    })
    expect(reads).toEqual([0, 6])
    expect(joinStepLog(older, run.stepLog, run.status)).toMatchObject([
      { seq: 1, finishedSeq: 6, status: 'declined', invocationId: 'b' },
      { seq: 2 }, { seq: 3, finishedSeq: 7, status: 'declined', invocationId: 'a' },
      { seq: 4 }, { seq: 5 }, { seq: 8 },
    ])
  })

  it('stops at the snapshot even when the response contains newer events', async () => {
    const events = [call(1, 'a', true), notice(2), notice(3), call(4, 'a', false)]
    const run = bounded(events.slice(0, 3), 2)
    const older = await readHiddenSteps(run, async () => ({ data: events }))
    expect(older).toMatchObject([{ seq: 1, status: 'running' }])
    const stopped = applyRunEnvelope(run, { ...notice(4), type: 'inqtrix.run.cancelled' })
    const joined = joinStepLog(older, stopped.stepLog, stopped.status)
    expect(joined[0].status).toBe('cancelled')
    expect(joined[0].finishedSeq).toBeUndefined()
    expect(older[0].status).toBe('running')
  })

  it('needs no following page when the hidden prefix ends exactly at the page boundary', async () => {
    const events = [notice(1), notice(2), notice(3), notice(4)]
    const older = await readHiddenSteps(bounded(events, 2), async (after) => {
      if (after) throw new Error('Already visible')
      return { data: events.slice(0, 2), has_more: true }
    })
    expect(older.map((step) => step.seq)).toEqual([1, 2])
  })

  it('surfaces a page failure while reading a missing end', async () => {
    const events = [call(1, 'a', true), notice(2), call(3, 'a', false), notice(4)]
    const run = bounded(events, 2)
    await expect(readHiddenSteps(run, async (after) => {
      if (after) throw new Error('Page unavailable')
      return { data: events.slice(0, 2), has_more: true }
    })).rejects.toThrow('Page unavailable')
  })

  it('are read again from the stored events of the run, page by page, up to the first kept step', async () => {
    const events = Array.from({ length: MAX_STEP_LOG + 3 }, (_, index) => notice(index + 1))
    const run = events.reduce((record, event) => applyRunEnvelope(record, event), base())
    expect([run.stepLogHidden, run.stepLog[0]?.seq]).toEqual([3, 4])
    const pages: Record<number, { data: ResearchRunEvent[]; has_more: boolean }> = {
      0: { data: events.slice(0, 2), has_more: true },
      2: { data: events.slice(2, 300), has_more: true },
      300: { data: events.slice(300), has_more: false },
    }
    const reads: number[] = []
    const hidden = await readHiddenSteps(run, async (after) => {
      reads.push(after)
      return pages[after]
    })
    expect(hidden.map((entry) => [entry.seq, entry.current])).toEqual([[1, 1], [2, 2], [3, 3]])
    // The reading stops at the first step the log kept.
    expect(reads).toEqual([0, 2])
  })
})
