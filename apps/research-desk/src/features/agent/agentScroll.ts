import { isActiveAgentRun, type AgentRunRecord } from './model'
import { answerArtifact, isPublishedAnswer } from './runPresentation'

/**
 * Scroll identity and growth signal of the agent transcript.
 *
 * The Agent Desk had none of the three scroll behaviours the other
 * desks have: no following while a run produces messages, no user
 * override (there was nothing to override), and no position memory —
 * a session switch even remounted the surface and landed at the top of
 * a long transcript. The mechanism for all three already exists in
 * `features/scroll/`; only these two pure values were missing to
 * connect it, so the agent inherits the SAME contract as chat and
 * knowledge instead of growing a fourth variant.
 */

/** Namespaced memory key, matching `chat:<id>` / `knowledge:<id>`. */
export function agentScrollKey(
  sessionId: string | null | undefined,
): string | null {
  const id = (sessionId ?? '').trim()
  return id ? `agent:${id}` : null
}

// The answer body, references and review can arrive together after the
// last event. Their arrival settles the view even if the text is unchanged.
function awaitingPublication(run: AgentRunRecord): boolean {
  if (run.status !== 'completed') return false
  const answer = answerArtifact(run)
  return answer?.status === 'ready' && !isPublishedAnswer(answer)
}

/**
 * A value that changes exactly when the transcript grew.
 *
 * Durable steps move the event cursor. Between them only the live
 * message grows. Its byte count already tracks coalesced frames.
 */
export function agentTranscriptVersion(
  runs: readonly AgentRunRecord[],
): string {
  return runs
    .map((run) => `${run.runId}:${run.lastSequence}:${run.status}:${run.liveAnswer?.message?.bytes ?? 0}:${awaitingPublication(run)}`)
    .join('|')
}

/**
 * Whether a transcript update is the SETTLE of a run the user just watched:
 * an active run or a pending publication followed by an idle view. The
 * follow for that update is instant — the content was already on screen
 * while streaming, and a smooth scroll now would read as the finished
 * answer sliding away.
 */
export function transcriptSettled(
  previous: readonly AgentRunRecord[] | null,
  current: readonly AgentRunRecord[],
): boolean {
  if (!previous) return false
  if (current.some((run) => isActiveAgentRun(run.status))) return false
  return previous.some((run) => isActiveAgentRun(run.status) || awaitingPublication(run))
}
