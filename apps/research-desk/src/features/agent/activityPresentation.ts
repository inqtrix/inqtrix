import type { TranslationDictionary } from '@/i18n/translations'
import { fill } from '@/i18n/fill'
import { countLabel } from '@/i18n/plural'
import { isActiveAgentRun, isGateAgentRun, type AgentActivityRecord, type AgentRunRecord, type AgentStepEntry, type AgentUnappliedFinding } from './model'
import {
  EVIDENCE_GROUP,
  describeOperation,
  operationName,
  translationAt,
  type OperationDescriptor,
} from './presentation/operationDescriptors'
import { progressAmount, progressFacts } from './presentation/progressRow'

type ActivityFields = Pick<
  AgentActivityRecord,
  'current' | 'detail' | 'kind' | 'label' | 'operationCode' | 'purpose' | 'status'
>

/** What a finished call's stored end of schema version 2 adds to its line:
 * the unit its numbers count, its facts, and how it ended. */
type CallEndFields = Pick<AgentStepEntry, 'facts' | 'outcome' | 'unit'>

/** The statuses of a line whose work is over: done, failed, stopped with its
 * run, declined, or of unknown effect. */
const SETTLED_STATUSES: ReadonlySet<string> = new Set(['completed', 'failed', 'cancelled', 'declined', 'unknown'])

/** The descriptor of an activity line: by the code its event carried, or by a
 * detail or label that is a described name (a probe of a stored run, the
 * tool row of a record built before the code was kept). */
function activityDescriptor(
  activity: Pick<AgentActivityRecord, 'detail' | 'label' | 'operationCode'>,
): OperationDescriptor | undefined {
  return describeOperation(activity.operationCode)
    ?? describeOperation(activity.detail)
    ?? describeOperation(activity.label)
}

/** Whether a row belongs to the evidence reads that fold into one group. */
export function isEvidenceRead(code: string | null | undefined): boolean {
  return describeOperation(code)?.groupKey === EVIDENCE_GROUP
}

/** The title of an activity line — its operation or tool in reader words,
 * without the subject, progress or metrics behind it. The run line names
 * the work with this; the step row adds the rest (`activityDisplayText`). */
export function activityTitle(
  activity: ActivityFields,
  t: TranslationDictionary,
): string {
  const descriptor = activityDescriptor(activity)
  const humanDetail = cleanDetail(activity.detail || activity.purpose || '')
  if (!descriptor) {
    return activity.label
      || humanDetail
      || activity.operationCode
      || fallbackKindLabel(activity.kind, t)
  }
  if (descriptor.groupKey === EVIDENCE_GROUP) {
    if (activity.status === 'failed') return t.agent.timeline.evidenceReadGroupFailedOne
    if (activity.status === 'completed') return t.agent.activityOperations.evidenceReadCompleted
    return t.agent.activityOperations.evidenceRead
  }
  // A reading that failed says so; the settled noun would claim a finished
  // analysis the row never delivered. Work already read makes it a partial
  // analysis, not an unread document.
  const failedKey = activity.status === 'failed'
    ? (activity.current ?? 0) > 0
      ? descriptor.partialLabelKey ?? descriptor.failedLabelKey
      : descriptor.failedLabelKey
    : undefined
  const running = !SETTLED_STATUSES.has(activity.status ?? '')
  const key = failedKey
    ?? (running ? descriptor.activeLabelKey : undefined)
    ?? descriptor.labelKey
  return translationAt(t, key)
    ?? operationName(activity.operationCode || activity.label || '', t)
}

export function activityDisplayText(
  activity: Pick<
    AgentActivityRecord,
    'count' | 'current' | 'detail' | 'kind' | 'label' | 'operationCode' | 'purpose' | 'status' | 'total'
  > & CallEndFields,
  t: TranslationDictionary,
): string {
  const descriptor = activityDescriptor(activity)
  const humanDetail = cleanDetail(activity.detail || activity.purpose || '')
  const title = activityTitle(activity, t)
  const detail = descriptor
    ? humanDetail
    : activity.label && humanDetail !== activity.label
      ? humanDetail
      : ''
  const evidence = descriptor?.groupKey === EVIDENCE_GROUP
  // The state word stands right behind the title: the row shows one
  // line, and a long detail would cut it away.
  const ending = evidence ? '' : activityEnding(activity, t)
  const progress = evidence ? '' : activityProgress(activity, t)
  const facts = progressFacts(activity.facts, t)
  return [title, ending, detail, progress, ...facts].filter(Boolean).join(' · ')
}

/** Both the live line and the disclosure describe the same invocation states. */
export function evidenceReadSummary(
  entries: readonly AgentStepEntry[],
  runStatus: AgentRunRecord['status'],
  t: TranslationDictionary,
) {
  const done = entries.filter((entry) => entry.status === 'completed').length
  const failed = entries.filter((entry) => entry.status === 'failed').length
  const settled = done + failed === entries.length
  const labels = t.agent.timeline
  const count = entries.length
  const template = failed > 0
    ? countLabel(count, labels.evidenceReadGroupFailedOne, labels.evidenceReadGroupFailed)
    : settled
      ? countLabel(count, labels.evidenceReadGroupDoneOne, labels.evidenceReadGroupDone)
      : !isActiveAgentRun(runStatus)
        ? countLabel(count, labels.evidenceReadGroupStoppedOne, labels.evidenceReadGroupStopped)
        : isGateAgentRun(runStatus)
          ? countLabel(count, labels.evidenceReadGroupPendingOne, labels.evidenceReadGroupPending)
          : countLabel(count, labels.evidenceReadGroupOne, labels.evidenceReadGroup)
  const summary = template
    .replace('{failed}', String(failed))
    .replace('{done}', String(done))
  return { done, failed, settled, summary }
}

/** A step row in reader words. A row that read a canvas document names it
 * by the title the caller resolves for its id; an unknown title leaves the
 * tool alone, never the id. */
export function activityStepDisplayText(
  entry: AgentStepEntry,
  t: TranslationDictionary,
  documentName?: (artifactId: string) => string | undefined,
): string {
  return activityDisplayText(
    {
      count: entry.activityCount,
      current: entry.current,
      detail: (entry.artifactId && documentName?.(entry.artifactId)) || entry.detail || '',
      kind: entry.activityKind ?? 'working',
      label: entry.label,
      operationCode: entry.activityOperationCode,
      purpose: entry.purpose,
      status: entry.status,
      total: entry.total,
      facts: entry.facts,
      outcome: entry.outcome,
      unit: entry.unit,
    },
    t,
  )
}

/** A review's findings as their row and the live line name them: their
 * count, in the desk's words. */
export function reviewFindingsTitle(count: number, t: TranslationDictionary): string {
  return countLabel(count, t.agent.timeline.reviewFindingsOne, t.agent.timeline.reviewFindings)
}

/** How a review's revision that left findings standing ended, as its row
 * and the live line name it: discarded wholly or partly. */
export function revisionDiscardedTitle(state: string | undefined, t: TranslationDictionary): string {
  return state === 'partially_discarded'
    ? t.agent.timeline.reviewRevisionPartlyDiscarded
    : t.agent.timeline.reviewRevisionDiscarded
}

/* The summary stays with the step even when the reader folds the details. */
export function reviewRowText(
  entry: Pick<AgentStepEntry, 'findingCount' | 'findings' | 'label' | 'revisionState' | 'unapplied'>,
  t: TranslationDictionary,
): string | undefined {
  if (entry.findings?.length) {
    return entry.label || reviewFindingsTitle(entry.findingCount ?? entry.findings.length, t)
  }
  return entry.unapplied?.length ? revisionDiscardedTitle(entry.revisionState, t) : undefined
}

export function unappliedFindingText({ finding, reason }: AgentUnappliedFinding, t: TranslationDictionary): string {
  const labels = t.agent.timeline
  const reasons: Record<string, string> = labels.reviewFindingReasons
  return Object.hasOwn(reasons, reason)
    ? fill(labels.reviewFindingNotApplied, { finding, reason: reasons[reason] })
    : fill(labels.reviewFindingNotAppliedPlain, { finding })
}

/** A detail that is itself a published name (a stored run's probe) says nothing beyond the title. */
function cleanDetail(detail: string): string {
  return describeOperation(detail.trim()) ? '' : detail.trim()
}

function activityProgress(
  activity: Pick<AgentActivityRecord, 'count' | 'current' | 'total'> & Pick<CallEndFields, 'unit'>,
  t: TranslationDictionary,
): string {
  // A finished call's end numbers count in the unit its last frame named.
  if (activity.unit) return progressAmount(activity.current, activity.total, activity.unit, t)
  if (
    typeof activity.current === 'number'
    && typeof activity.total === 'number'
    && activity.total > 0
  ) {
    return t.agent.activityOperations.progress
      .replace('{current}', String(activity.current))
      .replace('{total}', String(activity.total))
  }
  if ((activity.count ?? 0) > 1) {
    return t.agent.activityOperations.operations.replace(
      '{count}',
      String(activity.count),
    )
  }
  return ''
}

/** The word of a line that failed, stopped or was declined, and of a call
 * whose result was empty; every other state is the glyph's. A declined call
 * is no failure. */
function activityEnding(
  activity: Pick<AgentActivityRecord, 'status'> & Pick<CallEndFields, 'outcome'>,
  t: TranslationDictionary,
): string {
  if (activity.status === 'failed') return t.status.failed
  if (activity.status === 'cancelled') return t.status.cancelled
  if (activity.status === 'declined') return t.agent.progress.outcome.declined
  if (activity.status === 'unknown') return t.agent.progress.outcome.unknown
  return activity.outcome === 'empty' ? t.agent.progress.outcome.empty : ''
}

function fallbackKindLabel(kind: string, t: TranslationDictionary): string {
  if (kind === 'searching') return t.agent.activity.searching
  return t.agent.activity.execution
}
