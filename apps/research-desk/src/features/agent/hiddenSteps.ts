/**
 * The steps the bound of a run's step log hid, read again on the reader's word.
 *
 * The log keeps the newest `MAX_STEP_LOG` steps and counts those it drops (`stepLogHidden`); the
 * run's stored events still hold them. The run's event route answers them in keyset pages after a
 * sequence (`GET /v1/runs/{id}/events?format=json&after=N`, at most `EVENT_PAGE_LIMIT` rows a page,
 * `has_more` while one follows at once): the one route that reads stored rows of a run in order.
 * Replay the hidden prefix and only the later completions it needs, up to the cursor at the click.
 */
import type { ResearchRunEvent } from '@/features/researchRuns'

import { applyRunEnvelope, settleOpenKernelToolRows, toolInvocationId } from './events'
import type { AgentRunRecord, AgentStepEntry } from './model'

/** One page of a run's stored events, as the event route answers it. */
export type RunEventsPage = { data: ResearchRunEvent[]; has_more?: boolean }

function openCalls(steps: readonly AgentStepEntry[]): Map<string, number> {
  const starts = new Map<string, number>()
  steps.forEach((entry, index) => {
    if (entry.invocationId && entry.status === 'running') starts.set(entry.invocationId, index)
  })
  return starts
}

/** The steps of *run* before the first step its log kept, read page by page with *readPage*. */
export async function readHiddenSteps(
  run: AgentRunRecord,
  readPage: (after: number) => Promise<RunEventsPage>,
): Promise<AgentStepEntry[]> {
  const firstKept = run.stepLog[0]?.seq ?? Number.POSITIVE_INFINITY
  let replay: AgentRunRecord = {
    ...run, lastSequence: 0, phase: 'intake', stepLog: [], stepLogHidden: undefined, progress: undefined,
  }
  const apply = (event: ResearchRunEvent) => {
    replay = applyRunEnvelope(replay, event, { arrivedLive: false, stepLogLimit: Number.POSITIVE_INFINITY })
  }
  let missing: Map<string, number> | undefined
  let after = 0
  for (;;) {
    const page = await readPage(after)
    for (const event of page.data) {
      if (event.sequence > run.lastSequence) return replay.stepLog
      if (event.sequence < firstKept) apply(event)
      // Check even at the exact end of a page, before requesting another one.
      if (event.sequence + 1 < firstKept) continue
      if (!missing) {
        // A result folded into its start can leave the log with that start.
        // Results still in the live window are joined there, never replayed twice.
        missing = openCalls(replay.stepLog)
        for (const row of run.stepLog) {
          if (row.invocationId && row.finishedSeq !== undefined) missing.delete(row.invocationId)
        }
      }
      if (event.sequence >= firstKept && event.type === 'inqtrix.agent.tool.finished'
        && missing.delete(toolInvocationId(event))) apply(event)
      if (!missing.size) return replay.stepLog
    }
    const last = page.data.at(-1)?.sequence
    if (!page.has_more || last === undefined || last >= run.lastSequence) return replay.stepLog
    after = last
  }
}

/** A call may start before the retained window and finish inside it.
 * Only reconnect the two parts of the same invocation, never calls that
 * merely share a name or query. Keep the start's detail and the end's facts. */
export function joinStepLog(
  older: readonly AgentStepEntry[],
  retained: readonly AgentStepEntry[],
  status: AgentRunRecord['status'] | undefined,
): AgentStepEntry[] {
  const steps = [...older]
  const starts = openCalls(older)
  for (const entry of retained) {
    const index = entry.invocationId && entry.finishedSeq === entry.seq ? starts.get(entry.invocationId) : undefined
    if (index === undefined) {
      steps.push(entry)
      continue
    }
    const start = steps[index]
    steps[index] = {
      ...start, ...entry, seq: start.seq, startedAt: start.startedAt, detail: entry.detail ?? start.detail,
    }
  }
  // A gap can contain a refusal. Only a complete history can inherit the run's terminal state.
  return status ? settleOpenKernelToolRows(steps, status) : steps
}
