/**
 * Agent Desk record model — separate from ResearchRunRecord.
 *
 * Rows are the truth: the control surfaces (approvals, clarifications,
 * artifacts) are FETCHED rows converted here; SSE events only flip
 * `*Stale` flags and carry the live phase and transcript. All converters
 * are pure so they stay unit-testable without React.
 */

import type {
  AgentApprovalWire,
  AgentArtifactDetailWire,
  AgentArtifactMetaWire,
  AgentClarificationWire,
} from './types'
import type {
  ResearchRunAccess,
  ResearchRunSnapshot,
  ResearchRunStatus,
  ResearchRunSummary,
  RunPhaseEntry,
} from '@/features/researchRuns/types'
import type { LiveAnswer } from '@/features/researchRuns'
import type {
  AgentKnowledgeSwitch,
  AgentSessionModelSelection,
  AgentSourcePolicy,
} from './executionPolicy'

// --- Phases --------------------------------------------------------------------

/** Where one phase of a run stands, as the run reported it; `openedSeq` is
 * the sequence of the row that last made it active, which orders the running
 * phases by when they were opened. */
export type AgentPhaseEntry = RunPhaseEntry & { openedSeq?: number }

// --- Records -----------------------------------------------------------------

export type AgentApprovalRecord = {
  approvalId: string
  kind: AgentApprovalWire['kind']
  status: AgentApprovalWire['status']
  subjectType: string
  subjectId: string
  payload: Record<string, unknown>
  decision: string
  /** Decision-scoped keys (`approval_scope: 'run'` marks a run-wide
   * tool grant); empty for a plain approve. Optional so older fixtures
   * and stores omit it — the wire mapper always fills it. */
  decisionPayload?: Record<string, unknown>
  note: string
  createdAt: number
  decidedAt: number | null
}

export type AgentClarificationOption = {
  id: string
  label: string
  description: string
}

export type AgentClarificationQuestion = {
  id: string
  prompt: string
  options: AgentClarificationOption[]
  multiSelect: boolean
}

export type AgentClarificationRecord = {
  clarificationId: string
  question: string
  options: AgentClarificationOption[]
  /** Structured round questions; empty = legacy single-text round. */
  questions: AgentClarificationQuestion[]
  /** Structured answers by question id (empty until answered). */
  answers: Record<string, { optionIds: string[]; text: string }>
  /** The run's proposed default assumption, shown up front. A round has no
   * expiry and no dismiss path: it stays open until answered or the run ends. */
  defaultAssumption: string
  status: AgentClarificationWire['status']
  answer: string
  optionId: string
  createdAt: number
  answeredAt: number | null
}

export type AgentArtifactRecord = {
  artifactId: string
  kind: AgentArtifactMetaWire['kind']
  title: string
  status: AgentArtifactMetaWire['status'] | 'interrupted'
  revision: number
  updatedBy: 'agent' | 'user'
  refsCount: number
  createdAt: number
  updatedAt: number
  /** Body + refs, present only after a detail fetch (list stays lean). */
  contentMarkdown?: string
  /** Kind-specific detail payload. Undefined means the detail has not been
   * fetched; an empty object is a fetched legacy artifact without payload. */
  payload?: Record<string, unknown>
  refs?: Record<string, unknown>[]
  revisions?: { revision: number; createdBy: string; createdAt: number; status: string }[]
  /** Live answer publication identity, from `answer.started` until the
   * publication is ready or interrupted. Wire artifact fetches do not carry it. */
  publicationId?: string
  /** The streamed body remains visible until the authoritative artifact
   * detail (including references) replaces it after publication. */
  publicationNeedsReconcile?: boolean
  /** Citation labels the answer will use, delivered with
   * `answer.started` so the STREAMED text can render them right away.
   * Cleared when the artifact settles and the real refs arrive. */
  publicationRefLabels?: string[]
}

/** Latest child-run snapshot (throttled `child.progress` events). */
export type AgentChildProgressRecord = {
  childRunId: string
  taskId: string
  /** The child's place in the tree: the parent's call that started its
   * branch (its delegation row's `invocation_id`), and the runs from the
   * parent's child down to the child the row is about. A child hangs at
   * its call when its path names it alone. */
  parentInvocationId?: string
  path?: string[]
  /** The admitted question on a single web research child's first start. */
  researchQuestion?: string
  /** Identity-only child-start events carry no snapshot. The first real
   * research snapshot fills this field; absence means "preparing", never
   * "answer". */
  snapshot?: ResearchRunSnapshot
  /** Durable parent-stream projection. These fields keep the parent work-unit
   * useful without opening a second child subscription. */
  runStatus?: string
  currentNode?: string
  message?: string
  metrics?: Record<string, unknown>
  attempt?: number
  error?: string
  errorCode?: string
  /** A kernel role child's last settled tool (its wire name) and the
   * server's count of its calls — the steps that cross its projection.
   * Absent for every other child. */
  lastTool?: string
  toolCalls?: number
  updatedAt?: number
  /** Grounded evidence answers the child has completed so far — the
   * unit of progress that actually moves during a long execution. */
  checkedAnswers?: number
  /** First projection seen for this child — what the line says the child
   * has been working since. */
  startedAt?: number
  /** How the child's review ended, as its projected outcome record: the
   * states and the server's bounded summary sentence, never its lines. A
   * stored kernel run's delegated mission reports one. */
  outcome?: AgentChildOutcome
  /** A stop was asked for the child: the parent's log carries the request,
   * and the row's own stop sets it at once. The row says so until the
   * child's terminal event arrives. */
  cancelRequested?: boolean
  /** The child's rounds, searches, sources and statements as the last change
   * of one of its phases counted them; absent until one crossed. */
  counts?: AgentChildCounts
  /** The phase the child last reported running, by its id, as its change of
   * a phase named it; absent once that phase ended. */
  phase?: string
}

/** What a child's change of a phase counts of the whole child run. */
export type AgentChildCounts = Partial<Record<'rounds' | 'queries' | 'sources' | 'claims', number>>

/** The part of a child's outcome record that crosses to its parent. */
export type AgentChildOutcome = {
  final: string
  review: string
  summary: string
  applied: number
}

/**
 * Gate rows of one delegated child run, held on the PARENT record. A child
 * parked on a human decision (`child.progress` reports `waiting_for_approval`
 * or `waiting_for_input`) blocks the whole delegation, but child runs never
 * materialize as desk records — so the parent's control loop fetches the
 * child's approval/clarification rows and the composer tray offers them
 * with child context. Same row/staleness contract as the root surfaces.
 */
export type AgentChildGateRecord = {
  approvals: AgentApprovalRecord[]
  clarifications: AgentClarificationRecord[]
  /** The child's FULL delegated question (its run row's `question`) —
   * the gate context must be completely readable, and every other
   * parent-side source (args preview, progress message) is truncated
   * or transient. Fetched with the rows. */
  question?: string
  /** SSE refetch signal: set when child.progress reports a gate park. */
  stale: boolean
}

/**
 * Anchor-independent artifact meta per session. The server moves a
 * session artifact's ``run_id`` to the newest updating run, so run-scoped
 * records lose it from older runs — this index keys on the SESSION and
 * carries each artifact's CURRENT anchor for follow-up reads.
 */
export type AgentSessionArtifactMeta = {
  artifactId: string
  /** CURRENT run anchor — the id every artifact API call must use. */
  runId: string
  kind: AgentArtifactMetaWire['kind']
  title: string
  status: AgentArtifactMetaWire['status']
  revision: number
  updatedAt: number
  /** Body fetched under an anchor run that is not a desk record (a
   * delegated child's memo): desk runs keep their body on the run
   * record, this row is the only place a child-anchored body can live. */
  record?: AgentArtifactRecord
}

export type AgentSessionArtifactIndex = {
  order: string[]
  byId: Record<string, AgentSessionArtifactMeta>
  /** Refetch signal, flipped alongside the anchor run's artifactsStale. */
  stale: boolean
  /** Last fetch failure — rendered where the index feeds a menu, so a
   * broken listing never hides silently. */
  error?: string
}

export function sessionArtifactMetaFromWire(
  wire: AgentArtifactMetaWire,
): AgentSessionArtifactMeta {
  return {
    artifactId: wire.artifact_id,
    runId: wire.run_id,
    kind: wire.kind,
    title: wire.title,
    status: wire.status,
    revision: wire.revision,
    updatedAt: wire.updated_at,
  }
}

/**
 * The canvas comments that rode this run's submission — rebuilt
 * from the durable `canvas_context.attached` event on every replay
 * (run summaries deliberately never carry the canvas context).
 */
export type AgentCanvasContextMeta = {
  artifactId: string
  revision: number
  comments: { comment: string; quotePreview: string }[]
}

/**
 * The result requirement a run started under — rebuilt from the durable
 * `requirement.attached` event on every replay. The labels are what the
 * question already shows; the revision each rule is frozen at is not.
 */
export type AgentRequirementMeta = {
  /** `title` is the display title the rule had when it was attached;
   * absent for a part stored before titles were kept. */
  rules: { templateId: string; label: string; revision: number; title?: string }[]
  /** Length of the typed half; null when the server could not split the
   * stored requirement into its parts. */
  freeTextChars: number | null
  /** `per_rule` = the review judges each attached rule on its own (the
   * kernel); `assignment` = a review pass checks the result against the
   * task, requirement included; `none` = the tier runs no review pass. Kept as
   * sent: an unknown value is shown neutrally, never mapped onto one. */
  review: string
}

/**
 * One document this run touched (`artifact.created/updated` with kind
 * memo|deliverable) — the turn's file-chip row. Rows stay the truth: the
 * chip is a navigation handle, the artifact ROW stays the content
 * truth (title may lag until the row refetch lands).
 */
export type AgentTouchedArtifact = {
  artifactId: string
  kind: 'memo' | 'deliverable'
  /** `write_canvas` events carry the title; the memo event does not —
   * display falls back to the fetched row / generic document label. */
  title?: string
  revision: number
  /** Revision BEFORE this run's first touch — the turn diff's
   * `from` side; 0 when the run created the artifact. */
  fromRevision: number
  /** Server-counted line delta, accumulated across this run's touches.
   * Absent = honestly unknown: at least one contributing event carried
   * no numbers (rows predating the counters, size guard) — the badge
   * then stays away instead of showing a partial sum. */
  linesAdded?: number
  linesRemoved?: number
  /** First touch in this run was the artifact's creation. */
  created: boolean
  /** Live-boundary provenance (same contract as step entries). */
  arrivedLive?: boolean
  at: number
}

/**
 * Resolve an artifact reference whose descriptor may carry a STALE run
 * anchor: the hinted run first, then any loaded run of the
 * same session holding the artifact, then the session index's current
 * anchor. The returned runId is the one artifact API calls must use.
 */
export function resolveAgentArtifact(
  runs: Record<string, AgentRunRecord>,
  sessionArtifacts: Record<string, AgentSessionArtifactIndex>,
  reference: { artifactId: string; runId: string },
): { artifact: AgentArtifactRecord | undefined; runId: string } {
  const hinted = runs[reference.runId]
  const sessionId = hinted?.sessionId
  // The index meta names the CURRENT anchor and revision. A cached copy
  // on a loaded run only wins while it is not OLDER than that — an old
  // turn keeps a frozen pre-update copy after a re-anchor, and serving
  // it would show a stale revision without any hint.
  const indexes = sessionId
    ? [sessionArtifacts[sessionId]]
    : Object.values(sessionArtifacts)
  const meta = indexes
    .map((index) => index?.byId[reference.artifactId])
    .find(Boolean)
  const fresh = (artifact: AgentArtifactRecord | undefined) =>
    artifact !== undefined && (!meta || artifact.revision >= meta.revision)
  const direct = hinted?.artifacts[reference.artifactId]
  if (fresh(direct)) return { artifact: direct, runId: reference.runId }
  for (const run of Object.values(runs)) {
    if (sessionId && run.sessionId !== sessionId) continue
    const artifact = run.artifacts[reference.artifactId]
    if (fresh(artifact)) return { artifact, runId: run.runId }
  }
  if (meta) {
    return {
      artifact: runs[meta.runId]?.artifacts[reference.artifactId] ?? meta.record,
      runId: meta.runId,
    }
  }
  // No index row: any loaded copy beats nothing (the load effect
  // refetches bodies; revisions cannot be compared without the meta).
  if (direct) return { artifact: direct, runId: reference.runId }
  for (const run of Object.values(runs)) {
    if (sessionId && run.sessionId !== sessionId) continue
    const artifact = run.artifacts[reference.artifactId]
    if (artifact) return { artifact, runId: run.runId }
  }
  return { artifact: undefined, runId: reference.runId }
}

/** One open point of an outcome record, in the reader's language. */
export type AgentRunOutcomeLine = {
  kind: string
  text: string
  reasons: string[]
}

/**
 * A statement of a delivered text that the review marked as
 * insufficiently supported: `quote` is its passage as the text holds it,
 * `outputId` the text (`chat` for the answer, else the canvas's artifact
 * id), `note` why, in the reader's language.
 */
export type AgentClaimMark = {
  outputId: string
  quote: string
  state: string
  note: string
}

/**
 * A run's outcome record (`inqtrix.agent.outcome`): how its review ended,
 * in the server's own words. `summary` is one closed sentence built from
 * the record's states and counts — the delivered statements by state when
 * the review counted them, with what it did besides in `details`; `lines`
 * name what stayed open; `marks` the statements the review marked. A
 * surface shows these words and never builds its own from the counts.
 */
export type AgentRunOutcome = {
  outcomeId: string
  final: string
  review: string
  summary: string
  details?: string
  applied: number
  lines: AgentRunOutcomeLine[]
  marks: AgentClaimMark[]
}

/**
 * The answer a reviewed kernel run shows while its review runs
 * (`inqtrix.answer.draft`): the draft after the citation check the
 * published answer passes too, whole. The published answer replaces it;
 * the draft keeps its own text, so a surface can show what the review
 * changed.
 */
export type AgentAnswerDraft = {
  draftId: string
  /** The answer artifact the published answer will use. */
  artifactId: string
  markdown: string
  /** The labels the draft cites, for its citations before sources exist. */
  referenceLabels: string[]
  createdAt: number
  /** The revision of the answer artifact the text was read from; absent
   * where the event carried the text (its first version). */
  revision?: number
}

/**
 * A draft of the second version as its event names it: the revision of the
 * answer artifact that holds the text. The run hook reads that revision and
 * hands the text to the run (`withAnswerDraftText`).
 */
export type AgentAnswerDraftRevision = Omit<AgentAnswerDraft, 'markdown' | 'revision'> & {
  revision: number
}

/** The revision whose text the run's draft still needs, or nothing. */
export function draftRevisionToRead(
  run: Pick<AgentRunRecord, 'answerDraft' | 'answerDraftRevision'>,
): AgentAnswerDraftRevision | undefined {
  const named = run.answerDraftRevision
  return named && run.answerDraft?.revision !== named.revision ? named : undefined
}

/** *run* with the text read from its draft's revision; a text of another
 * revision than the run names now, or an empty one, leaves it as it is. */
export function withAnswerDraftText<T extends Pick<AgentRunRecord, 'answerDraft' | 'answerDraftRevision'>>(
  run: T,
  revision: number,
  markdown: string,
): T {
  const named = run.answerDraftRevision
  if (!named || named.revision !== revision || !markdown) return run
  return { ...run, answerDraft: { ...named, markdown } }
}

/** The one-line live activity readout (signature activity line). */
/** One flagged passage of a review, as a reader sees it. */
export type AgentReviewFinding = {
  /** The verbatim passage the review objected to. */
  quote: string
  /** What is wrong with it. */
  finding: string
  /** Which output it sits in: `chat` or a canvas artifact id. */
  target: string
}

/** One finding a review's revision left standing, as a reader sees it. */
export type AgentUnappliedFinding = {
  /** What is wrong with the passage. */
  finding: string
  /** Why the revision did not apply it: a code the desk words itself. */
  reason: string
}

/** What a narration line is about: a call by its invocation id, a phase by
 * its id, an entity (the run's outcome record, an archive part) by its key. */
export type AgentRelatedKey = {
  kind: 'invocation' | 'phase' | 'entity'
  key: string
}

export type AgentActivityRecord = {
  activityId?: string
  kind: string
  detail: string
  label?: string
  status?: string
  /** The tool or operation the line is about, as its event named it; the
   * interface shows it through its descriptor (`presentation/operationDescriptors`). */
  operationCode?: string
  current?: number
  total?: number
  count?: number
  taskId?: string
  purpose?: string
  metrics?: Record<string, unknown>
  attempt?: number
  error?: string
  errorCode?: string
  fallback?: boolean
  evidenceLimit?: boolean
  /** How many passages a review flagged (`inqtrix.agent.review.findings`):
   * the live line names them while the revision runs. */
  findingCount?: number
  /** How a review's revision that left findings standing ended:
   * `discarded` or `partially_discarded`. */
  revisionState?: string
  at: number
}

/**
 * One transcript line of the main-window step stream, appended by
 * `applyRunEnvelope` in event order (replay-safe via the record's
 * `lastSequence` guard) and bounded to {@link MAX_STEP_LOG}. Decision
 * markers (`clarification_answered`, `approval_decided`) carry only ids;
 * the stream joins them with the control ROWS for display (rows are the
 * truth for content, the log only orders the story).
 */
export type AgentStepEntry = {
  /** Event sequence — stable identity and ordering across replays. */
  seq: number
  /** Event timestamp (seconds). */
  at: number
  /** Whether the transport delivered this row after its live boundary.
   * `false` marks persisted replay/catch-up and suppresses presentation
   * effects; absent keeps locally produced/demo entries backwards compatible. */
  arrivedLive?: boolean
  /** `plan` and `task_*` rows exist only in stored runs of the retired
   * mission engine (`RETIRED_AGENT_EVENT_TYPES`): plain lines that carry
   * their own text, since the plan and task rows behind them are no longer
   * read. */
  kind:
    | 'phase'
    | 'activity'
    | 'plan'
    | 'task_started'
    | 'task_finished'
    | 'task_failed'
    | 'clarification_answered'
    | 'approval_decided'
    | 'narration'
    | 'notice'
    | 'gate_requested'
    | 'presented'
  phase?: string
  taskId?: string
  /** A retired task row's title, as its event carried it (absent in runs
   * stored before task events carried titles). */
  title?: string
  /** A retired task row's result summary, as its event carried it. */
  result?: string
  activityKind?: string
  /** The passages a review flagged, with what is wrong about each. The
   * row's line carries their count; this carries the text a reader can
   * check for themselves. Reader-facing only: the server strips the
   * offsets and basis ids that drive the edits. */
  findings?: readonly AgentReviewFinding[]
  /** How many passages the review flagged in all, also when `findings`
   * keeps fewer (it is bounded). A row of `inqtrix.agent.review.findings`
   * has no label of the server; the desk writes its count from this. */
  findingCount?: number
  /** The findings a review's revision left standing, each with the code
   * of why (`inqtrix.agent.review.findings`); the desk words the row. */
  unapplied?: readonly AgentUnappliedFinding[]
  /** Whether that revision was `discarded` wholly or `partially_discarded`. */
  revisionState?: string
  /** The tool or operation of an activity row, as its event named it. */
  activityOperationCode?: string
  activityKey?: string
  activityCount?: number
  detail?: string
  label?: string
  status?: string
  fallback?: boolean
  evidenceLimit?: boolean
  current?: number
  total?: number
  metrics?: Record<string, unknown>
  purpose?: string
  attempt?: number
  version?: number
  autoApproved?: boolean
  clarificationId?: string
  approvalId?: string
  /** The todo (zero-based index into the last reported list) a kernel
   * tool row served — `tool.started.todo_index`. */
  todoIndex?: number
  /** The canvas document a kernel tool row read — `tool.started.artifact_id`.
   * The row names it by the title the reader knows, never by this id. */
  artifactId?: string
  /** The call a tool row stands for: the progress of that call shows under the row. */
  invocationId?: string
  /** Sequence of the stored tool result. The start remains the row's identity. */
  finishedSeq?: number
  /** What `current` and `total` of a finished call count, from its stored end (schema version 2). */
  unit?: string
  /** What a finished call counted, by fact, from its stored end (schema version 2). */
  facts?: Readonly<Record<string, number>>
  /** How a finished call ended as its stored end names it (schema version 2): `ok`, `empty`,
   * `cancelled`, `declined`, or the code of its failure. */
  outcome?: string
  /** When an activity row was CREATED; `at` moves to the settle time,
   * so this is what a duration is measured from. */
  startedAt?: number
  error?: string
  /** Narration prose: the model's own, or the server's in a row stored
   * before lines were templates. */
  text?: string
  /** The template of a runtime narration line, which the desk words
   * (`agent.narrationTemplates`), with its parameters and the language of
   * the line. */
  templateKey?: string
  params?: Readonly<Record<string, string | number>>
  language?: string
  /** What a narration line is about, by the key its run gives it. */
  related?: readonly AgentRelatedKey[]
  /** Stable narration slot id (e.g. `kernel_deep_review`). The backend
   * re-emits the SAME id while it updates the line, with a fresh sequence —
   * the reducer upserts on this id so the line updates in place instead of
   * multiplying. */
  narrationId?: string
  /** A narration line the server is still writing (`final: false`): the
   * next emission with the same id replaces it. */
  open?: boolean
  /** Which runtime fact a `notice` row reports (tool_limit,
   * citation_validation, sufficiency_gap) — the
   * label is rendered from i18n, the row carries only the code. */
  noticeCode?: string
  /** The translation key of a `presented` row: the words its type's
   * catalog entry gives it; its `detail` names the fields after them. */
  labelKey?: string
}

/** Step-log bound; the tail is the recent story. The log counts the steps it
 * drops (`stepLogHidden`), and the run's stored events still hold them. */
export const MAX_STEP_LOG = 400

/** One partial result a progress frame names: its kind and its title, never its id. */
export type AgentProgressRef = {
  kind: string
  title: string
}

/** The newest state of one scope, as a progress frame (`inqtrix.operation.progress`) carried it. */
export type AgentProgressFrame = {
  /** The operation of a call; absent for a phase and for the run. */
  operationId?: string
  /** The stage its operation declares; the desk words it from that declaration. */
  stage?: string
  done?: number
  total?: number
  /** What it counts: one of the units of the contract. */
  unit?: string
  /** The facts so far, by fact. */
  facts: Readonly<Record<string, number>>
  /** The newest partial results. */
  latest: readonly AgentProgressRef[]
  /** The provider attempts so far, as the host counted them. */
  liveness?: { providerCalls: number; retries: number; lastAttemptAt?: number; capacitySince?: number }
}

/** The progress of one scope on a run's record (`features/agent/progress.ts`). */
export type AgentProgressEntry = {
  /** The run the frame comes from: the record's own run or one below it. */
  runId: string
  /** That run's parent, as its frame names it; absent for the record's own run. */
  parentRunId?: string
  scope: string
  scopeId: string
  /** `<segment_id>|<attempt>` of the frame: its `seq` counts within it, and a new one begins anew. */
  epoch: string
  seq: number
  /** Whether the scope runs: a model turn closes with the next stored row of its run, and a newer
   * frame of the same epoch opens it again. */
  open: boolean
  /** The call's stored end arrived: no later frame of it applies. */
  ended?: boolean
  /** Absolute usage survives a stage change in the same execution. */
  budget?: ResearchRunSnapshot['budget']
  frame: AgentProgressFrame
}

/** Flagged passages kept per review row — a bound, never a silent cap on
 * what was found: the row's line carries the full count (the server's
 * label of a stored run, else `findingCount`). */
export const MAX_REVIEW_FINDINGS = 20

/**
 * Non-terminal run statuses: the run still occupies its session — the
 * composer shows stop, pills/canvas stay live, the rail marks activity.
 * `waiting_for_children` is a NORMAL mid-execution state (the parent is
 * parked while its child research runs work), never idleness. THE one
 * predicate for every "is something going on?" check — surfaces must
 * not hand-roll their own status lists, which drift apart.
 */
export function isActiveAgentRun(status: ResearchRunStatus): boolean {
  return (
    status === 'running'
    || status === 'queued'
    || status === 'waiting_for_approval'
    || status === 'waiting_for_input'
    || status === 'waiting_for_children'
  )
}

/**
 * Parked on a HUMAN decision (approval or answer): surfaces switch from
 * the working pulse to the calm warning breathe, and the gate tray has
 * something to show. A children-wait is deliberately NOT a gate — the
 * children are doing the work, so "working" = active && !gate.
 */
export function isGateAgentRun(status: ResearchRunStatus): boolean {
  return status === 'waiting_for_approval' || status === 'waiting_for_input'
}

/** A person is holding up the run only if no delegated branch is
 * still working. A parent parked on another child is represented by
 * its active descendants, not counted as an extra worker. */
export function personWaitStatus(run: Pick<AgentRunRecord, 'status' | 'children'>) {
  if (isGateAgentRun(run.status)) return run.status
  if (run.status !== 'waiting_for_children') return undefined
  const children = Object.values(run.children).filter((child) =>
    isActiveAgentRun(child.runStatus as ResearchRunStatus))
  const parents = new Set(children.map((child) => child.path?.at(-2)))
  let wait: ResearchRunStatus | undefined
  for (const child of children) {
    const status = child.runStatus as ResearchRunStatus
    if (status === 'waiting_for_children' && parents.has(child.childRunId)) continue
    if (!isGateAgentRun(status)) return undefined
    wait ??= status
  }
  return wait
}

/** The single Agent-UI permission gate. A view share is strictly read-only;
 * edit shares and owned/unscoped/local runs keep the existing status gates. */
export function canEditAgentRun(
  run: Pick<AgentRunRecord, 'access'> | null | undefined,
): boolean {
  return Boolean(
    run
    && (run.access?.mode !== 'shared' || run.access.permission === 'edit'),
  )
}

export type AgentRunRecord = {
  runId: string
  sessionId?: string
  /** A child run never becomes a record (`isAgentRunSummary`), so a
   * record knows the kinds of root runs only. */
  kind: 'agent' | 'standard'
  question: string
  /** The question above is a clipped prefix; the full text is one
   * single-run read away. Drives the transcript bubble's "show more". */
  questionClipped?: boolean
  autonomy?: string
  /** The execution tier recorded at admission. Older snapshots may omit it. */
  agentTier?: string
  /** Latest ANSWER-node model resolution from the live event stream.
   * Live-only by design: agent runs are not project-persisted, so after
   * a reload the chip is honestly absent instead of guessed. */
  modelResolution?: {
    model: string
    effort: string
    tier: string
    modelSource: string
  }
  status: ResearchRunStatus
  /** The run's workflow (its `mode`), whose published phases its phase list shows. */
  mode?: string
  /** The provider stack the run runs on, as its summary names it. */
  stack?: string
  /** Backend phase string (intake|execution|done|cancelled; a stored run
   * of the retired mission engine also reports its own phases). */
  phase: string
  /** The phases the run entered, each where it stands: the run's snapshot
   * as its summary held it, then every change the stream brings. */
  phases?: AgentPhaseEntry[]
  access?: ResearchRunAccess
  queuedSince?: number
  queuePosition?: number | null
  createdAt: string
  startedAt?: string
  finishedAt?: string
  elapsedSeconds?: number
  /** Server time (s) of the newest event the run's stream delivered — its
   * own and its children's — by the event's own time: a stored row's
   * creation, a live text frame's receipt at the server, a progress frame's
   * last provider attempt. The run line says from it when nothing new came. */
  lastProgressAt?: number
  /** Server time (s) the run began to wait for the person (an approval or an
   * answer), while it waits; from the stored row that parked it. */
  waitingSince?: number
  /** Server seconds the run waited for the person in its waits that ended,
   * each from the row that parked it to the first row after it. */
  waitedSeconds?: number
  /** Client clock minus server clock (s), the smallest seen over live
   * events: the run line ticks in server time, so a skewed client clock
   * neither invents nor hides elapsed time. */
  clockOffsetSeconds?: number
  timing?: ResearchRunSummary['timing']
  error?: string
  errorCode?: string
  /** Why a cancelled run ended, as its cancel event names it. */
  cancelReason?: string
  /** The person took the partial state when the run reached its limit: the
   * run completes with what it gathered, the work does not. */
  partialResult?: boolean
  snapshot?: ResearchRunSnapshot
  /** Highest event sequence applied (drives `?after=` replay filtering). */
  lastSequence: number
  /** Events of a type neither the desk handles nor the server's catalog
   * names: none applied, each counted, and the cursor moved past it. */
  unknownEvents?: number
  // Control rows (fetched; `*Stale` flags are the SSE refetch signals).
  approvals: AgentApprovalRecord[]
  approvalsStale: boolean
  clarifications: AgentClarificationRecord[]
  clarificationsStale: boolean
  artifactOrder: string[]
  artifacts: Record<string, AgentArtifactRecord>
  artifactsStale: boolean
  // Live progress.
  children: Record<string, AgentChildProgressRecord>
  /** Fetched gate rows of parked children, keyed by child run id. */
  childGates: Record<string, AgentChildGateRecord>
  /** The kernel's live task list (todo.updated) — replaced wholesale per
   * event, rendered as ONE checklist block while the run is active. */
  todos?: { content: string; status: string }[]
  activity?: AgentActivityRecord
  /** Ordered transcript lines for the step stream (bounded). */
  stepLog: AgentStepEntry[]
  /** How many of the oldest steps the bound of `stepLog` dropped. */
  stepLogHidden?: number
  /** The progress of the run and of its children, by `<run>|<scope>|<scope_id>`: the newest frame
   * of each scope. Transient: a replay carries none. */
  progress?: Readonly<Record<string, AgentProgressEntry>>
  /** The run's latest outcome record. Run state, not a transcript line:
   * the step log's bound must never drop it. */
  outcome?: AgentRunOutcome
  /** The answer the run showed while its review ran
   * (`inqtrix.answer.draft`). Run state beside the artifacts, never an
   * artifact row: the artifact list reconcile replaces those rows. */
  answerDraft?: AgentAnswerDraft
  /** The revision a draft of the second version names, until and after its
   * text is read into `answerDraft`. */
  answerDraftRevision?: AgentAnswerDraftRevision
  /** The text the run's model writes, from its transient frames
   * (`liveFrames.ts`). A replay carries none. */
  liveAnswer?: LiveAnswer
  /** Documents this run touched, in first-touch order (deduped by
   * artifact — an update refreshes the existing chip in place). */
  touchedArtifacts: AgentTouchedArtifact[]
  /** Canvas comments that rode the submission (replay-durable). */
  canvasContextMeta?: AgentCanvasContextMeta
  /** Rules the run started under (replay-durable). */
  requirementMeta?: AgentRequirementMeta
}

/**
 * `updatedAt` of a session record FABRICATED from a run summary:
 * hydration delivers run summaries newest-first, often
 * before the session listing, and the fabricated row must never carry
 * merge authority — with the epoch stamp the real server row always
 * wins `local-newer-wins`, and the autosave never pushes an untouched
 * fabrication (persistableAgentSessionsInOrder skips it). Any USER
 * mutation stamps a real `updatedAt` and thereby lifts the marker —
 * no clearing discipline to drift. Only the fabrication branch in
 * `withAgentRunSummary` ever writes this value.
 */
export const DERIVED_AGENT_SESSION_UPDATED_AT = '1970-01-01T00:00:00.000Z'

export type AgentSessionRecord = import('@/features/sessionTitle/model').SessionTitleFields & {
  id: string
  title: string
  groupId: string | null
  createdAt: string
  updatedAt: string
  /** Run ids of this session's turns, oldest first. */
  runIds: string[]
  /** Persistent source availability for runs started in this session. */
  sourcePolicy: AgentSourcePolicy
  /** The session knowledge switch (`/knowledge` / the knowledge glyph): absent
   * until the session first asked for project knowledge. Rides `items_json`
   * beside the source policy. */
  knowledgeSwitch?: AgentKnowledgeSwitch
  /** The model picked in THIS session, kept so a reload returns to it rather
   * than to the account preference. Rides `items_json` beside the source
   * policy — no schema change. Absent means nothing was picked here and the
   * account preference seeds the composer. */
  modelSelection?: AgentSessionModelSelection
  /** What the session is: a Deep Research, whose report stands under "Deep
   * Research" and never among the conversations. Absent for a conversation.
   * Rides `items_json` beside the source policy — no schema change. */
  kind?: 'deep-research'
  /** Client-only: true once a server response for this session carried
   * `items_json`. A record built from a run summary exists before any such
   * response, so until the listing or the detail fetch lands, "no pick
   * stored" and "pick not loaded yet" are indistinguishable — and preference
   * seeding must wait. This flag is what it waits for. Never serialized. */
  metadataHydrated?: boolean
  /** `false` only for recipient-side views derived from shared runs. Such
   * sessions exist solely to render the Agent Desk and must never cross the
   * agent-session persistence API. Absent means persistable for backwards
   * compatibility with existing local state. */
  persistable?: boolean
  /** Durable server-owned deletion lifecycle. The row remains visible until
   * the terminal receipt removes it. */
  deletion?: import('@/features/project/sessionDeletion').SessionDeletionState
}

export type AgentSessionGroupRecord = {
  id: string
  title: string
  createdAt: string
  updatedAt: string
}

/**
 * History timestamp of a session row: the latest turn's `createdAt`,
 * falling back to `updatedAt`. The session record only bumps on rename /
 * source-policy edits (run membership is server-derived and unstamped),
 * so `updatedAt` alone would show a stale age for active conversations.
 */
export function agentSessionHistoryTimeIso(
  session: AgentSessionRecord,
  runs: Record<string, AgentRunRecord>,
): string {
  let latest = ''
  for (const runId of session.runIds) {
    const createdAt = runs[runId]?.createdAt ?? ''
    if (createdAt > latest) latest = createdAt
  }
  return latest || session.updatedAt
}

/**
 * The session to re-open after server hydration: the persisted intent
 * when it still exists, else the most recent session, else none. Pure —
 * the workspace effect dispatches the actual selection exactly once.
 */
export function restoredAgentSessionId(
  persistedId: string | null,
  sessionOrder: readonly string[],
  sessions: Record<string, AgentSessionRecord>,
  runs: Record<string, AgentRunRecord>,
): string | null {
  if (persistedId && sessions[persistedId] && !sessions[persistedId].deletion) {
    return persistedId
  }
  // Fallback by CONVERSATION recency (latest turn, not `updatedAt` —
  // which only bumps on rename/source-policy edits) and never by list
  // position: hydration appends in server list order, which is not a
  // guaranteed newest-first contract.
  let latestId: string | null = null
  let latestTime = ''
  for (const id of sessionOrder) {
    const session = sessions[id]
    if (!session || session.deletion) continue
    const time = agentSessionHistoryTimeIso(session, runs)
    if (!latestId || time > latestTime) {
      latestId = session.id
      latestTime = time
    }
  }
  return latestId
}

/**
 * What the desk's center column shows. Pure so the anti-flash contract is
 * pinnable offline: once the sessions are KNOWN (first listing settled for
 * this hydration identity — a view switch does not reset that), an empty
 * desk is a real welcome state and never the loading skeleton. The skeleton
 * remains for the genuine unknowns: the first listing of a fresh identity,
 * and a selected session whose runs are still paging in.
 */
export function agentCenterScreen({
  hasRuns,
  hasSelectedSession,
  runsHydrated,
  serverEnabled,
  sessionsKnown,
}: {
  hasRuns: boolean
  hasSelectedSession: boolean
  runsHydrated: boolean
  serverEnabled: boolean
  sessionsKnown: boolean
}): 'skeleton' | 'transcript' | 'welcome' {
  if (hasRuns) return 'transcript'
  if (!serverEnabled) return 'welcome'
  if (!sessionsKnown || (hasSelectedSession && !runsHydrated)) return 'skeleton'
  return 'welcome'
}

// --- Wire -> record converters (pure) ---------------------------------------

export function agentApprovalFromWire(
  wire: AgentApprovalWire,
): AgentApprovalRecord {
  return {
    approvalId: wire.approval_id,
    kind: wire.kind,
    status: wire.status,
    subjectType: wire.subject_type,
    subjectId: wire.subject_id,
    payload: { ...wire.payload },
    decision: wire.decision,
    decisionPayload: { ...(wire.decision_payload ?? {}) },
    note: wire.note,
    createdAt: wire.created_at,
    decidedAt: wire.decided_at,
  }
}

/**
 * Reconcile an approvals write into the existing rows. Approval decisions
 * are immutable server-side (a new gate is a new approval_id), so a row
 * that is already decided locally must never regress to ``pending`` — the
 * decided-event refetch can race the decision commit and observe a stale
 * pending snapshot, which a blind replace would turn into a re-opened
 * gate tray.
 * Incoming rows otherwise win; unknown ids append in arrival order.
 */
export function mergeAgentRunApprovals(
  existing: AgentApprovalRecord[],
  incoming: AgentApprovalRecord[],
): AgentApprovalRecord[] {
  const byId = new Map(existing.map((row) => [row.approvalId, row]))
  for (const row of incoming) {
    const current = byId.get(row.approvalId)
    if (current && current.status !== 'pending' && row.status === 'pending') {
      continue
    }
    byId.set(row.approvalId, row)
  }
  return [...byId.values()]
}

/**
 * Reconcile a clarifications write into the existing rows — the exact
 * sibling of :func:`mergeAgentRunApprovals`: an answered round must
 * never regress to ``pending`` when the answered-event refetch races
 * the answer commit (a regressed row re-opens the composer gate tray).
 */
export function mergeAgentRunClarifications(
  existing: AgentClarificationRecord[],
  incoming: AgentClarificationRecord[],
): AgentClarificationRecord[] {
  const byId = new Map(existing.map((row) => [row.clarificationId, row]))
  for (const row of incoming) {
    const current = byId.get(row.clarificationId)
    if (current && current.status !== 'pending' && row.status === 'pending') {
      continue
    }
    byId.set(row.clarificationId, row)
  }
  return [...byId.values()]
}


export function agentClarificationFromWire(
  wire: AgentClarificationWire,
): AgentClarificationRecord {
  return {
    clarificationId: wire.clarification_id,
    question: wire.question,
    options: wire.options.map(clarificationOptionFromWire),
    questions: (wire.questions ?? []).map((question) => ({
      id: question.id,
      prompt: question.prompt,
      options: question.options.map(clarificationOptionFromWire),
      multiSelect: question.multi_select,
    })),
    answers: Object.fromEntries(
      Object.entries(wire.answers ?? {}).map(([questionId, entry]) => [
        questionId,
        { optionIds: [...entry.option_ids], text: entry.text },
      ]),
    ),
    defaultAssumption: wire.default_assumption,
    status: wire.status,
    answer: wire.answer,
    optionId: wire.option_id,
    createdAt: wire.created_at,
    answeredAt: wire.answered_at,
  }
}

function clarificationOptionFromWire(option: {
  id: string
  label: string
  description?: string
}): AgentClarificationOption {
  return {
    id: option.id,
    label: option.label,
    description: option.description ?? '',
  }
}

export function agentArtifactFromWire(
  wire: AgentArtifactMetaWire | AgentArtifactDetailWire,
): AgentArtifactRecord {
  const record: AgentArtifactRecord = {
    artifactId: wire.artifact_id,
    kind: wire.kind,
    title: wire.title,
    status: wire.status,
    revision: wire.revision,
    updatedBy: wire.updated_by,
    refsCount: wire.refs_count,
    createdAt: wire.created_at,
    updatedAt: wire.updated_at,
  }
  if ('content_markdown' in wire) {
    record.contentMarkdown = wire.content_markdown
    record.payload = wire.payload ? { ...wire.payload } : {}
    record.refs = wire.refs.map((ref) => ({ ...ref }))
    record.revisions = wire.revisions.map((revision) => ({
      revision: revision.revision,
      createdBy: revision.created_by,
      createdAt: revision.created_at,
      status: revision.status,
    }))
    // A released row is no finished text while its current revision is not
    // `ready`: a draft the run never published, the text a stop cut off.
    const current = wire.revisions.find((revision) => revision.revision === wire.revision)
    if (wire.status === 'ready' && current && current.status !== 'ready') {
      record.status = 'interrupted'
    }
  }
  return record
}

/** Whether a run summary belongs on the Agent Desk (root agent runs only).
 * The kernel's runs and those of the retired mission engine count — the FE
 * twin of the backend's AGENT_RUN_MODE_IDS. */
export function isAgentRunSummary(summary: ResearchRunSummary): boolean {
  return (
    (summary.mode === 'workspace_agent' || summary.mode === 'agent_kernel')
    && summary.kind !== 'agent_child'
  )
}

/**
 * Session identity for one agent summary. Shared runs must not materialize the
 * owner's `session_id` in the recipient's syncable session namespace. A view
 * session is therefore derived from the server-generated root run id.
 */
export function agentSessionIdFromSummary(
  summary: ResearchRunSummary,
): string | undefined {
  if (summary.access?.mode === 'shared') {
    return `shared-agent-view:${summary.root_run_id || summary.run_id}`
  }
  return summary.session_id || undefined
}

export function agentRunFromSummary(
  summary: ResearchRunSummary,
): AgentRunRecord {
  const phase = phaseFromSnapshot(summary.snapshot)
  return {
    runId: summary.run_id,
    // '' and null both mean "sessionless" on the wire — normalize to
    // undefined so merges can never stomp a known session with emptiness.
    sessionId: agentSessionIdFromSummary(summary),
    kind: summary.kind === 'agent' ? 'agent' : 'standard',
    question: summary.question,
    questionClipped: summary.question_clipped === true ? true : undefined,
    autonomy: autonomyFromOverrides(summary.agent_overrides),
    agentTier: tierFromOverrides(summary.agent_overrides),
    status: summary.status,
    mode: summary.mode,
    ...(summary.stack ? { stack: summary.stack } : {}),
    phase,
    ...(summary.snapshot?.phases ? { phases: summary.snapshot.phases } : {}),
    access: summary.access,
    queuedSince: summary.status === 'queued'
      ? summary.timing?.queued_since ?? (summary.started_at == null ? summary.created_at : undefined)
      : undefined,
    queuePosition: summary.queue_position,
    createdAt: isoFromSeconds(summary.created_at) ?? new Date().toISOString(),
    startedAt: isoFromSeconds(summary.started_at),
    finishedAt: isoFromSeconds(summary.finished_at),
    // A running summary samples the clock at read time. Only a terminal
    // summary can supply the duration that survives replay and late reads.
    elapsedSeconds: isActiveAgentRun(summary.status) ? undefined : summary.elapsed_seconds ?? undefined,
    timing: summary.timing,
    error: summary.error?.message,
    errorCode: summary.error?.code ?? summary.error?.type,
    snapshot: summary.snapshot,
    lastSequence: 0,
    approvals: [],
    approvalsStale: true,
    clarifications: [],
    clarificationsStale: true,
    artifactOrder: [],
    artifacts: {},
    artifactsStale: true,
    children: {},
    childGates: {},
    stepLog: [],
    touchedArtifacts: [],
  }
}

/** Merge a fresh summary into an existing record, keeping fetched rows. */
export function mergeAgentRunSummary(
  current: AgentRunRecord | undefined,
  summary: ResearchRunSummary,
): AgentRunRecord {
  const next = agentRunFromSummary(summary)
  if (!current) return next
  // A summary is a snapshot of the run row; the event stream is the same
  // run still moving. Where both describe the run's LIFE (status, phase,
  // queue position, snapshot), the newer of the two wins — and a summary
  // read before an event this record has already consumed is the older
  // one. The decision endpoints make that the normal case, not a race:
  // their summary is read inside the transaction that re-queues the run,
  // so it says `queued` while the worker is already running it. Writing
  // that over the streamed state left the desk claiming a queue position
  // for a run that was working, until the next lifecycle event happened
  // to arrive — which can be minutes. Fields the stream does not carry
  // (session, access, timing) merge either way.
  const behindTheStream =
    summary.last_event_sequence !== undefined
    && summary.last_event_sequence <= current.lastSequence
  const phase = behindTheStream
    ? current.phase
    : next.phase || current.phase
  return {
    ...current,
    sessionId: next.sessionId || current.sessionId,
    status: behindTheStream ? current.status : next.status,
    mode: next.mode ?? current.mode,
    stack: next.stack ?? current.stack,
    phase,
    phases: behindTheStream ? current.phases : next.phases ?? current.phases,
    queuedSince: behindTheStream ? current.queuedSince : next.queuedSince,
    queuePosition: behindTheStream ? current.queuePosition : next.queuePosition,
    startedAt: next.startedAt ?? current.startedAt,
    finishedAt: next.finishedAt ?? current.finishedAt,
    elapsedSeconds: next.elapsedSeconds ?? current.elapsedSeconds,
    timing: next.timing ?? current.timing,
    error: next.error ?? current.error,
    errorCode: next.errorCode ?? current.errorCode,
    snapshot: behindTheStream
      ? current.snapshot
      : withExecutionKept(next.snapshot, current.snapshot),
    access: next.access ?? current.access,
  }
}

/** The run list carries a snapshot without its execution part; the stream,
 * the replay and the single-run read bring it. A summary without one keeps
 * the part the record already holds. */
function withExecutionKept(
  next: ResearchRunSnapshot | undefined,
  current: ResearchRunSnapshot | undefined,
): ResearchRunSnapshot | undefined {
  if (!next) return current
  if (!current) return next
  return {
    ...next,
    ...(!next.execution && current.execution ? { execution: current.execution } : {}),
    ...(!next.budget && current.budget ? { budget: current.budget } : {}),
  }
}

function phaseFromSnapshot(snapshot: ResearchRunSnapshot | undefined): string {
  const raw = (snapshot as Record<string, unknown> | undefined)?.phase
  return typeof raw === 'string' && raw ? raw : 'intake'
}

function autonomyFromOverrides(
  overrides: Record<string, unknown>,
): string | undefined {
  const raw = overrides.autonomy
  return typeof raw === 'string' && raw ? raw : undefined
}

function tierFromOverrides(
  overrides: Record<string, unknown>,
): string | undefined {
  const raw = overrides.tier
  return typeof raw === 'string' && raw ? raw : undefined
}

function isoFromSeconds(value: number | null | undefined): string | undefined {
  if (typeof value !== 'number' || !Number.isFinite(value)) return undefined
  return new Date(value * 1000).toISOString()
}
