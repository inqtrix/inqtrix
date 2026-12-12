import type { TranslationDictionary } from '@/i18n/translations'
import { countLabel } from '@/i18n/plural'
import { isActiveAgentRun, isGateAgentRun, type AgentActivityRecord, type AgentRunRecord, type AgentStepEntry } from './model'
import {
  EVIDENCE_GROUP,
  describeOperation,
  operationName,
  translationAt,
  type OperationDescriptor,
} from './presentation/operationDescriptors'

type ActivityFields = Pick<
  AgentActivityRecord,
  'current' | 'detail' | 'kind' | 'label' | 'operationCode' | 'purpose' | 'status'
>

/** The statuses of a line whose work is over: done, failed, or stopped with its run. */
const SETTLED_STATUSES: ReadonlySet<string> = new Set(['completed', 'failed', 'cancelled'])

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
    'count' | 'current' | 'detail' | 'kind' | 'label' | 'metrics' | 'operationCode' | 'purpose' | 'status' | 'total'
  >,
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
  const ending = evidence ? '' : activityEnding(activity.status, t)
  const progress = evidence ? '' : activityProgress(activity, t)
  const metrics = activityMetrics(activity.metrics, t)
  return [title, ending, detail, progress, metrics].filter(Boolean).join(' · ')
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
      metrics: entry.metrics,
      purpose: entry.purpose,
      status: entry.status,
      total: entry.total,
    },
    t,
  )
}

/** A detail that is itself a published name (a stored run's probe) says nothing beyond the title. */
function cleanDetail(detail: string): string {
  return describeOperation(detail.trim()) ? '' : detail.trim()
}

function activityProgress(
  activity: Pick<AgentActivityRecord, 'count' | 'current' | 'total'>,
  t: TranslationDictionary,
): string {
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

/** The word of a line that failed or stopped; every other state is the glyph's. */
function activityEnding(
  status: AgentActivityRecord['status'],
  t: TranslationDictionary,
): string {
  if (status === 'failed') return t.status.failed
  return status === 'cancelled' ? t.status.cancelled : ''
}

function fallbackKindLabel(kind: string, t: TranslationDictionary): string {
  if (kind === 'searching') return t.agent.activity.searching
  return t.agent.activity.execution
}

function activityMetrics(
  metrics: Record<string, unknown> | undefined,
  t: TranslationDictionary,
): string {
  if (!metrics) return ''
  const labels = t.agent.activityOperations
  const counts: string[] = []
  const results = finiteMetric(metrics.result_count)
  const references = finiteMetric(metrics.reference_count)
  const claims = finiteMetric(metrics.claim_count)
  if (results !== undefined) {
    counts.push(countLabel(results, labels.resultsOne, labels.results))
  }
  if (references !== undefined) {
    counts.push(countLabel(references, labels.referencesOne, labels.references))
  }
  if (claims !== undefined) {
    counts.push(countLabel(claims, labels.claimsOne, labels.claims))
  }
  return counts.join(' · ')
}

function finiteMetric(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined
}
