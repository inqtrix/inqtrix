/**
 * The progress of a run as its record keeps it: the newest frame of each open scope.
 *
 * Frames of `inqtrix.operation.progress` are transient. The reducer (`events.ts`) keeps one
 * entry per `<run>|<scope>|<scope_id>`, the run the frame comes from first, so the model turn of
 * a child never takes the place of the model turn of its root. A frame's `seq` counts within
 * its segment and attempt: a new pair begins a new epoch. The desk never sees the frame that
 * ends a scope; a call's scope ends with its stored `tool.finished`, the model turn with a
 * stored row of its run that means the turn's end (a call's start, the answer's text, a park),
 * and every scope of a run with the run's end.
 *
 * These read the record's open scopes: its own, and those of a child with the runs below it, whose
 * frames the run's stream brings too.
 */
import type { AgentProgressEntry, AgentRunRecord } from './model'

/** The scope of the run that every model turn of the run reports under. */
export const MODEL_TURN_SCOPE_ID = 'model_turn'

type ProgressRun = Pick<AgentRunRecord, 'progress' | 'runId'>

/** The key of one scope's progress: the run the frame comes from, the scope, and its id. */
export function progressKey(runId: string, scope: string, scopeId: string): string {
  return `${runId}|${scope}|${scopeId}`
}

function openScope(run: ProgressRun, scope: string, scopeId: string): AgentProgressEntry | undefined {
  const entry = run.progress?.[progressKey(run.runId, scope, scopeId)]
  return entry?.open ? entry : undefined
}

/** The open progress of one scope of the run itself, such as its model turn. */
export function runScopeProgress(run: ProgressRun, scopeId: string): AgentProgressEntry | undefined {
  return openScope(run, 'run', scopeId)
}

/** The open progress of one call of the run. */
export function invocationProgress(run: ProgressRun, invocationId: string): AgentProgressEntry | undefined {
  return openScope(run, 'invocation', invocationId)
}

/** The open progress of one phase of the run: the counts its phase list shows. */
export function phaseProgress(run: ProgressRun, phaseId: string): AgentProgressEntry | undefined {
  return openScope(run, 'phase', phaseId)
}

/** The open progress of a child of the run and of every run below it, as the run's stream brought it: a
 * frame belongs to the child where the child sent it, or where the parents the frames name lead to it. */
export function childScopes(run: Pick<AgentRunRecord, 'progress'>, childRunId: string): AgentProgressEntry[] {
  const entries = Object.values(run.progress ?? {}).filter((entry) => entry.open)
  const parents = new Map(entries.map((entry) => [entry.runId, entry.parentRunId]))
  const below = (runId: string): boolean => {
    const seen = new Set<string>()
    for (let current: string | undefined = runId; current && !seen.has(current); current = parents.get(current)) {
      if (current === childRunId) return true
      seen.add(current)
    }
    return false
  }
  return entries.filter((entry) => below(entry.runId))
}
