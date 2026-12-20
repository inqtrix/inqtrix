/**
 * Pure SSE-event application for agent runs (the `applyKnowledgeRunEvent`
 * pattern): `(record, envelope) -> record`, no i18n, no clocks, no fetches —
 * fully unit-testable. Control-row payloads are NOT copied from events
 * (rows are the truth); events only flip the `*Stale` flags the
 * run hook turns into refetches, and carry the live phase and transcript.
 *
 * One table of handlers by type (`CORE_HANDLERS`) applies what the desk
 * knows itself. Every other type the server's catalog names shows as its
 * entry presents it (`presentation/eventRenderers.ts`); a type the catalog
 * does not name is counted, never applied. A progress frame is transient:
 * it moves no cursor, and the stored rows end the scopes it reports on
 * (`progress.ts`).
 */

import type {
  AgentChildCounts,
  AgentChildOutcome,
  AgentClaimMark,
  AgentPhaseEntry,
  AgentProgressEntry,
  AgentProgressFrame,
  AgentRelatedKey,
  AgentReviewFinding,
  AgentRunOutcome,
  AgentRunOutcomeLine,
  AgentRunRecord,
  AgentStepEntry,
  AgentTouchedArtifact,
  AgentUnappliedFinding,
} from './model'
import {
  isActiveAgentRun,
  isGateAgentRun,
  personWaitStatus,
  MAX_REVIEW_FINDINGS,
  MAX_STEP_LOG,
} from './model'
import type {
  ResearchRunEvent,
  ResearchRunSnapshot,
  ResearchRunStatus,
  RunEventCatalogEntry,
} from '@/features/researchRuns/types'
import { asFiniteNumber, asString, asStringArray } from '@/lib/coerce'
import { isoFromUnixSeconds, unixSecondsFromIso } from '@/lib/time'
import {
  applyAnswerFrame,
  applyLiveGap,
  liveAfterRow,
  liveDegraded,
} from '@/features/researchRuns'
import { eventSpec, presentedStep } from './presentation/eventRenderers'
import { describeOperation, isHiddenOperation } from './presentation/operationDescriptors'
import { MODEL_TURN_SCOPE_ID, progressKey } from './progress'
import { mergeResearchSnapshot } from './taskProgress'
import { todosAsAnswered } from './todoRetrospective'

/**
 * Event types only the retired mission engine sent. Its stored runs still
 * replay them, and each keeps what it always showed: a plan line, a task's
 * start or outcome as a plain transcript line, and for `patch.proposed`
 * the artifact refetch it signalled. A type outside this list is unknown
 * and adds no line, so a type that leaves it takes those lines from every
 * stored mission run.
 */
export const RETIRED_AGENT_EVENT_TYPES: ReadonlySet<string> = new Set([
  'inqtrix.agent.plan.proposed',
  'inqtrix.agent.plan.revised',
  'inqtrix.agent.task.started',
  'inqtrix.agent.task.cancel_requested',
  'inqtrix.agent.task.finished',
  'inqtrix.agent.task.failed',
  'inqtrix.agent.patch.proposed',
])

/** The kinds of a narration row of the second version that carry the
 * model's prose; every other kind names a template. */
const PROSE_NARRATION_KINDS: ReadonlySet<string> = new Set(['intent', 'waiting'])

/** How the first version of a call's stored end settled a call its stopped
 * run had started: cut off (`cancelled`), or possibly in effect before the
 * stop (`outcome_unknown`). Both read as stopped, never as done; the second
 * version names its outcome itself (`outcomeStatus`). */
const STOPPED_CALL_STATUSES: ReadonlySet<string> = new Set([
  'cancelled',
  'outcome_unknown',
])

/** The in-place key of a run's one sufficiency row (`appendStep` updates
 * an entry whose key is already logged). Distinct from every narration id
 * the server sends (`n-…`). */
const SUFFICIENCY_NOTICE_ID = 'notice:sufficiency_gap'

/** The events that end a run, and with it every scope of its progress. */
const TERMINAL_RUN_EVENTS: ReadonlySet<string> = new Set([
  'inqtrix.run.completed',
  'inqtrix.run.failed',
  'inqtrix.run.cancelled',
])

/** The rows of a run that mean its model turn ended, beside the end of the
 * run: the start of a call the turn asked for, the answer, and a park. Every
 * other row, a phase or a line among them, can come while the turn runs, and
 * leaves it as it stands. */
const MODEL_TURN_ENDS: ReadonlySet<string> = new Set([
  'inqtrix.agent.tool.started',
  'inqtrix.answer.draft',
  'inqtrix.answer.started',
  'inqtrix.run.waiting',
])

/** The parent's row that tells of a child: the child's news, with the child's segment. */
const CHILD_PROGRESS_EVENT = 'inqtrix.agent.child.progress'
const BUDGET_EVENT = 'inqtrix.budget.updated'

function budgetReading(data?: Record<string, unknown>): ResearchRunSnapshot['budget'] {
  if (!data) return
  const meters = recordField(data, 'meters')
  if (!meters) return
  const children = recordField(data, 'children')
  return {
    meters: Object.fromEntries(Object.entries(meters).flatMap(([key, raw]) => {
      if (!raw || typeof raw !== 'object') return []
      const reading = raw as Record<string, unknown>
      const committed = numberField(reading, 'committed')
      if (committed === undefined || committed < 0) return []
      return [[key, {
        committed, limit: numberField(reading, 'limit') ?? null,
        held: numberField(reading, 'held') ?? 0, leased: numberField(reading, 'leased') ?? 0,
      }]]
    })),
    run_token_ceiling: numberField(data, 'run_token_ceiling') ?? null,
    cost_known: data.cost_known === true,
    unknown_calls: numberField(data, 'unknown_calls') ?? 0,
    unknown_leases: numberField(data, 'unknown_leases') ?? 0,
    children: {
      active: children ? numberField(children, 'active') ?? 0 : 0,
      started: children ? numberField(children, 'started') ?? 0 : 0,
    },
  }
}

/** How an envelope arrived: after its stream's live boundary, and when.
 * `stepLogLimit` bounds the step log; a run's record keeps `MAX_STEP_LOG`. */
type ApplyOptions = { arrivedLive: boolean; receivedAt?: number; stepLogLimit?: number }

/** A transcript line before the envelope stamps its time and sequence. */
type StepDraft = Omit<AgentStepEntry, 'at' | 'seq'>

/** What a handler reads beside the record it writes. */
type HandlerContext = {
  /** The record as it stood before this envelope. */
  readonly record: AgentRunRecord
  readonly envelope: ResearchRunEvent
  readonly data: Record<string, unknown>
  readonly options?: ApplyOptions
  /** Append a transcript line to *target*; a line whose narration id is
   * already logged updates that line in place. */
  readonly appendStep: (target: AgentRunRecord, entry: StepDraft) => void
  /** Append an activity row to *target*, or update the row of its key. */
  readonly appendActivityStep: (target: AgentRunRecord, entry: StepDraft) => void
}

/** Applies one envelope of its type to *next*: the record with its cursor
 * already past the envelope. */
type CoreHandler = (next: AgentRunRecord, context: HandlerContext) => AgentRunRecord

/** The types this page warned about once: neither handled nor in the catalog. */
const warnedUnknownTypes = new Set<string>()

/**
 * Apply one envelope of a run's event stream to the run's record.
 *
 * The cursor moves for every envelope, a type known or not, so an unknown
 * type never stops the stream. A type the desk handles itself goes to its
 * handler in `CORE_HANDLERS`; any other type the server's catalog names
 * shows as its entry presents it; a type nobody names is counted.
 */
export function applyRunEnvelope(
  record: AgentRunRecord,
  envelope: ResearchRunEvent,
  options?: ApplyOptions,
): AgentRunRecord {
  // A progress frame is transient: it carries no sequence and no time, so it
  // moves neither the cursor nor the run's clock, and no replay repeats it.
  const stored = typeof envelope.sequence === 'number'
  // Replayed/duplicate frames must be no-ops (reconnects replay history).
  if (stored && envelope.sequence <= record.lastSequence) return record
  const next: AgentRunRecord = stored
    ? {
      ...record,
      lastSequence: envelope.sequence,
      // Every run event is progress — the stream carries no heartbeats — and
      // a child's work reaches the parent as its own events.
      lastProgressAt: newest(record.lastProgressAt, envelope.created_at),
    }
    : { ...record }
  if (stored && options?.arrivedLive && options.receivedAt !== undefined) {
    // The smallest (arrival - server time) seen is the clock skew plus the
    // fastest delivery: close enough for a seconds display.
    const offset = options.receivedAt - envelope.created_at
    next.clockOffsetSeconds = Math.min(record.clockOffsetSeconds ?? offset, offset)
  }
  const data = envelope.data ?? {}
  if (stored && record.progress) next.progress = progressAfterRow(record.progress, envelope, data)
  if (stored && record.liveAnswer) next.liveAnswer = liveAfterRow(record.liveAnswer, envelope.type)
  const context: HandlerContext = {
    record,
    envelope,
    data,
    options,
    appendStep,
    appendActivityStep,
  }
  // A snapshot rides the event that carries it, of any type, as the server
  // sets the run's from it; a child's row in this log carries the child's.
  const carried = envelope.type === CHILD_PROGRESS_EVENT ? undefined : snapshotOf(context.data)
  if (carried) {
    next.snapshot = next.snapshot?.budget && !carried.budget ? { ...carried, budget: next.snapshot.budget } : carried
    if (carried.phase) next.phase = carried.phase
  }
  // Own rows only: a type named like a member of every object has no handler.
  const handler = Object.hasOwn(CORE_HANDLERS, envelope.type) ? CORE_HANDLERS[envelope.type] : undefined
  const spec = handler ? undefined : eventSpec(envelope.type)
  const applied = handler
    ? handler(next, context)
    : spec ? applyPresentedEvent(next, context, spec) : noteUnknownEvent(next, envelope)
  if (record.status === 'queued' && applied.status !== 'queued') {
    delete applied.queuedSince
    applied.queuePosition = null
  }
  return stored ? withPersonWait(applied, envelope.created_at) : applied

  /** Bounded ordered append with narration UPSERT: a line carrying a
   * ``narrationId`` already in the log replaces that entry in place
   * (keeping its position and React key) rather than appending a
   * duplicate — the backend re-emits a stable narration id while it
   * updates the line (a `final: false` line and its final text) with fresh
   * sequences, which the sequence guard does not suppress. seq/at ride the
   * event envelope. */
  function appendStep(
    target: AgentRunRecord,
    entry: StepDraft,
  ): void {
    const arrival = options
      ? { arrivedLive: options.arrivedLive }
      : undefined
    const log =
      target.stepLog === record.stepLog
        ? [...record.stepLog]
        : target.stepLog
    if (entry.narrationId) {
      const existing = log.findIndex(
        (item) => item.narrationId === entry.narrationId,
      )
      if (existing !== -1) {
        // Update text/at in place; keep the original seq so the React
        // key is stable and the line does not jump to the bottom.
        log[existing] = {
          ...log[existing],
          ...entry,
          ...arrival,
          at: envelope.created_at,
          seq: log[existing].seq,
        }
        target.stepLog = log
        return
      }
    }
    log.push({
      ...entry,
      ...arrival,
      at: envelope.created_at,
      seq: envelope.sequence,
    })
    // The oldest steps leave the bounded log, counted: the log says how
    // many it hides, and the run's stored events still hold them.
    const hidden = log.length - (options?.stepLogLimit ?? MAX_STEP_LOG)
    target.stepLog = hidden > 0 ? log.slice(hidden) : log
    if (hidden > 0) target.stepLogHidden = (target.stepLogHidden ?? 0) + hidden
  }

  /** Consecutive probes/calls of the same semantic operation update one
   * transcript row. The run's event history keeps every literal query; the
   * timeline stays a readable status story rather than four identical
   * capability ids. */
  function appendActivityStep(
    target: AgentRunRecord,
    entry: StepDraft,
  ): void {
    const code = entry.activityOperationCode
    // An explicit activityKey upserts even without a code — otherwise
    // tool.finished would append a SECOND line instead of settling the
    // running one.
    if (!code && !entry.activityKey) {
      appendStep(target, entry)
      return
    }
    // The caller passes the per-invocation key; the phase-scoped
    // fallback only serves legacy entries without one.
    const activityKey =
      entry.activityKey
      ?? `${record.phase}:${code}:${entry.taskId ?? ''}`
    const log =
      target.stepLog === record.stepLog
        ? [...record.stepLog]
        : target.stepLog
    const existing = log.findIndex((item) => item.activityKey === activityKey)
    if (existing === -1) {
      appendStep(target, {
        ...entry,
        activityCount: entry.activityCount ?? 1,
        activityKey,
        // `at` moves to the settle time on finish; the creation time
        // stays here so a row's duration can be measured.
        startedAt: envelope.created_at,
      })
      return
    }
    log[existing] = {
      ...log[existing],
      ...entry,
      ...(options ? { arrivedLive: options.arrivedLive } : undefined),
      detail: entry.detail ?? log[existing].detail,
      label: entry.label ?? log[existing].label,
      activityOperationCode:
        entry.activityOperationCode ?? log[existing].activityOperationCode,
      activityCount:
          entry.activityCount ?? log[existing].activityCount ?? 1,
      activityKey,
      at: envelope.created_at,
      seq: log[existing].seq,
    }
    target.stepLog = log
  }
}

/** The later of two server times; a time that is not there changes nothing. */
function newest(current: number | undefined, time: number | undefined): number | undefined {
  return time === undefined ? current : current === undefined ? time : Math.max(current, time)
}

/** *run* after a stored row at *at*, as its waits for the person go: a wait
 * for an approval or an answer begins with the row that parks the run there,
 * and ends with the first row after which the run no longer waits. */
function withPersonWait(run: AgentRunRecord, at: number): AgentRunRecord {
  const waiting = personWaitStatus(run) !== undefined
  if (waiting && run.waitingSince === undefined) return { ...run, waitingSince: at }
  if (waiting || run.waitingSince === undefined) return run
  const { waitingSince, ...rest } = run
  return { ...rest, waitedSeconds: (run.waitedSeconds ?? 0) + Math.max(0, at - waitingSince) }
}

/** A type the server's catalog names and the desk has no handler for: the
 * row its entry presents, one per entity the entry names, or none. */
function applyPresentedEvent(
  next: AgentRunRecord,
  context: HandlerContext,
  spec: RunEventCatalogEntry,
): AgentRunRecord {
  const step = presentedStep(spec, context.data)
  if (step) context.appendActivityStep(next, step)
  return next
}

/** A type neither handled here nor named by the server's catalog: nothing
 * of it is applied, the run counts it, and the page warns once per type.
 * Its cursor moved like any other's, so the stream goes on. */
function noteUnknownEvent(next: AgentRunRecord, envelope: ResearchRunEvent): AgentRunRecord {
  if (!warnedUnknownTypes.has(envelope.type)) {
    warnedUnknownTypes.add(envelope.type)
    console.warn(
      `Run event type ${envelope.type} is neither handled by this page nor named by the server's catalog;`
        + ' its events are counted, not applied.',
    )
  }
  next.unknownEvents = (next.unknownEvents ?? 0) + 1
  return next
}

const CORE_HANDLERS: Readonly<Record<string, CoreHandler>> = {
  'inqtrix.run.queued': (next, { data, envelope }) => {
    next.status = 'queued'
    next.queuedSince = envelope.created_at
    next.queuePosition = numberField(data, 'queue_position') ?? null
    return next
  },
  'inqtrix.run.started': (next, { envelope }) => {
    next.status = 'running'
    next.startedAt ??= isoFromUnixSeconds(envelope.created_at)
    return next
  },
  'inqtrix.run.resumed': (next) => {
    // A resume starts another execution segment; the original start remains
    // the wall-clock anchor for the user's complete wait time.
    next.status = 'running'
    return next
  },
  'inqtrix.run.waiting': (next, { data }) => {
    const status = stringField(data, 'status')
    next.status =
      status === 'waiting_for_input'
        ? 'waiting_for_input'
        : status === 'waiting_for_children'
          ? 'waiting_for_children'
          : 'waiting_for_approval'
    return next
  },
  'inqtrix.run.completed': (next, { envelope }) => {
    next.status = 'completed'
    next.artifactsStale = true
    applyTerminalRunTime(next, envelope)
    next.stepLog = settleOpenKernelToolRows(next.stepLog, next.status)
    settleTodosOnCompletion(next)
    return next
  },
  'inqtrix.run.failed': (next, { data, envelope, record }) => {
    next.status = 'failed'
    next.artifactsStale = true
    // Structured error first (message + stable code), the legacy
    // bare-message field only as fallback — a typed failure like
    // iteration_limit must not degrade to an empty generic line.
    const parsedFailure = errorInfo(data.error)
    next.errorCode = parsedFailure.code ?? record.errorCode
    next.error =
      parsedFailure.message
      || stringField(data, 'message')
      || record.error
    applyTerminalRunTime(next, envelope)
    next.stepLog = settleOpenKernelToolRows(next.stepLog, next.status)
    return next
  },
  'inqtrix.run.cancelled': (next, { data, envelope, record }) => {
    next.status = 'cancelled'
    next.cancelReason = stringField(data, 'reason') || record.cancelReason
    next.artifactsStale = true
    applyTerminalRunTime(next, envelope)
    // A call the stop cut off is stopped with its run, never failed.
    next.stepLog = settleOpenKernelToolRows(next.stepLog, next.status)
    return next
  },
  // A segment's own snapshot of the run, and the companion row stored runs
  // kept before each event that carried one: the snapshot it carries is
  // already applied, as of every type.
  [BUDGET_EVENT]: (next, { data }) => {
    const budget = budgetReading(data)
    if (budget) next.snapshot = { ...next.snapshot, budget }
    return next
  },
  'inqtrix.run.snapshot': (next) => next,
  'inqtrix.agent.limit.decided': (next, { data }) => {
    // The run then completes with a partial answer; its end says so.
    if (stringField(data, 'choice') === 'partial') next.partialResult = true
    return next
  },

  // Two versions by the row's own: the second says where one declared phase
  // stands, the first (stored runs) named the run's one phase.
  'inqtrix.agent.phase.changed': (next, context) => (
    (context.envelope.schema_version ?? 1) >= 2 ? applyPhaseChange(next, context) : applyStoredPhase(next, context)
  ),

  'inqtrix.agent.approval.requested': (next, { appendStep, data, record }) => {
    next.approvalsStale = true
    // The transcript remembers WHAT was asked, not only the decision —
    // history shows the gate after it settled. Requests can re-emit
    // across segments, so the marker dedupes on its subject id.
    const approvalId = stringField(data, 'approval_id')
    if (
      approvalId
      && !record.stepLog.some(
        (item) =>
          item.kind === 'gate_requested' && item.approvalId === approvalId,
      )
    ) {
      appendStep(next, {
        approvalId,
        detail: stringField(data, 'kind') || undefined,
        kind: 'gate_requested',
      })
    }
    return next
  },
  'inqtrix.agent.approval.decided': (next, { appendStep, data, envelope, record }) => {
    next.approvalsStale = true
    const approvalId = stringField(data, 'approval_id')
    // Settle the LOCAL row immediately: a decision made elsewhere
    // (second tab, server auto-decide) otherwise keeps the gate card
    // mounted for the whole refetch round trip — on a degraded
    // transport that read as a stuck gate. The
    // refetched rows stay the truth; the merge never regresses.
    const decidedStatus = stringField(data, 'status')
    if (
      approvalId
      && (decidedStatus === 'approved'
        || decidedStatus === 'rejected'
        || decidedStatus === 'edited')
    ) {
      next.approvals = record.approvals.map((item) =>
        item.approvalId === approvalId && item.status === 'pending'
          ? { ...item, decidedAt: envelope.created_at, status: decidedStatus }
          : item)
    }
    // Decision marker for the transcript; the rows carry the content.
    appendStep(next, {
      approvalId: approvalId || undefined,
      kind: 'approval_decided',
      detail: stringField(data, 'status') || undefined,
    })
    return next
  },

  'inqtrix.agent.clarification.requested': (next, { appendStep, data, record }) => {
    next.clarificationsStale = true
    const clarificationId = stringField(data, 'clarification_id')
    if (
      clarificationId
      && !record.stepLog.some(
        (item) =>
          item.kind === 'gate_requested'
          && item.clarificationId === clarificationId,
      )
    ) {
      appendStep(next, {
        clarificationId,
        kind: 'gate_requested',
      })
    }
    return next
  },
  'inqtrix.node.model_resolution': (next, { data }) => {
    // Only the ANSWER-shaped nodes drive the chip — the
    // resolution of intake/critic/... is provenance noise here.
    const node = stringField(data, 'node')
    if (
      node !== 'agent_answer'
      && node !== 'agent_answer_light'
      && node !== 'agent_synthesis'
      && node !== 'agent_kernel'
    ) {
      return next
    }
    next.modelResolution = {
      model: stringField(data, 'model'),
      effort: stringField(data, 'effort'),
      tier: stringField(data, 'tier'),
      modelSource: stringField(data, 'model_source'),
    }
    return next
  },
  'inqtrix.agent.clarification.answered': (next, { appendStep, data, envelope, record }) => {
    next.clarificationsStale = true
    const clarificationId = stringField(data, 'clarification_id')
    // Same immediate local settle as approval.decided.
    if (clarificationId) {
      next.clarifications = record.clarifications.map((item) =>
        item.clarificationId === clarificationId
        && item.status === 'pending'
          ? { ...item, answeredAt: envelope.created_at, status: 'answered' }
          : item)
    }
    appendStep(next, {
      clarificationId: clarificationId || undefined,
      kind: 'clarification_answered',
    })
    return next
  },

  'inqtrix.agent.child.progress': applyChildProgress,

  'inqtrix.answer.draft': (next, { data, envelope }) => {
    // Run state, not an artifact row: the list reconcile replaces artifact
    // rows, and the draft stands beside the answer until it is ready.
    // A repeated draft (a redelivered segment) is the newer one.
    const draftId = stringField(data, 'draft_id')
    const artifactId = stringField(data, 'artifact_id')
    if (!draftId || !artifactId) return next
    const named = {
      draftId,
      artifactId,
      referenceLabels: stringListField(data, 'reference_labels') ?? [],
      createdAt: envelope.created_at,
    }
    if ((envelope.schema_version ?? 1) >= 2) {
      // The second version names the revision of the answer that holds the
      // text; the run hook reads it there (`draftRevisionToRead`).
      const revision = numberField(data, 'revision')
      if (revision === undefined) return next
      next.answerDraftRevision = { ...named, revision }
      return next
    }
    // A stored run of the first version carries the text in the event.
    const markdown = stringField(data, 'markdown')
    if (!markdown) return next
    next.answerDraft = { ...named, markdown }
    return next
  },

  'inqtrix.answer.started': (next, { data, envelope, record }) => {
    const artifactId = stringField(data, 'artifact_id')
    const publicationId = stringField(data, 'publication_id')
    if (!artifactId || !publicationId) return next
    const existing = record.artifacts[artifactId]
    next.artifacts = {
      ...record.artifacts,
      [artifactId]: {
        artifactId,
        kind: 'answer',
        title: existing?.title ?? 'Antwort',
        status: 'writing',
        revision: existing?.revision ?? 1,
        updatedBy: 'agent',
        refsCount: existing?.refsCount ?? 0,
        createdAt: existing?.createdAt ?? envelope.created_at,
        updatedAt: envelope.created_at,
        contentMarkdown: '',
        refs: existing?.refs,
        revisions: existing?.revisions,
        publicationId,
        publicationNeedsReconcile: true,
        // The labels the finished answer cites, known to the server
        // when its publication starts. With them the answer renders its
        // citations linked from the start; without them the whole body
        // was rewritten the moment the references landed, which reads
        // as the message being re-inserted.
        publicationRefLabels: stringListField(data, 'reference_labels'),
      },
    }
    next.artifactOrder = record.artifactOrder.includes(artifactId)
      ? record.artifactOrder
      : [...record.artifactOrder, artifactId]
    next.artifactsStale = false
    return next
  },

  'inqtrix.answer.ready': settleAnswer,
  'inqtrix.answer.interrupted': settleAnswer,

  'inqtrix.agent.artifact.created': applyArtifactSignal,
  'inqtrix.agent.artifact.updated': applyArtifactSignal,
  'inqtrix.agent.artifact.edit_conflict': applyArtifactSignal,

  'inqtrix.agent.canvas_context.attached': (next, { data }) => {
    // The durable record of the submission's canvas comments —
    // rebuilt identically on live delivery and replay.
    const contextArtifactId = stringField(data, 'artifact_id')
    if (!contextArtifactId) return next
    const rawComments = Array.isArray(data.comments) ? data.comments : []
    next.canvasContextMeta = {
      artifactId: contextArtifactId,
      revision: numberField(data, 'revision') ?? 1,
      comments: rawComments.flatMap((item) => {
        if (typeof item !== 'object' || item === null) return []
        const record = item as Record<string, unknown>
        return [
          {
            comment:
              typeof record.comment === 'string' ? record.comment : '',
            quotePreview:
              typeof record.quote_preview === 'string'
                ? record.quote_preview
                : '',
          },
        ]
      }),
    }
    return next
  },

  'inqtrix.agent.requirement.attached': (next, { data, record }) => {
    // Emitted once, when the run's first segment starts — rebuilt
    // identically on live delivery and replay. A part that is not
    // whole is not shown: half a rule name is no record. Dropping it
    // is said once per event, so a server sending broken parts shows.
    const rawRules = Array.isArray(data.rules) ? data.rules : []
    const rules = rawRules.flatMap((item) => {
      if (typeof item !== 'object' || item === null) return []
      const part = item as Record<string, unknown>
      const templateId = asString(part.template_id)
      const label = asString(part.label)
      const revision = asFiniteNumber(part.revision)
      // Optional: a part stored before titles were kept carries none.
      const title = asString(part.title)
      return templateId && label && revision !== undefined
        ? [{ label, revision, templateId, ...(title ? { title } : {}) }]
        : []
    })
    if (rules.length < rawRules.length) {
      console.warn(
        `Run ${record.runId}: requirement.attached carries ${rawRules.length - rules.length}`
          + ' rule part(s) that are not whole; the transcript line leaves them out.',
        rawRules,
      )
    }
    next.requirementMeta = {
      freeTextChars: numberField(data, 'free_text_chars') ?? null,
      review: stringField(data, 'review'),
      rules,
    }
    return next
  },

  'inqtrix.agent.tool.started': applyToolRow,
  'inqtrix.agent.tool.finished': applyToolRow,

  'inqtrix.operation.progress': applyProgressFrame,

  // The live text: frames of the text the run's model writes, a gap where
  // the text of an attempt could not reach this viewer whole, and the stream
  // that cannot read the live channel. Transient, like progress; the gap and
  // the degraded stream carry their fields in the frame itself.
  'inqtrix.answer.delta': (next, { data }) => {
    next.liveAnswer = applyAnswerFrame(next.liveAnswer, data)
    // The frame's own time: when the server received its text.
    next.lastProgressAt = newest(next.lastProgressAt, numberField(data, 'received_at'))
    return next
  },
  'inqtrix.stream.gap': (next, { envelope }) => {
    const gap = envelope as unknown as Record<string, unknown>
    if (gap.scope === 'live') next.liveAnswer = applyLiveGap(next.liveAnswer, gap)
    return next
  },
  'inqtrix.stream.degraded': (next) => {
    next.liveAnswer = liveDegraded(next.liveAnswer)
    return next
  },

  'inqtrix.agent.todo.updated': (next, { data }) => {
    // The kernel's task list replaces itself wholesale per event; the
    // checklist block renders run.todos, so no step row is appended.
    const todos = Array.isArray(data.todos) ? data.todos : []
    next.todos = todos
      .filter((item): item is Record<string, unknown> =>
        typeof item === 'object' && item !== null)
      .map((item) => ({
        content: asString(item.content) ?? '',
        status: asString(item.status) ?? '',
      }))
      .filter((item) => item.content !== '')
    return next
  },

  'inqtrix.agent.tool_limit.reached': (next, { appendStep, data }) => {
    // The one silent hard stop: the backend rejects the batch without
    // any narration — without this notice the run just "ends".
    appendStep(next, {
      current: numberField(data, 'attempted'),
      kind: 'notice',
      noticeCode: 'tool_limit',
      total: numberField(data, 'limit'),
    })
    return next
  },

  'inqtrix.agent.citation.validation': (next, { appendStep, data }) => {
    // Unknown labels and unreadable brackets are both what was marked.
    const labels = [data.unknown_labels, data.malformed_brackets].flatMap((list) => (
      Array.isArray(list)
        ? list.map((item) => asString(item) ?? '').filter(Boolean)
        : []
    ))
    appendStep(next, {
      detail: labels.join(', ') || undefined,
      kind: 'notice',
      noticeCode: 'citation_validation',
      status: stringField(data, 'status') || undefined,
    })
    return next
  },

  'inqtrix.agent.sufficiency.judged': (next, { appendStep, data }) => {
    // Only the NEGATIVE verdict is user-relevant (the gaps steer the
    // next searches); a covered verdict is followed by the answer
    // itself, and error markers are internal.
    const coverage = stringField(data, 'coverage')
    const nudged = data.nudge === true
    if (!nudged || !coverage || coverage === 'covered') return next
    // `missing` is the judge's own steering text for the model's next
    // searches — English, with internal ids and character ranges; the
    // row carries the server's fact only (how many sources the model
    // started and has not finished; absent from older servers: none).
    // Every verdict of the run updates ONE row in place.
    appendStep(next, {
      current: numberField(data, 'open_continuations') ?? 0,
      kind: 'notice',
      narrationId: SUFFICIENCY_NOTICE_ID,
      noticeCode: 'sufficiency_gap',
    })
    return next
  },

  'inqtrix.agent.review.findings': (next, { appendStep, data, envelope }) => {
    // The review's substance as its own type: the passages it objected
    // to, sent before the revision call, and the findings the revision
    // left standing, sent after it. Data only: each row and the live
    // line are worded from the desk's texts (`reviewRowText`,
    // `activityText`). Stored runs carried both as activity rows, which
    // show as the server's catalog presents them.
    const findings = reviewFindings(data)
    if (findings) {
      const findingCount = Array.isArray(data.findings) ? data.findings.length : findings.length
      // The live line names the findings while the revision runs.
      next.activity = { kind: 'deep_review_findings', detail: '', findingCount, at: envelope.created_at }
      appendStep(next, { activityKind: 'deep_review_findings', findingCount, findings, kind: 'activity' })
    }
    const unapplied = unappliedFindings(data)
    if (unapplied) {
      const revisionState = stringField(data, 'revision') === 'partially_discarded'
        ? 'partially_discarded'
        : 'discarded'
      next.activity = { kind: 'critic_revision_discarded', detail: '', revisionState, at: envelope.created_at }
      appendStep(next, { activityKind: 'critic_revision_discarded', kind: 'activity', revisionState, unapplied })
    }
    return next
  },

  'inqtrix.agent.outcome': (next, { data }) => {
    // The run's own account of how its review ended. The last record
    // wins: a redelivered segment repeats it under the same id. It is
    // run state, never a step row — the step log is bounded, and the
    // recap must not lose the record to that bound.
    const outcome = runOutcome(data)
    if (outcome) next.outcome = outcome
    return next
  },

  'inqtrix.agent.narration': (next, { appendStep, data, envelope }) => {
    // The row's version decides, never the shape of its payload. In the
    // second version a runtime line names its template with its parameters
    // and the line's language, and the desk words it (`narrationText`);
    // the model's own lines of it, and every row of the first version,
    // carry their prose and show it as it is.
    const templated = (envelope.schema_version ?? 1) >= 2 && !PROSE_NARRATION_KINDS.has(stringField(data, 'kind'))
    const text = templated ? '' : stringField(data, 'text')
    const templateKey = templated ? stringField(data, 'template_key') : ''
    if (text || templateKey) {
      appendStep(next, {
        detail: stringField(data, 'kind') || undefined,
        kind: 'narration',
        narrationId: stringField(data, 'narration_id') || undefined,
        // Still being written: the run line names what this step does.
        open: data.final === false ? true : undefined,
        phase: stringField(data, 'phase') || undefined,
        text: text || undefined,
        templateKey: templateKey || undefined,
        params: templateKey ? narrationParams(data.params) : undefined,
        language: stringField(data, 'language') || undefined,
        related: relatedKeys(data.related),
      })
    }
    return next
  },

  // A retired mission event of a stored run (`RETIRED_AGENT_EVENT_TYPES`):
  // the plain line it shows. The plan and task rows behind it are no longer
  // read, so every line carries what its event said.
  'inqtrix.agent.plan.proposed': applyRetiredPlan,
  'inqtrix.agent.plan.revised': applyRetiredPlan,
  'inqtrix.agent.task.started': (next, { appendStep, data }) => {
    const taskId = stringField(data, 'task_id')
    if (!taskId) return next
    const title = stringField(data, 'title')
    appendStep(next, { kind: 'task_started', taskId, ...(title ? { title } : {}) })
    return next
  },
  'inqtrix.agent.task.cancel_requested': (next, { data, record }) => {
    // The request lands on the task's start line; its outcome line
    // follows once the task settled.
    const taskId = stringField(data, 'task_id')
    const log = next.stepLog === record.stepLog
      ? [...record.stepLog]
      : next.stepLog
    const index = log.findLastIndex(
      (item) => item.kind === 'task_started' && item.taskId === taskId,
    )
    if (!taskId || index === -1) return next
    log[index] = {
      ...log[index],
      status: stringField(data, 'status') === 'cancelled' ? 'cancelled' : 'cancel_requested',
    }
    next.stepLog = log
    return next
  },
  'inqtrix.agent.task.finished': applyRetiredTaskEnd,
  'inqtrix.agent.task.failed': applyRetiredTaskEnd,
  'inqtrix.agent.patch.proposed': (next) => {
    // The run's artifacts are read again; the patch itself has no
    // surface any more.
    next.artifactsStale = true
    return next
  },
}

const PHASE_CHANGED_EVENT = 'inqtrix.agent.phase.changed'

const PHASE_STATES: ReadonlySet<string> = new Set(['active', 'done', 'failed', 'skipped', 'stopped'])
const CHILD_COUNTS = ['rounds', 'queries', 'sources', 'claims'] as const

/** The run's snapshot an event carries; none where its payload holds none. */
function snapshotOf(data: Record<string, unknown>): ResearchRunSnapshot | undefined {
  const snapshot = data.snapshot
  return snapshot && typeof snapshot === 'object' && !Array.isArray(snapshot)
    ? snapshot as ResearchRunSnapshot
    : undefined
}

/** A change of one declared phase (`phase.changed` in its second version): the
 * phase's entry takes the row's state and counts; one that becomes active
 * keeps the row's sequence, which orders the running phases. */
function applyPhaseChange(next: AgentRunRecord, { data, envelope, record }: HandlerContext): AgentRunRecord {
  const phaseId = stringField(data, 'phase_id')
  const state = stringField(data, 'state')
  if (!phaseId || !PHASE_STATES.has(state)) return next
  const phases = record.phases ?? []
  const previous = phases.find((entry) => entry.phase_id === phaseId)
  const entry: AgentPhaseEntry = {
    phase_id: phaseId,
    state: state as AgentPhaseEntry['state'],
    count: numberField(data, 'count') ?? null,
    total: numberField(data, 'total') ?? null,
    started_at: numberField(data, 'started_at') ?? null,
    finished_at: numberField(data, 'finished_at') ?? null,
    ...(state === 'active'
      ? { openedSeq: envelope.sequence }
      : previous?.openedSeq !== undefined ? { openedSeq: previous.openedSeq } : {}),
  }
  next.phases = previous
    ? phases.map((item) => (item.phase_id === phaseId ? entry : item))
    : [...phases, entry]
  return next
}

/** A stored run's phase row (`phase.changed` in its first version): the run's
 * one phase, and its heading in the transcript. */
function applyStoredPhase(next: AgentRunRecord, { appendStep, data, record }: HandlerContext): AgentRunRecord {
  const phase = stringField(data, 'phase')
  if (phase) {
    next.phase = phase
    // A segment restart re-enters the phase it left; a second
    // AUSFÜHRUNG heading under the first says nothing new.
    const lastPhaseEntry = [...record.stepLog]
      .reverse()
      .find((item) => item.kind === 'phase')
    if (lastPhaseEntry?.phase !== phase) {
      appendStep(next, { kind: 'phase', phase })
    }
  }
  return next
}

/** The counts a child's change of a phase carries; none where it carries none. */
function childCounts(data: Record<string, unknown>): AgentChildCounts | undefined {
  const counts = recordField(data, 'counts')
  if (!counts) return undefined
  const known = CHILD_COUNTS.flatMap((key) => {
    const value = numberField(counts, key)
    return value === undefined ? [] : [[key, value] as const]
  })
  return known.length > 0 ? Object.fromEntries(known) : undefined
}

function applyChildProgress(
  next: AgentRunRecord,
  { data, envelope, record }: HandlerContext,
): AgentRunRecord {
  const childRunId = stringField(data, 'child_run_id')
  const taskId = stringField(data, 'task_id')
  if (!childRunId) return next
  const previousChild = record.children[childRunId]
  const snapshot = mergeResearchSnapshot(
    previousChild?.snapshot,
    data.event_type === BUDGET_EVENT ? { budget: budgetReading(data) } : data.snapshot,
  )
  // The child's place in the tree: the parent's call its branch hangs at,
  // and the runs from the parent's child down to this one.
  const parentInvocationId = stringField(data, 'parent_invocation_id') || previousChild?.parentInvocationId
  const path = Array.isArray(data.path) ? asStringArray(data.path) : previousChild?.path
  const runStatus = stringField(data, 'run_status') || previousChild?.runStatus
  const currentNode = stringField(data, 'current_node') || previousChild?.currentNode
  const message = stringField(data, 'message') || previousChild?.message
  const parsedError = errorInfo(data.error)
  const error = parsedError.message || previousChild?.error
  const errorCode = parsedError.code || previousChild?.errorCode
  const metrics = recordField(data, 'metrics') ?? previousChild?.metrics
  const attempt = numberField(data, 'attempt') ?? previousChild?.attempt
  const updatedAt = numberField(data, 'updated_at') ?? envelope.created_at
  const childEvent = stringField(data, 'event_type')
  const childStartedAt = previousChild?.startedAt ?? envelope.created_at
  const researchQuestion = stringField(data, 'research_question') || previousChild?.researchQuestion
  // A delegated child's outcome record: how its review ended, in the
  // server's bounded summary.
  const outcome = childEvent === 'inqtrix.agent.outcome'
    ? childOutcome(data) ?? previousChild?.outcome
    : previousChild?.outcome
  // A stop asked for the child stays apart from its end: the request
  // arrives first, the terminal event later.
  const cancelRequested = previousChild?.cancelRequested === true
    || childEvent === 'inqtrix.run.cancel_requested'
  // A grounded knowledge answer is the child's unit of visible
  // progress: one arrives every 20-60 s during execution. Counting
  // them turns "the same line for twenty minutes" into a number
  // that moves — the difference between "working" and "hung".
  const checkedAnswers = (previousChild?.checkedAnswers ?? 0)
    + (childEvent === 'inqtrix.knowledge.grounding.checked' ? 1 : 0)
  // A kernel role child's settled step: its tool's name and the
  // server's call count. Only that event carries them; every other
  // projection keeps the last ones.
  const isToolStep = childEvent === 'inqtrix.agent.tool.finished'
  const lastTool = isToolStep
    ? (stringField(data, 'tool') || previousChild?.lastTool)
    : previousChild?.lastTool
  const toolCalls = isToolStep
    ? (numberField(data, 'tool_calls') ?? previousChild?.toolCalls)
    : previousChild?.toolCalls
  // A change of one of the child's phases counts the child's rounds,
  // searches, sources and statements; every other projection keeps them.
  const counts = childEvent === PHASE_CHANGED_EVENT
    ? childCounts(data) ?? previousChild?.counts
    : previousChild?.counts
  // The phase the child runs, as its change of a phase names it: a phase that
  // becomes active is it, and the end of that phase clears it.
  const changedPhase = childEvent === PHASE_CHANGED_EVENT ? stringField(data, 'phase_id') : ''
  const phase = !changedPhase
    ? previousChild?.phase
    : stringField(data, 'state') === 'active'
      ? changedPhase
      : changedPhase === previousChild?.phase ? undefined : previousChild?.phase
  next.children = {
    ...record.children,
    [childRunId]: {
      childRunId,
      taskId: taskId || previousChild?.taskId || '',
      ...(parentInvocationId ? { parentInvocationId } : {}),
      ...(researchQuestion ? { researchQuestion } : {}),
      ...(path ? { path } : {}),
      ...(snapshot ? { snapshot } : {}),
      ...(runStatus ? { runStatus } : {}),
      ...(currentNode ? { currentNode } : {}),
      ...(message ? { message } : {}),
      ...(metrics ? { metrics } : {}),
      ...(attempt !== undefined ? { attempt } : {}),
      ...(lastTool ? { lastTool } : {}),
      ...(toolCalls !== undefined ? { toolCalls } : {}),
      startedAt: childStartedAt,
      ...(outcome ? { outcome } : {}),
      ...(cancelRequested ? { cancelRequested } : {}),
      ...(checkedAnswers > 0 ? { checkedAnswers } : {}),
      ...(counts ? { counts } : {}),
      ...(phase ? { phase } : {}),
      ...(error ? { error } : {}),
      ...(errorCode ? { errorCode } : {}),
      updatedAt,
    },
  }
  // A child parking on a human decision blocks the whole delegation,
  // and its approval/clarification rows live under the CHILD run id —
  // flag them for the parent's control loop so the composer tray can
  // offer the gate. Only the transition flags: while
  // the child stays parked, further progress events must not refetch.
  if (
    runStatus !== undefined
    && isGateAgentRun(runStatus as ResearchRunStatus)
    && previousChild?.runStatus !== runStatus
  ) {
    const gates = record.childGates[childRunId]
    next.childGates = {
      ...record.childGates,
      [childRunId]: {
        approvals: gates?.approvals ?? [],
        clarifications: gates?.clarifications ?? [],
        ...(gates?.question ? { question: gates.question } : {}),
        stale: true,
      },
    }
  }
  return next
}

function settleAnswer(
  next: AgentRunRecord,
  { data, envelope, record }: HandlerContext,
): AgentRunRecord {
  const artifactId = stringField(data, 'artifact_id')
  const publicationId = stringField(data, 'publication_id')
  const existing = artifactId ? record.artifacts[artifactId] : undefined
  if (!artifactId || !existing || existing.publicationId !== publicationId) {
    return next
  }
  next.artifacts = {
    ...record.artifacts,
    [artifactId]: {
      ...existing,
      status: envelope.type === 'inqtrix.answer.ready' ? 'ready' : 'interrupted',
      publicationId: undefined,
      publicationNeedsReconcile: true,
      updatedAt: envelope.created_at,
    },
  }
  // Ready refetches the canonical body + references. Interrupted also
  // refetches so a checkpointed partial artifact can be recovered.
  next.artifactsStale = true
  return next
}

function applyArtifactSignal(
  next: AgentRunRecord,
  { data, envelope, options, record }: HandlerContext,
): AgentRunRecord {
  // Kernel answer persistence happens immediately before the common
  // answer publication. Fetching its already-complete row here would
  // flash the full body and then clear it again on answer.started.
  // Terminal events still force a reconciliation if publication fails.
  if (
    stringField(data, 'kind') === 'answer'
    && !['cancelled', 'completed', 'failed'].includes(record.status)
  ) {
    return next
  }
  // Signal only: the cached row must NOT adopt the event's
  // revision — a bumped revision over the OLD body would defeat the
  // list-refetch staleness check and let a user edit of stale text
  // pass the server's expected_revision gate, silently overwriting
  // the newer body.
  // edit_conflict rides the same refetch: the agent preserved the
  // user's text and appended its update, so the canvas reloads the
  // reconciled memo instead of the user's stale local copy.
  // Document writes also land as the turn's file chip. The
  // conflict marker is excluded — its resolving write emits its own
  // updated event; a user PUT carries no kind and never chips.
  if (envelope.type !== 'inqtrix.agent.artifact.edit_conflict') {
    const touchedKind = stringField(data, 'kind')
    const touchedId = stringField(data, 'artifact_id')
    if (touchedId && (touchedKind === 'memo' || touchedKind === 'deliverable')) {
      const touched = [...record.touchedArtifacts]
      const existing = touched.findIndex(
        (item) => item.artifactId === touchedId,
      )
      const previous = existing === -1 ? undefined : touched[existing]
      const touchedTitle = stringField(data, 'title') || previous?.title
      const touchedArrived = previous?.arrivedLive ?? options?.arrivedLive
      const touchedRevision =
        numberField(data, 'revision') ?? previous?.revision ?? 1
      // The turn diff's `from` side is the revision BEFORE the
      // run's FIRST touch; revisions increment by one, so the
      // event's from_revision (or revision-1 when the event does
      // not carry that field) is exact on the first touch and
      // sticky afterwards.
      const touchedFrom =
        previous?.fromRevision
        ?? numberField(data, 'from_revision')
        ?? touchedRevision - 1
      // Accumulate the server-counted delta; one number-less
      // contributor makes the whole sum honestly unknown.
      const eventAdded = numberField(data, 'lines_added')
      const eventRemoved = numberField(data, 'lines_removed')
      const summable =
        eventAdded !== undefined
        && eventRemoved !== undefined
        && (previous === undefined
          || (previous.linesAdded !== undefined
            && previous.linesRemoved !== undefined))
      const entry: AgentTouchedArtifact = {
        artifactId: touchedId,
        kind: touchedKind,
        revision: touchedRevision,
        fromRevision: touchedFrom,
        created:
          previous?.created
          ?? (envelope.type === 'inqtrix.agent.artifact.created'),
        at: envelope.created_at,
        ...(summable
          ? {
            linesAdded: (previous?.linesAdded ?? 0) + eventAdded,
            linesRemoved: (previous?.linesRemoved ?? 0) + eventRemoved,
          }
          : {}),
        ...(touchedTitle !== undefined ? { title: touchedTitle } : {}),
        ...(touchedArrived !== undefined
          ? { arrivedLive: touchedArrived }
          : {}),
      }
      if (existing === -1) touched.push(entry)
      else touched[existing] = entry
      next.touchedArtifacts = touched
    }
  }
  next.artifactsStale = true
  return next
}

/** Older rows carry the invocation id only in their payload. */
export function toolInvocationId(event: ResearchRunEvent): string {
  const data = event.data ?? {}
  return event.invocation_id || stringField(data, 'invocation_id') || stringField(data, 'tool_call_id')
}

function applyToolRow(
  next: AgentRunRecord,
  { appendActivityStep, data, envelope, record }: HandlerContext,
): AgentRunRecord {
  // Kernel ReAct-loop tool events ride the ONE activity-step
  // protocol: started appends a running row,
  // finished settles THAT row via the shared activityKey upsert.
  // A tool whose descriptor hides it shows no row: the planner's list
  // travels as todo.updated -> run.todos (the checklist block), and a
  // question parks the run (clarification rows are the story there).
  // The register holds the server's descriptors before a run's events
  // apply: they arrive with the capabilities the desk waits for.
  const started = envelope.type === 'inqtrix.agent.tool.started'
  // A finished call of schema version 2 names how it ended (`outcome`), where
  // its last frame stood and what its result counted; version 1 its status.
  const version2 = !started && envelope.schema_version === 2
  const callId = toolInvocationId(envelope)
  const previousStep = callId
    ? record.stepLog.find((item) => item.activityKey === `tool:${callId}`)
    : undefined
  const tool = stringField(data, 'tool')
    || (!started ? previousStep?.activityOperationCode ?? '' : '')
  // finished settles by call id even when the ToolMessage lost its
  // name. An anonymous orphan has no display identity; in particular,
  // a suppressed workplan update must not become a new search row.
  if (!tool) {
    return next
  }
  if (isHiddenOperation(tool)) {
    return next
  }
  // A tool nobody describes keeps its name as the row's label, so it
  // never hides behind a guess.
  const label = describeOperation(tool) ? undefined : tool
  // Phase-free key: the call id IS the identity — a phase flip
  // between started and finished must still settle the same row.
  const activityKey = `tool:${callId || tool}`
  const detail = started
    ? toolArgsPreviewText(stringField(data, 'args_preview'))
    : record.stepLog.find((item) => item.activityKey === activityKey)
      ?.detail
  const finished = stringField(data, 'status')
  const outcome = stringField(data, 'outcome')
  const status = started
    ? 'running'
    : version2
      ? outcomeStatus(outcome)
      : finished === 'error'
        ? 'failed'
        : STOPPED_CALL_STATUSES.has(finished)
          ? 'cancelled'
          : 'completed'
  next.activity = {
    kind: 'searching',
    detail: detail || '',
    label,
    status,
    operationCode: tool,
    count: 1,
    at: envelope.created_at,
  }
  const todoIndex = started ? numberField(data, 'todo_index') : undefined
  const artifactId = started ? stringField(data, 'artifact_id') : ''
  appendActivityStep(next, {
    activityKey,
    activityKind: 'searching',
    activityOperationCode: tool,
    detail: detail || undefined,
    kind: 'activity',
    label,
    status,
    ...(callId ? { invocationId: callId } : {}),
    ...(!started ? { finishedSeq: envelope.sequence } : {}),
    ...(todoIndex !== undefined ? { todoIndex } : {}),
    ...(artifactId ? { artifactId } : {}),
    ...(version2 ? callEnd(data, outcome) : {}),
  })
  return next
}

/** How a call's stored end of schema version 2 reads on its row: done, also
 * with an empty result; stopped; declined; of unknown effect, where it may
 * already have worked (cut off by a stop, not repeated after a restart, or
 * with an invalid result after its effect); or failed, by the code of its
 * failure. Only a failure is a failure. */
function outcomeStatus(outcome: string): string {
  if (outcome === 'ok' || outcome === 'empty') return 'completed'
  if (outcome === 'outcome_unknown') return 'unknown'
  return outcome === 'cancelled' || outcome === 'declined' ? outcome : 'failed'
}

/** The end numbers of a call's stored end of schema version 2: where its
 * last frame stood, and what its result counted. */
function callEnd(data: Record<string, unknown>, outcome: string): Partial<AgentStepEntry> {
  const position = recordField(data, 'final_progress') ?? {}
  const current = numberField(position, 'done')
  const total = numberField(position, 'total')
  const unit = stringField(position, 'unit')
  const facts = countsField(data, 'result_facts')
  return {
    outcome,
    ...(current !== undefined ? { current } : {}),
    ...(total !== undefined ? { total } : {}),
    ...(unit ? { unit } : {}),
    ...(Object.keys(facts).length > 0 ? { facts } : {}),
  }
}

/**
 * Apply one progress frame (`inqtrix.operation.progress`): the newest state
 * of one scope, kept under the run it comes from, its scope and the scope's
 * id. Within one segment and attempt an older frame stays behind the newer
 * one; a frame of a new pair begins a new epoch of its run, takes any `seq`
 * and drops the run's frames of the old one. A call whose stored end arrived
 * takes no later frame. A frame that changes nothing leaves the record as it
 * was.
 */
function applyProgressFrame(
  next: AgentRunRecord,
  { data, envelope, record }: HandlerContext,
): AgentRunRecord {
  const runId = envelope.run_id
  const scope = stringField(data, 'scope')
  const scopeId = stringField(data, 'scope_id')
  const seq = numberField(data, 'seq')
  if (!runId || !scope || !scopeId || seq === undefined) return record
  const key = progressKey(runId, scope, scopeId)
  const epoch = progressEpoch(envelope)
  const progress = record.progress ?? {}
  const existing = progress[key]
  if (existing?.ended || (existing?.epoch === epoch && seq <= existing.seq)) return record
  const kept: Record<string, AgentProgressEntry> = {}
  for (const [other, entry] of Object.entries(progress)) {
    if (entry.runId !== runId || entry.epoch === epoch) kept[other] = entry
  }
  // A frame of a run below the record's own names that run's parent: the
  // row of the record's child it belongs to is found through it.
  const parentRunId = envelope.parent_run_id ?? undefined
  const frame = progressFrame(data)
  const liveness = recordField(data, 'liveness')
  const budget = budgetReading(liveness && recordField(liveness, 'budget'))
    ?? (existing?.epoch === epoch ? existing.budget : undefined)
  kept[key] = {
    runId, ...(parentRunId ? { parentRunId } : {}), scope, scopeId, epoch, seq, open: true, frame, ...(budget ? { budget } : {}),
  }
  next.progress = kept
  // The frame's own time: the last provider attempt of its scope, where the
  // host counted one. A frame replayed on reconnect keeps its old time.
  next.lastProgressAt = newest(next.lastProgressAt, frame.liveness?.lastAttemptAt)
  return next
}

/**
 * The progress of a run after a stored row: the row is news of the run it
 * is about, the record's own run or, for a child's projected row, the child.
 * The end of the run ends every scope. A row of a new segment or attempt
 * begins a new epoch of its run and drops the run's frames of the old one.
 * The run's model turn ends with a row that means its end
 * (`MODEL_TURN_ENDS`); a child's projected row, the only news of the child,
 * ends the child's turn. A newer frame of the same epoch opens a turn again.
 * A call's stored end ends its scope for good, by the call the envelope names.
 */
function progressAfterRow(
  progress: Readonly<Record<string, AgentProgressEntry>>,
  envelope: ResearchRunEvent,
  data: Record<string, unknown>,
): Readonly<Record<string, AgentProgressEntry>> | undefined {
  if (TERMINAL_RUN_EVENTS.has(envelope.type)) return undefined
  const child = envelope.type === CHILD_PROGRESS_EVENT
  const runId = child ? stringField(data, 'child_run_id') : envelope.run_id
  const epoch = envelope.segment_id ? progressEpoch(envelope) : undefined
  const turn = progressKey(runId, 'run', MODEL_TURN_SCOPE_ID)
  const endsTurn = child || MODEL_TURN_ENDS.has(envelope.type)
  const kept: Record<string, AgentProgressEntry> = {}
  for (const [key, entry] of Object.entries(progress)) {
    if (epoch && entry.runId === runId && entry.epoch !== epoch) continue
    kept[key] = endsTurn && key === turn && entry.open ? { ...entry, open: false } : entry
  }
  const callId = envelope.type === 'inqtrix.agent.tool.finished'
    ? toolInvocationId(envelope)
    : ''
  if (callId) {
    const key = progressKey(runId, 'invocation', callId)
    kept[key] = {
      ...(kept[key] ?? {
        runId, scope: 'invocation', scopeId: callId, epoch: epoch ?? '', seq: 0, frame: { facts: {}, latest: [] },
      }),
      open: false,
      ended: true,
    }
  }
  return kept
}

/** The pair a frame's `seq` counts within: its segment and its attempt. */
function progressEpoch(envelope: ResearchRunEvent): string {
  return `${envelope.segment_id ?? ''}|${envelope.attempt ?? ''}`
}

/** A frame's payload as the desk keeps it: what the row words, never an id
 * of a reference. */
function progressFrame(data: Record<string, unknown>): AgentProgressFrame {
  const operationId = stringField(data, 'operation_id')
  const stage = stringField(data, 'stage')
  const done = numberField(data, 'done')
  const total = numberField(data, 'total')
  const unit = stringField(data, 'unit')
  const liveness = recordField(data, 'liveness')
  const providerCalls = liveness ? numberField(liveness, 'provider_calls') : undefined
  const capacitySince = liveness?.waiting_for === 'capacity' ? numberField(liveness, 'waiting_since') : undefined
  const lastAttemptAt = liveness ? numberField(liveness, 'last_attempt_at') : undefined
  return {
    ...(operationId ? { operationId } : {}),
    ...(stage ? { stage } : {}),
    ...(done !== undefined ? { done } : {}),
    ...(total !== undefined ? { total } : {}),
    ...(unit ? { unit } : {}),
    facts: countsField(data, 'facts'),
    latest: (Array.isArray(data.latest) ? data.latest : []).flatMap((item) => {
      if (typeof item !== 'object' || item === null) return []
      const ref = item as Record<string, unknown>
      return [{ kind: asString(ref.kind) ?? '', title: asString(ref.title) ?? '' }]
    }),
    ...(liveness && providerCalls !== undefined
      ? {
        liveness: {
          providerCalls,
          retries: numberField(liveness, 'retries') ?? 0,
          ...(capacitySince !== undefined ? { capacitySince } : {}),
          ...(lastAttemptAt !== undefined ? { lastAttemptAt } : {}),
        },
      }
      : {}),
  }
}

/** The counts of a payload's map, by key; a value that is no number is left out. */
function countsField(data: Record<string, unknown>, key: string): Record<string, number> {
  return Object.fromEntries(
    Object.entries(recordField(data, key) ?? {}).flatMap(([name, value]) => {
      const count = asFiniteNumber(value)
      return count === undefined ? [] : [[name, count]]
    }),
  )
}

function applyRetiredPlan(
  next: AgentRunRecord,
  { appendStep, data, envelope }: HandlerContext,
): AgentRunRecord {
  appendStep(next, {
    // A revised plan could arrive auto-approved; the line says so.
    autoApproved:
      envelope.type === 'inqtrix.agent.plan.revised'
      && Boolean(data.auto_approved),
    kind: 'plan',
    version: numberField(data, 'version'),
  })
  return next
}

function applyRetiredTaskEnd(
  next: AgentRunRecord,
  { appendStep, data, envelope }: HandlerContext,
): AgentRunRecord {
  const taskId = stringField(data, 'task_id')
  if (!taskId) return next
  const failed =
    envelope.type === 'inqtrix.agent.task.failed'
    || stringField(data, 'status') === 'failed'
  // The task's own outcome, never a blanket "done": skipped,
  // cancelled and insufficient evidence each say what happened.
  const status = stringField(data, 'status') || (failed ? 'failed' : 'completed')
  // Settle any still-open activity rows of the task: a retry notice
  // or a hard-aborted invocation must not stay "running" forever in
  // the protocol once the task itself concluded.
  const settled = status === 'completed' || status === 'skipped' ? 'completed' : 'failed'
  const isOpenRow = (item: AgentStepEntry) =>
    item.kind === 'activity'
    && item.taskId === taskId
    && item.status !== 'completed'
    && item.status !== 'failed'
  if (next.stepLog.some(isOpenRow)) {
    next.stepLog = next.stepLog.map((item) =>
      isOpenRow(item) ? { ...item, status: settled } : item)
  }
  const title = stringField(data, 'title')
  const result = stringField(data, 'result_summary')
  appendStep(next, {
    error: errorInfo(data.error).message,
    kind: failed ? 'task_failed' : 'task_finished',
    status,
    taskId,
    ...(title ? { title } : {}),
    ...(result ? { result } : {}),
  })
  return next
}

/** Preserve the server summary when present; otherwise derive the terminal
 * stopwatch from the same event boundaries already used by live replay. */
function applyTerminalRunTime(
  record: AgentRunRecord,
  event: ResearchRunEvent,
): void {
  record.finishedAt ??= isoFromUnixSeconds(event.created_at)
  const wireElapsed = asFiniteNumber(event.data?.elapsed_seconds)
  if (wireElapsed !== undefined) {
    record.elapsedSeconds = Math.max(0, wireElapsed)
    return
  }
  if (record.elapsedSeconds !== undefined) return
  if (!record.startedAt) return
  record.elapsedSeconds = Math.max(
    0,
    event.created_at - unixSecondsFromIso(record.startedAt),
  )
}

/** Settle still-running kernel tool rows at a terminal run event: a run
 * that dies mid-call never emits ``tool.finished``, and the task-terminal
 * sweep only covers rows WITH a ``taskId`` — a kernel tool row has none
 * and would show a running glyph forever. */
export function settleOpenKernelToolRows(log: AgentStepEntry[], status: ResearchRunStatus): AgentStepEntry[] {
  const isOpenToolRow = (item: AgentStepEntry) =>
    item.kind === 'activity' && item.activityKey?.startsWith('tool:') && item.status === 'running'
  if (isActiveAgentRun(status) || !log.some(isOpenToolRow)) return log
  return log.map((item) => isOpenToolRow(item) ? { ...item, status } : item)
}

/**
 * Close the checklist of a run that SUCCEEDED as far as its answer closed it.
 *
 * The planner's texts tell the model that its final answer finishes the
 * last step, so no turn ticks it, and the step the last working call
 * started is ticked by nobody either. The last step reads as done; the
 * step in progress reads as done when the tool rows that served it all
 * completed, settled the same way and in the same place as the open tool
 * rows above. A step in progress that no row served, or whose row failed,
 * keeps saying where the model was (a refused batch is not done because
 * the run answered), and a step the model never started stays open.
 *
 * Only `completed` settles. A cancelled or failed run really did stop
 * mid-step and keeps the list as reported.
 */
function settleTodosOnCompletion(next: AgentRunRecord): void {
  const todos = next.todos
  if (!todos?.length) return
  // A new list, so the record this one was copied from keeps the list the
  // model actually reported.
  next.todos = todosAsAnswered(todos, next.stepLog).map((todo, index) => (
    index === todos.length - 1 ? { ...todo, status: 'completed' } : todo
  ))
}

/** ``(data, key)`` accessor with the '' fallback this module's call sites
 * expect; the coercion itself is the shared {@link asString}. */
function stringField(data: Record<string, unknown>, key: string): string {
  return asString(data[key]) ?? ''
}

/**
 * The flagged passages of a review (`inqtrix.agent.review.findings`), or
 * nothing.
 *
 * Every element is validated field by field: the payload comes off the
 * wire, and a row that is half a finding would render as a quotation
 * mark around nothing. The cap bounds one pathological verdict; the row's
 * line keeps carrying the full count.
 */
function reviewFindings(
  data: Record<string, unknown>,
): readonly AgentReviewFinding[] | undefined {
  const raw = data.findings
  if (!Array.isArray(raw)) return undefined
  const findings: AgentReviewFinding[] = []
  for (const item of raw.slice(0, MAX_REVIEW_FINDINGS)) {
    if (typeof item !== 'object' || item === null) continue
    const entry = item as Record<string, unknown>
    const quote = asString(entry.quote) ?? ''
    const finding = asString(entry.finding) ?? ''
    const target = asString(entry.target) ?? ''
    if (!quote || !finding || !target) continue
    findings.push({ quote, finding, target })
  }
  return findings.length ? findings : undefined
}

/** The findings a review's revision left standing, or nothing — each a
 * whole one, its finding and the code of why. Not bounded: the row names
 * every one, as the server's line of a stored run did. */
function unappliedFindings(
  data: Record<string, unknown>,
): readonly AgentUnappliedFinding[] | undefined {
  const raw = data.unapplied
  if (!Array.isArray(raw)) return undefined
  const unapplied: AgentUnappliedFinding[] = []
  for (const item of raw) {
    if (typeof item !== 'object' || item === null) continue
    const entry = item as Record<string, unknown>
    const finding = asString(entry.finding) ?? ''
    const reason = asString(entry.reason) ?? ''
    if (!finding || !reason) continue
    unapplied.push({ finding, reason })
  }
  return unapplied.length ? unapplied : undefined
}

/**
 * An outcome record off the wire, or nothing.
 *
 * The summary is the words a surface shows; a record without one carries
 * nothing to show and is not read at all, so the run reads as having no
 * record. A line that is not a whole line (kind, text, reasons), or a mark
 * that is not a whole mark (output, passage, state, note), is dropped
 * rather than rendered as half a sentence.
 */
function runOutcome(data: Record<string, unknown>): AgentRunOutcome | undefined {
  const summary = asString(data.summary)
  if (summary === undefined) return undefined
  const lines: AgentRunOutcomeLine[] = []
  for (const item of Array.isArray(data.lines) ? data.lines : []) {
    if (typeof item !== 'object' || item === null) continue
    const entry = item as Record<string, unknown>
    const kind = asString(entry.kind)
    const text = asString(entry.text)
    if (!kind || !text || !Array.isArray(entry.reasons)) continue
    lines.push({ kind, text, reasons: asStringArray(entry.reasons) })
  }
  const marks: AgentClaimMark[] = []
  for (const item of Array.isArray(data.marks) ? data.marks : []) {
    if (typeof item !== 'object' || item === null) continue
    const entry = item as Record<string, unknown>
    const outputId = asString(entry.output_id)
    const quote = asString(entry.quote)
    const state = asString(entry.state)
    const note = asString(entry.note)
    if (!outputId || !quote || !state || !note) continue
    marks.push({ outputId, quote, state, note })
  }
  const details = asString(data.details)
  return {
    outcomeId: stringField(data, 'outcome_id'),
    final: stringField(data, 'final'),
    review: stringField(data, 'review'),
    summary,
    ...(details ? { details } : {}),
    applied: numberField(data, 'applied') ?? 0,
    lines,
    marks,
  }
}

/** The parameters of a narration template: numbers and strings, nothing else. */
function narrationParams(value: unknown): Record<string, string | number> {
  if (typeof value !== 'object' || value === null) return {}
  const params: Record<string, string | number> = {}
  for (const [name, item] of Object.entries(value as Record<string, unknown>)) {
    const number = asFiniteNumber(item)
    const text = asString(item)
    if (number !== undefined) params[name] = number
    else if (text !== undefined) params[name] = text
  }
  return params
}

const RELATED_KINDS: ReadonlySet<string> = new Set(['invocation', 'phase', 'entity'])

/** What a narration line is about, or undefined for a row that names nothing. */
function relatedKeys(value: unknown): AgentRelatedKey[] | undefined {
  if (!Array.isArray(value)) return undefined
  return value.flatMap((item) => {
    if (typeof item !== 'object' || item === null) return []
    const kind = asString((item as Record<string, unknown>).kind)
    const key = asString((item as Record<string, unknown>).key)
    return kind && key && RELATED_KINDS.has(kind)
      ? [{ kind: kind as AgentRelatedKey['kind'], key }]
      : []
  })
}

/** The projection of a delegated child's outcome record, or nothing —
 * read by the same rule as a run's own record. */
function childOutcome(data: Record<string, unknown>): AgentChildOutcome | undefined {
  const summary = asString(data.summary)
  if (summary === undefined) return undefined
  return {
    final: stringField(data, 'final'),
    review: stringField(data, 'review'),
    summary,
    applied: numberField(data, 'applied') ?? 0,
  }
}

/** ``(data, key)`` accessor over the shared {@link asFiniteNumber}. */
function numberField(
  data: Record<string, unknown>,
  key: string,
): number | undefined {
  return asFiniteNumber(data[key])
}

/** A list of non-empty strings from an event payload, else undefined. */
function stringListField(
  data: Record<string, unknown>,
  key: string,
): string[] | undefined {
  const value = data[key]
  if (!Array.isArray(value)) return undefined
  const items = value
    .filter((item): item is string => typeof item === 'string')
    .map((item) => item.trim())
    .filter(Boolean)
  return items.length > 0 ? items : undefined
}

function recordField(
  data: Record<string, unknown>,
  key: string,
): Record<string, unknown> | undefined {
  const value = data[key]
  return value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : undefined
}

/** args_preview arrives as words from current servers (the query, a title,
 * or nothing for an id-only call); older segments may still carry the raw
 * JSON dump of the tool args. Its query stays readable; anything else in it
 * is identifiers, never words for the reader, so it shows nothing. */
function toolArgsPreviewText(preview: string): string {
  const trimmed = preview.trim()
  if (!trimmed.startsWith('{')) return trimmed
  try {
    const parsed = JSON.parse(trimmed) as unknown
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      const query = (parsed as Record<string, unknown>).query
      if (typeof query === 'string' && query.trim()) return query.trim()
    }
  } catch {
    // A truncated dump (older servers capped previews) has no words either.
  }
  return ''
}

function errorInfo(value: unknown): { code?: string; message?: string } {
  if (typeof value === 'string' && value.trim()) {
    return { message: value.trim() }
  }
  if (!value || typeof value !== 'object' || Array.isArray(value)) return {}
  const error = value as Record<string, unknown>
  const message = asString(error.message)
  const code = asString(error.code) ?? asString(error.type)
  return {
    ...(message ? { message } : {}),
    ...(code ? { code } : {}),
  }
}
