import { liveAnswerView } from '@/features/researchRuns'
import type { TranslationDictionary } from '../../i18n/translations'
import { activityTitle } from './activityPresentation'
import { delegatedChildren } from './childProgress'
import { personWaitStatus, type AgentRunRecord, type AgentStepEntry } from './model'
import { phaseRows, phaseRowText, workflowPhases } from './presentation/phaseChecklist'
import { progressStageLabel } from './presentation/progressRow'
import { MODEL_TURN_SCOPE_ID, runScopeProgress } from './progress'
import { KERNEL_REVIEW_NARRATION_ID } from './runPresentation'
import { isEvidenceReadEntry } from './timeline/stepGroups'

type HeadlineRun = Pick<
  AgentRunRecord,
  | 'activity'
  | 'answerDraft'
  | 'artifactOrder'
  | 'artifacts'
  | 'children'
  | 'liveAnswer'
  | 'mode'
  | 'phase'
  | 'phases'
  | 'progress'
  | 'queuePosition'
  | 'queuedSince'
  | 'runId'
  | 'status'
  | 'stepLog'
>

export function providerWaitSince(run: HeadlineRun): number | undefined {
  if (run.status !== 'running' || personWaitStatus(run) || answerTextFlows(run)) return undefined
  let since: number | undefined
  for (const entry of Object.values(run.progress ?? {})) {
    if (!entry.open || entry.runId !== run.runId) continue
    const at = entry.frame.liveness?.capacitySince
    if (at !== undefined && (since === undefined || at < since)) since = at
  }
  return since
}

/**
 * The run line's headline: WHAT the run does now — never its detail.
 *
 * The step rows below already say what exactly runs (the query, the child's
 * stage and counts, the section). A headline that repeated a row put the
 * same words on screen twice (the delegation in the head and as its row).
 * So the head names the activity — the answer being written while its text
 * flows, the review, the wait for the person, a subtask at work, the tool or
 * operation title — and the rows keep the detail. A model turn's row is one
 * word with no detail, so the head says what the run does instead of that
 * word: the stage of the turn's open progress, never its activity row.
 * Waiting states are named as such: a wait is no idle run.
 */
export function runHeadline(run: HeadlineRun, t: TranslationDictionary): string {
  if (run.status === 'queued') {
    return run.queuedSince !== undefined || (run.queuePosition ?? 0) > 0
      ? t.agent.activity.queued
      : t.agent.activity.starting
  }
  const wait = personWaitStatus(run)
  if (wait === 'waiting_for_approval') return t.agent.activity.waitingApproval
  if (wait === 'waiting_for_input') return t.agent.activity.waitingInput
  if (providerWaitSince(run) !== undefined) return t.agent.activity.capacity
  // The review hands its draft to publication. The stored answer can be
  // marked as writing during this handover, without a new writing turn.
  const publishingDraft = run.answerDraft
    && run.phases?.some((row) => row.phase_id === 'review' && row.state === 'done')
  if (answerTextFlows(run)) return t.agent.activity.writingAnswer
  if (answerBeingWritten(run) || run.phase === 'done') {
    return publishingDraft ? t.agent.activity.reviewing : t.agent.activity.writingAnswer
  }
  if (openNarration(run.stepLog)?.narrationId === KERNEL_REVIEW_NARRATION_ID) {
    return t.agent.activity.reviewing
  }
  // A model turn of the run runs while its progress is open, until a stored
  // row that means its end; its stage says whether it thinks or compacts.
  const turn = runScopeProgress(run, MODEL_TURN_SCOPE_ID)
  // The last text frame can arrive before the stored phase change.
  // Its outcome ends the writing turn even if its progress still says
  // thinking. Keep the answer in view until the next activity takes over.
  const written = run.liveAnswer?.message?.outcome === 'answer'
  if (turn && (!written || (turn.frame.stage && turn.frame.stage !== 'thinking'))) {
    return progressStageLabel(turn, t) ?? t.agent.activity.thinking
  }
  const open = newestOpenActivity(run.stepLog)
  if (open) {
    // A delegation stands once, as its row with the child line under it:
    // the head names the subtask at work, never the delegation again.
    if (delegatedChildren(run.children, open.activityKey).length > 0) return t.agent.activity.childWorking
    if (isEvidenceReadEntry(open)) return t.agent.activityOperations.evidenceRead
    return activityTitle(
      {
        current: open.current,
        detail: open.detail ?? '',
        kind: open.activityKind ?? 'working',
        label: open.label,
        operationCode: open.activityOperationCode,
        purpose: open.purpose,
        status: open.status,
      },
      t,
    )
  }
  if (run.status === 'waiting_for_children') return t.agent.activity.childWorking
  // The declared phase can already be running while the narration that
  // explains it is still in transit. Use the same current phase as the track.
  const rows = phaseRows(workflowPhases(run.mode), run.phases, run.status)
  const current = rows.find((row) => row.current)
  // Phase changes and live text arrive independently. Once the model has
  // delivered the answer, only a later phase can supersede its headline.
  if (publishingDraft && (!current || current.phaseId === 'write')) return t.agent.activity.reviewing
  if (written && current && rows.indexOf(current) < rows.findIndex((row) => row.phaseId === 'write')) {
    return t.agent.activity.writingAnswer
  }
  const label = current && phaseRowText(current, t)
  if (label) return label
  if (written) return t.agent.activity.writingAnswer
  const phases = t.agent.activity as Record<string, string | undefined>
  return (run.phase && phases[run.phase]) || t.agent.activity.execution
}

function answerBeingWritten(run: Pick<HeadlineRun, 'artifactOrder' | 'artifacts'>): boolean {
  return run.artifactOrder.some((artifactId) => {
    const artifact = run.artifacts[artifactId]
    return artifact?.kind === 'answer' && artifact.status === 'writing'
  })
}

/** Whether the text the model writes is coming in, as the answer area shows
 * it: a turn that ended, or one that turned out a note before tool calls,
 * writes no answer any more. */
function answerTextFlows(run: Pick<HeadlineRun, 'liveAnswer'>): boolean {
  const view = liveAnswerView(run.liveAnswer, { active: true, reviewed: false })
  return view?.kind === 'text' && view.streaming
}

/** The newest narration line still being written, if it is the newest step. */
function openNarration(stepLog: readonly AgentStepEntry[]): AgentStepEntry | undefined {
  for (let index = stepLog.length - 1; index >= 0; index -= 1) {
    const entry = stepLog[index]
    if (entry.kind === 'narration') return entry.open ? entry : undefined
  }
  return undefined
}

/** The newest activity row that has not settled yet. A row keeps its
 * event's own status: a tool row runs as `running`, a document's reading
 * as `started` until it settles. */
function newestOpenActivity(stepLog: readonly AgentStepEntry[]): AgentStepEntry | undefined {
  for (let index = stepLog.length - 1; index >= 0; index -= 1) {
    const entry = stepLog[index]
    if (
      entry.kind === 'activity'
      && (entry.status === 'running' || entry.status === 'started')
    ) {
      return entry
    }
  }
  return undefined
}
