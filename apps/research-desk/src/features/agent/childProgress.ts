import { runFailureText } from '@/lib/runFailure'
import { formatClockTime } from '@/lib/time'
import type { Locale, TranslationDictionary } from '../../i18n/translations'
import { countLabel } from '@/i18n/plural'
import { describeOperation, translationAt } from './presentation/operationDescriptors'
import { runningPhaseText } from './presentation/phaseChecklist'
import { meterNames } from './budget/labels'
import { livenessLine, progressAmount, progressLine } from './presentation/progressRow'
import type { AgentChildProgressRecord, AgentProgressFrame, AgentRunRecord } from './model'
import { childScopes } from './progress'
import { shownOutcome } from './runPresentation'

/** The child fields a parent line is allowed to speak from. */
export type ChildProgressView = Pick<
  AgentChildProgressRecord,
  | 'cancelRequested'
  | 'checkedAnswers'
  | 'counts'
  | 'error'
  | 'errorCode'
  | 'phase'
  | 'snapshot'
  | 'runStatus'
  | 'message'
  | 'lastTool'
  | 'toolCalls'
  | 'startedAt'
  | 'updatedAt'
>

const BROKEN_OFF: Record<string, 'childFailed' | 'childCancelled'> = {
  cancelled: 'childCancelled',
  failed: 'childFailed',
}

/** The position of a child's assignment in its delegation: a child's
 * `taskId` is the delegating call's id, followed by `:<index>` for each
 * assignment of a batch (`<invocation_id>:<index>`). */
function assignmentIndex(taskId: string): number {
  return Number(taskId.split(':')[1] ?? 0)
}

/** The children a delegation row started, in the order of their
 * assignments: every child whose row hangs at the row's call
 * (`parent_invocation_id`) and whose path names it alone, a child of this
 * run and not one further down its branch. */
export function delegatedChildren(
  children: Readonly<Record<string, AgentChildProgressRecord>>,
  activityKey: string | undefined,
): AgentChildProgressRecord[] {
  if (!activityKey?.startsWith('tool:')) return []
  const callId = activityKey.slice('tool:'.length)
  return Object.values(children)
    .filter((child) => child.parentInvocationId === callId && child.path?.length === 1)
    .sort((a, b) => assignmentIndex(a.taskId) - assignmentIndex(b.taskId))
}

/** What a child's row calls it: "Unterauftrag", with its assignment's
 * number where its delegation started several. */
export function childRunLabel(
  child: Pick<AgentChildProgressRecord, 'taskId'>,
  numbered: boolean,
  t: TranslationDictionary,
): string {
  return numbered
    ? t.agent.timeline.childRunNumbered.replace('{index}', String(assignmentIndex(child.taskId) + 1))
    : t.agent.timeline.childRun
}

/**
 * What a delegating parent can honestly say about its child RIGHT NOW.
 *
 * A delegation is one tool row that can own the run for many minutes; the
 * child reports its steps all along, and this line carries them across the
 * run boundary.
 *
 * The line speaks only from what actually arrived: a parent that invents
 * progress is worse than a parent that shows none.
 *
 * A completed assignment with a full result needs no extra line. A
 * partial, failed or cancelled assignment keeps its reason and, in a
 * batch, its number even after the delegation itself returned.
 *
 * A stop asked for the child reads "requested" until the child's terminal
 * event arrived, then "stopped": the two states stay apart.
 */
export function childProgressLine(
  child: ChildProgressView,
  t: TranslationDictionary,
  locale: Locale,
  numberedLabel?: string,
): string | null {
  const status = child.runStatus ?? ''
  if (status === 'completed') {
    const reason = child.snapshot?.stop_reason
    if (!reason) return null
    const names = meterNames(t.agent.overview)
    const meter = Object.hasOwn(names, reason) ? names[reason] : undefined
    const partial = meter ? `${t.agent.timeline.childPartial} (${meter})` : t.agent.timeline.childPartial
    return numberedLabel ? `${numberedLabel} · ${partial}` : partial
  }
  const label = numberedLabel ?? t.agent.timeline.childRun
  if (child.cancelRequested && status === 'cancelled') return `${label} · ${t.agent.timeline.childStopped}`
  const brokenOff = BROKEN_OFF[status]
  if (brokenOff) {
    const reason = runFailureText(child.error ?? '', t, child.errorCode)
    const ended = t.agent.timeline[brokenOff]
    return `${label} · ${reason ? `${ended}: ${reason}` : ended}`
  }
  if (child.cancelRequested) return `${label} · ${t.agent.timeline.childCancelRequested}`

  const parts: string[] = []
  if (status === 'waiting_for_approval' || status === 'waiting_for_input') {
    // The tray owns the decision; the line only says why nothing moves.
    parts.push(t.agent.timeline.childWaiting)
  } else if (child.toolCalls !== undefined) {
    // A kernel role child (a review, a section writer) reports no tasks:
    // its settled steps say what it does — the last one's tool and the
    // server's count, sampled every few calls. Its start is a server time
    // shown as a clock time: a duration up to the last sampled step stood
    // still between samples and read like a stalled review.
    // A step of a tool without a published name is named neutrally.
    const lastTool = describeOperation(child.lastTool)
    parts.push(
      (lastTool ? translationAt(t, lastTool.labelKey) : undefined)
        ?? t.agent.timeline.childToolStepUnknown,
      countLabel(child.toolCalls, t.agent.timeline.childToolStepsOne, t.agent.timeline.childToolSteps),
    )
    if (child.startedAt !== undefined) {
      parts.push(t.agent.timeline.childRunningSince.replace('{time}', () => formatClockTime(child.startedAt!, locale)))
    }
  } else {
    // A role child reports its phase before its first settled step:
    // `agent.activity` names what it does (`execution` -> "Führt
    // Aufgaben aus"). A child that reports the phases of its workflow says
    // the running one in its workflow's words, with what its changes of a
    // phase counted; else its typed snapshot speaks.
    const phases = t.agent.activity as Record<string, string | undefined>
    const phase = child.snapshot?.phase
    const phaseLabel = phase ? phases[phase] : undefined
    const stage = child.phase ? runningPhaseText(child.phase, t) : undefined
    if (phaseLabel) parts.push(phaseLabel)
    else if (stage) parts.push(stage, ...childCountTexts(child.counts, t))
    if (!phase && !stage) parts.push(...researchChildFacts(child, t))
  }

  // The number that MOVES. Everything above can stand still for ten
  // minutes while the child works; this cannot, and it is the only part
  // of the line that answers "is it still alive".
  const checked = child.checkedAnswers ?? 0
  if (checked > 0) {
    parts.push(countLabel(
      checked,
      t.agent.timeline.childEvidenceOne,
      t.agent.timeline.childEvidence,
    ))
  }

  if (parts.length === 0) {
    // No typed fact: the line says the child works and since when — never
    // its raw progress message, which carried "done" and pipeline status
    // text ("Claims-Lage: …") verbatim into the parent. Without a start
    // either, there is nothing honest to say.
    if (child.startedAt === undefined) return null
    parts.push(
      t.agent.timeline.childWorking,
      t.agent.timeline.childRunningSince.replace('{time}', () => formatClockTime(child.startedAt!, locale)),
    )
  }
  return `${label} · ${parts.join(' · ')}`
}

/** What the frames of a child, and of the runs below it, say while it works:
 * the counter of each phase that runs, and the liveness of its newest
 * provider request. Empty where none of them sent a frame. */
export function childProgressDetail(
  run: Pick<AgentRunRecord, 'progress'>,
  childRunId: string,
  t: TranslationDictionary,
  locale: Locale,
): { activity: string; detail: string } {
  const entries = childScopes(run, childRunId)
  const phases = entries
    .filter((entry) => entry.scope === 'phase' && !entry.frame.operationId)
    .map((entry) => [
      runningPhaseText(entry.scopeId, t),
      progressAmount(entry.frame.done, entry.frame.total, entry.frame.unit, t),
    ].filter(Boolean).join(' · '))
  const newest = entries
    .map((entry) => entry.frame.liveness)
    .reduce<AgentProgressFrame['liveness']>((latest, liveness) => (
      liveness && (!latest || (liveness.lastAttemptAt ?? 0) > (latest.lastAttemptAt ?? 0)) ? liveness : latest
    ), undefined)
  const operation = entries.find((entry) =>
    entry.runId === childRunId && entry.scope === 'phase' && entry.frame.operationId)
  return {
    activity: operation ? progressLine(operation, t) : '',
    detail: [...phases, livenessLine(newest, t, locale)].filter(Boolean).join(' · '),
  }
}

/** What a child's changes of a phase counted so far, in the words of the
 * progress contract: its searches, sources and statements, each once above
 * zero. */
function childCountTexts(counts: AgentChildProgressRecord['counts'], t: TranslationDictionary): string[] {
  const { facts, units } = t.agent.progress
  return [
    counts?.queries ? countLabel(counts.queries, units.queryOne, units.query) : '',
    counts?.sources ? countLabel(counts.sources, facts.sourcesOne, facts.sources) : '',
    counts?.claims ? countLabel(counts.claims, facts.claimsOne, facts.claims) : '',
  ].filter(Boolean)
}

/** A research child's facts from its typed snapshot: the node it is on, the
 * section it writes (k of n in write order) or its search queries so far. */
function researchChildFacts(
  child: ChildProgressView,
  t: TranslationDictionary,
): string[] {
  const snapshot = child.snapshot
  if (!snapshot) return []
  const nodes = t.agent.timeline.childResearchNode as Record<string, string | undefined>
  const node = snapshot.current_node ? nodes[snapshot.current_node] : undefined
  if (!node) return []
  const facts = [node]
  const section = snapshot.writing_section
  const total = snapshot.sections_total
  if (snapshot.current_node === 'answer' && section && total) {
    facts.push(
      t.agent.timeline.childSectionOf
        .replace('{index}', String(section))
        .replace('{total}', String(total)),
    )
  } else if ((snapshot.total_queries ?? 0) > 0) {
    facts.push(countLabel(
      snapshot.total_queries ?? 0,
      t.agent.timeline.childSearchQueriesOne,
      t.agent.timeline.childSearchQueries,
    ))
  }
  return facts
}

/**
 * The one line a settled delegation of a stored kernel run keeps about the
 * retired mission it handed its task to: how the child ended and its
 * review's summary sentence. A completed mission without a record claims
 * no review ("Ohne Ausgang", as the recap says); a mission that broke off
 * says so with its reason. `null` while the child has not ended.
 */
export function childDelegationLine(
  child: Pick<AgentChildProgressRecord, 'error' | 'errorCode' | 'outcome' | 'runStatus'>,
  t: TranslationDictionary,
): string | null {
  const status = child.runStatus ?? ''
  const brokenOff = BROKEN_OFF[status]
  if (status !== 'completed' && !brokenOff) return null
  const reason = runFailureText(child.error ?? '', t, child.errorCode)
  const ended = brokenOff
    ? reason ? `${t.agent.timeline[brokenOff]}: ${reason}` : t.agent.timeline[brokenOff]
    : t.agent.timeline.childCompleted
  const review = child.outcome
    ? shownOutcome(child.outcome)?.summary ?? ''
    : status === 'completed' ? t.agent.timeline.recapNoOutcome : ''
  return [t.agent.timeline.childRun, ended, review].filter(Boolean).join(' · ')
}
