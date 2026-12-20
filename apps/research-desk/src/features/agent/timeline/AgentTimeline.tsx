import { BudgetMeter } from '../budget/BudgetMeter'
import { AgentDisclosure } from '../AgentDisclosure'
import { useEffect, useId, useMemo, useRef, useState } from 'react'
import type { MouseEvent } from 'react'
import { motion, useReducedMotion } from 'motion/react'
import {
  AlertTriangle,
  BookOpen,
  BookSearch,
  Check,
  CirclePause,
  ChevronRight,
  Copy,
  ExternalLink,
  FileText,
  Info,
  ListChecks,
  MessageSquareText,
  PenLine,
  RotateCcw,
  Shield,
  ShieldCheck,
  X,
  XCircle,
  type LucideIcon,
} from '@/components/icons'
import { Button } from '@/components/ui/button'
import { MarkdownRenderer } from '@/components/markdown/MarkdownRenderer'
import { useOverflowEdges } from '@/components/markdown/overflowEdges'
import { MarkdownSelectionCopyMenu } from '@/components/markdown/MarkdownSelectionCopyMenu'
import { useLocale } from '@/i18n/LocaleProvider'
import { formatDuration, formatMessageTimestamp } from '@/lib/time'
import { readingSources } from '../sourceList'
import { cn } from '@/lib/utils'
import { offersFullQuestion } from '../questionReveal'
import {
  bindingEndText,
  offersRestart,
  questionToAskAgain,
  type AgentRestartNotice,
} from '../bindingEnd'

/**
 * The user's own words, in full.
 *
 * A run row stores at most `QUESTION_COLUMN_LIMIT` characters so list
 * responses stay small; the durable payload keeps what was actually
 * asked. Without this control the cut was visible but the text was
 * unreachable — the reader could see that something was missing and had
 * no way to read it. The server sets `question_clipped`, so nothing here
 * guesses from a trailing ellipsis. The text is read as the restart reads
 * it, with the desk's key and workspace.
 */
function ClippedQuestion({
  readRun,
  run,
}: {
  readRun: AgentTimelineActions['readRun']
  run: AgentRunRecord
}) {
  const { t } = useLocale()
  const [full, setFull] = useState<string | null>(null)
  const [loading, setLoading] = useState(false)
  const [failed, setFailed] = useState(false)

  if (!offersFullQuestion(run)) {
    return <p className="whitespace-pre-wrap break-words">{run.question}</p>
  }

  const reveal = async () => {
    setLoading(true)
    setFailed(false)
    try {
      setFull(await questionToAskAgain(run, readRun))
    } catch {
      setFailed(true)
    } finally {
      setLoading(false)
    }
  }

  return (
    <>
      <p className="whitespace-pre-wrap break-words">{full ?? run.question}</p>
      {full === null && (
        <button
          type="button"
          onClick={() => void reveal()}
          disabled={loading}
          className="mt-1 text-xs underline underline-offset-2 opacity-80 hover:opacity-100 disabled:opacity-50"
        >
          {failed
            ? t.agent.timeline.questionFullFailed
            : loading
              ? t.agent.timeline.questionFullLoading
              : t.agent.timeline.questionFullShow}
        </button>
      )}
    </>
  )
}

import { appMotion } from '@/motion/transitions'
import { fill } from '@/i18n/fill'
import type { CanvasViewDescriptor } from '@/features/canvas/types'
import type { Locale, TranslationDictionary } from '@/i18n/translations'
import { countLabel } from '@/i18n/plural'
import { autonomyModeLabel } from '../runSetupLabels'
import { AgentActivityLine } from '../AgentPulseTrack'
import {
  childDelegationLine,
  childProgressDetail,
  childProgressLine,
  childRunLabel,
  delegatedChildren,
} from '../childProgress'
import { renderInlineMarkdown } from './inlineMarkdown'
import {
  groupStepEntries,
  isEvidenceReadEntry,
  retiredTaskRow,
  taskResultShownByRow,
  taskStartConcluded,
} from './stepGroups'
import { todosAsAnswered, todoStepStats, todoStepText } from '../todoRetrospective'
import { diffHunkPlan, type DiffHunkPlan } from './artifactDiffHunks'
import { reviewChangedLines, reviewKeptDraft } from '../answerDraft'
import {
  liveAnswerView,
  liveTextDegraded,
  type LiveAnswerView,
} from '@/features/researchRuns'
import {
  canEditAgentRun,
  isActiveAgentRun,
  personWaitStatus,
  type AgentAnswerDraft,
  type AgentApprovalRecord,
  type AgentArtifactRecord,
  type AgentChildProgressRecord,
  type AgentProgressEntry,
  type AgentRunOutcome,
  type AgentRunRecord,
  type AgentStepEntry,
} from '../model'
import { joinStepLog, readHiddenSteps, type RunEventsPage } from '../hiddenSteps'
import { KeyGlyph, ProgressRow } from '../presentation/progressRow'
import { invocationProgress, MODEL_TURN_SCOPE_ID, runScopeProgress } from '../progress'
import type {
  AgentApprovalDecisionRequest,
  AgentClarificationAnswerRequest,
} from '../types'
import { clarificationAnswerSummary } from '../clarificationAnswers'
import {
  agentArtifactReferences,
  agentCitationLabelFromHref,
  answerCitationLabels,
  linkifyAgentArtifactCitations,
} from '../artifactCitations'
import {
  activityDisplayText,
  activityStepDisplayText,
  evidenceReadSummary,
  isEvidenceRead,
  reviewFindingsTitle,
  reviewRowText,
  unappliedFindingText,
  revisionDiscardedTitle,
} from '../activityPresentation'
import {
  STORED_MISSION_RENDERER,
  describeOperation,
  describeProgressScope,
  operationIcon,
  translationAt,
} from '../presentation/operationDescriptors'
import { narrationText } from '../presentation/eventRenderers'
import {
  agentRunCompletionRecap,
  answerArtifact,
  answerReviewLocation,
  isPublishedAnswer,
  artifactClaimMarks,
  runClockSeconds,
  runQuietMinutes,
  runSettingsSummary,
  runTierBadge,
  documentOutcome,
  KERNEL_REVIEW_NARRATION_ID,
  shouldAnimateAgentNarration,
} from '../runPresentation'
import { ClaimNote, useClaimNote } from '../claimNote'
import { AgentSources } from '../AgentSources'
import { runFailureText } from '@/lib/runFailure'
import { normalizeAgentExecutionSnapshot } from '../executionPolicy'
import { providerWaitSince, runHeadline } from '../runHeadline'
import { useReadingCopy } from '../useReadingCopy'

export type AgentTimelineActions = {
  saveRegistry?: import('../canvas/saveRegistry').CanvasSaveRegistry
  exportOptions?: import('@/api/inqtrixClient').ClientOptions | null
  answerClarification: (
    runId: string,
    clarificationId: string,
    answer: AgentClarificationAnswerRequest,
  ) => Promise<unknown>
  decideApproval: (
    runId: string,
    approvalId: string,
    decision: AgentApprovalDecisionRequest,
  ) => Promise<unknown>
  /** Child-gate twins: the decision targets the CHILD run id, the local
   * echo lands on the parent record. */
  answerChildClarification: (
    parentRunId: string,
    childRunId: string,
    clarificationId: string,
    answer: AgentClarificationAnswerRequest,
  ) => Promise<unknown>
  decideChildApproval: (
    parentRunId: string,
    childRunId: string,
    approvalId: string,
    decision: AgentApprovalDecisionRequest,
  ) => Promise<unknown>
  onCancelRun: (runId: string) => void
  /** Stops one child of a delegation: the request targets the CHILD run
   * id, the local echo lands on the parent record. */
  cancelChildRun: (parentRunId: string, childRunId: string) => void
  /** Reads one run with the desk's key and workspace: the question a run
   * row could not hold in full comes back through it. */
  readRun: (runId: string) => Promise<{ question_full?: string | null }>
  /** Reads one page of a run's stored events after a sequence, with the
   * desk's key and workspace: the steps the bound of the log hid come back
   * through it. */
  readRunEvents: (runId: string, after: number) => Promise<RunEventsPage>
  /** Puts the question of a run its workflow binding ended back into the
   * composer; sending it starts the new run. */
  onRestartRun: (run: AgentRunRecord) => void
  /** What the last restart left to say next to its button, if anything. */
  restartNotice: AgentRestartNotice | null
  /** Replaces the draft with the question the restart read. */
  onConfirmRestart: () => void
  /** Keeps the draft and closes the restart notice. */
  onDismissRestart: () => void
  onOpenCanvas: (descriptor: CanvasViewDescriptor) => void
  /** Revision-body fetch for the inline chip diff. Resolves the
   * artifact's CURRENT anchor internally; view-only, never store-bound. */
  loadArtifactRevision: (
    runId: string,
    artifactId: string,
    revision: number,
  ) => Promise<{ content_markdown: string }>
}

/**
 * The rules line under a question: "Rule: <title> (rev. n) · review pass
 * against the task". Each rule is named by the title it was attached
 * under (stored with its part), else by its current catalog title, and by
 * the event's label once neither is known. The review note names the
 * pass the run OWES (the event is emitted when the run starts, before any
 * verdict) and appears only for a value this desk knows; an unknown one
 * says nothing rather than something untrue.
 */
function requirementLine(
  meta: NonNullable<AgentRunRecord['requirementMeta']>,
  ruleTitles: Readonly<Record<string, string>>,
  t: ReturnType<typeof useLocale>['t'],
): string {
  // Function replacers: a title is user text, and a string replacement
  // would read `$&` in it as a pattern.
  const rules = meta.rules
    .map((rule) => t.agent.timeline.requirementRuleEntry
      .replace('{revision}', String(rule.revision))
      .replace('{label}', () => rule.title ?? ruleTitles[rule.templateId] ?? rule.label))
    .join(' · ')
  const head = countLabel(
    meta.rules.length,
    t.agent.timeline.requirementRulesOne,
    t.agent.timeline.requirementRules,
  ).replace('{rules}', () => rules)
  const review = meta.review === 'none'
    ? t.agent.timeline.requirementReviewNone
    : meta.review === 'assignment'
      ? t.agent.timeline.requirementReviewAssignment
      : meta.review === 'per_rule'
        ? t.agent.timeline.requirementReviewPerRule
        : null
  return review ? `${head} · ${review}` : head
}

/**
 * One session turn as a chat TRANSCRIPT: the user's question as
 * a bubble, the agent's steps as a running feed of one-liners (stepLog
 * joined with the control rows), decisions as user-side entries, and a
 * permanently mounted live status line while the run is active. Gates
 * are NOT rendered here — they live in the composer gate tray; the rich
 * surfaces (plan, Verlauf, memo) live in the canvas tabs.
 */
export function AgentRunTurn({
  actions,
  artifactNames,
  inputs,
  historical = false,
  onHistoryOpen,
  liveTextOff = false,
  reviewOwed = false,
  ruleTitles = {},
  run,
  transportDegraded = false,
}: {
  actions: AgentTimelineActions
  /** Session file names (artifactId -> `name.md`), derived from the
   * anchor-independent session index; absent while it has not loaded —
   * the chips then fall back to plain titles instead of faking names. */
  artifactNames?: Record<string, string>
  /** Persisted/hydrated turns render in place. Exact events carrying the
   * transport's live provenance may still animate as the run continues. */
  inputs?: import('react').ReactNode
  historical?: boolean
  onHistoryOpen?: () => void
  /** The server says the run's stack writes its answer only as a whole:
   * while the run is active, the turn says that it shows no live text. */
  liveTextOff?: boolean
  /** The run's Stufe owes a review pass: its live text is a draft that is
   * being reviewed, not an unreviewed one. */
  reviewOwed?: boolean
  /** Rule titles by template id, from the agent rule catalog — the name
   * the composer pill showed for the same rule. */
  ruleTitles?: Readonly<Record<string, string>>
  run: AgentRunRecord
  /** Live updates are on the polling fallback — shown as
   * a visible hint, never a silent behavior change. */
  transportDegraded?: boolean
}) {
  const { locale, t } = useLocale()
  const reduceMotion = Boolean(useReducedMotion())
  const isActive = isActiveAgentRun(run.status)
  // A cancel without a text of its own is a stop, not a fault: its notice
  // reads muted, like a stopped step row. A failure, and a cancel with a
  // text of its own (an end the system made), keep the warning.
  const stopped = run.status === 'cancelled' && bindingEndText(run, t) === null
  const historyId = useId()
  const [historyExpanded, setHistoryExpanded] = useState(false)
  const [workPlanExpanded, setWorkPlanExpanded] = useState(false)
  // Inline chip diffs: expansion state lives on the TURN so the
  // file rows keep their open diff when they move between the running
  // fallback slot and the answer block.
  const [expandedDiffs, setExpandedDiffs] = useState<
    Record<string, boolean>
  >({})
  // The sent-comments line above the question bubble (collapsed by
  // default — quiet, expandable on demand).
  const [contextExpanded, setContextExpanded] = useState(false)
  // The steps the bound of the log hid, once the reader asked for them.
  const [older, setOlder] = useState<{ steps: AgentStepEntry[]; count: number } | null>(null)
  const [olderFailed, setOlderFailed] = useState(false)
  // Count the covered raw rows, since joined calls can occupy fewer display rows.
  const hiddenCount = (run.stepLogHidden ?? 0) - (older?.count ?? 0)
  const steps = useMemo(() => {
    const log = older ? joinStepLog(older.steps, run.stepLog, hiddenCount ? undefined : run.status) : run.stepLog
    // Older runs record phase transitions even when there is no heading for the reader.
    return log.filter((entry) => entry.kind !== 'phase' || stationLabel(entry.phase, t))
  }, [older, run.stepLog, run.status, hiddenCount, t])
  const groups = useMemo(() => groupStepEntries(steps, !isActive), [steps, isActive])
  // The run's model turn while it runs, read from the progress of the turn.
  const modelTurn = runScopeProgress(run, MODEL_TURN_SCOPE_ID)
  const turn = modelTurn?.frame.liveness?.capacitySince === undefined ? modelTurn : undefined
  const showOlderSteps = () => {
    setOlderFailed(false)
    void readHiddenSteps(run, (after) => actions.readRunEvents(run.runId, after)).then(
      (steps) => setOlder({ steps, count: run.stepLogHidden ?? 0 }),
      (error: unknown) => {
        console.warn('Inqtrix: the older steps of a run could not be read.', error)
        setOlderFailed(true)
      },
    )
  }
  const memoId = run.artifactOrder.find(
    (artifactId) => run.artifacts[artifactId]?.kind === 'memo',
  )
  const answer = answerArtifact(run)
  const draft = run.answerDraft
  // The text the model writes, before and while the answer is published.
  const live = liveAnswerView(run.liveAnswer, { active: isActive, reviewed: reviewOwed })
  // The header names the Stufe in every status: the settings line appears
  // only once the turn has ended.
  const tierBadge = runTierBadge(run, t)
  const recapFacts = agentRunCompletionRecap(
    run,
    memoId ? run.artifacts[memoId] : undefined,
  )
  // The review's sentence stands once: under the answer when it carries it.
  const reviewLocation = answerReviewLocation(run)
  const completionRecap = reviewLocation === 'answer'
    ? { ...recapFacts, outcome: 'none' as const }
    : recapFacts
  const presentation = answerPresentation(run, answer, live)
  const { answerState, draftLabel } = presentation
  const answerWritten = Boolean(answer || draft || live)
  const completed = run.status === 'completed'
  const capacitySince = providerWaitSince(run)
  const gate = personWaitStatus(run) !== undefined
  const runSettings = isActive ? [] : runSettingsSummary(run, t)
  const model = normalizeAgentExecutionSnapshot(run.snapshot)?.model ?? run.modelResolution?.model
  const facts = completed ? completionFacts(completionRecap, t) : []
  // An older request and a retained result may be the same step. Until
  // both parts have been read, only the loaded count is known.
  const stepCount = steps.length
  const summary = hiddenCount
    ? countLabel(stepCount, t.agent.timeline.stepsLoadedOne, t.agent.timeline.stepsLoaded)
    : stepCount
      ? countLabel(stepCount, t.agent.timeline.stepsSummaryOne, t.agent.timeline.stepsSummary)
      : t.agent.timeline.history
  // Keep the live controls reachable, including a delegated review that
  // continues beside a draft. The reader's own choice survives publication.
  const showLiveWork = isActive && (
    !answerWritten || gate || run.status === 'waiting_for_children'
    || Object.values(run.children).some((child) => isActiveAgentRun(child.runStatus as AgentRunRecord['status']))
  )
  const showSteps = showLiveWork || historyExpanded
  const hasHistory = Boolean(run.snapshot?.budget) || stepCount > 0 || hiddenCount > 0 || facts.length > 0 || (completed && runSettings.length > 0) || Boolean(turn)
  // File rows are OUTPUT: they render inside the answer block —
  // above its copy bar — once an answer exists, and fall back to the
  // turn's tail while the run is still producing one.
  const artifactRows = run.touchedArtifacts.length > 0 ? (
    <ArtifactFileRows
      actions={actions}
      artifactNames={artifactNames}
      expandedDiffs={expandedDiffs}
      historical={historical}
      onToggleDiff={(artifactId) =>
        setExpandedDiffs((current) => ({
          ...current,
          [artifactId]: !current[artifactId],
        }))}
      reduceMotion={reduceMotion}
      run={run}
      t={t}
    />
  ) : null
  // The disclosure belongs to the turn, so loading an answer cannot reset
  // the work plan when it moves into the answer's supporting details. Once
  // the answer is written the plan folds, and a step whose work finished
  // reads as finished.
  const workPlan = (run.todos?.length ?? 0) > 0 ? (
    <AgentTodoList
      folded={!isActive || answerWritten}
      onToggle={() => setWorkPlanExpanded((current) => !current)}
      open={workPlanExpanded}
      stepLog={run.stepLog}
      t={t}
      todos={answerWritten ? todosAsAnswered(run.todos ?? [], run.stepLog) : run.todos ?? []}
    />
  ) : null

  return (
    <motion.div
      animate={{ opacity: 1, y: 0 }}
      className="space-y-2"
      initial={reduceMotion || historical ? false : { opacity: 0, y: 6 }}
      transition={appMotion.card}
    >
      {/* The question follows the chat mode's user-message pattern to
          the letter (meta line above, tone-aware bubble below) so Agent
          Desk and Chat read as ONE design language. */}
      {/* Meta line, sent-comments box and bubble are SIBLINGS in a
          right-aligned column: each sizes to its own content under
          the same cap, so expanding the box never re-widens the bubble
          — the box may simply be wider than the bubble. */}
      <div className="flex min-w-0 flex-col items-end">
        <div className="mb-1 flex max-w-[min(72%,44rem)] flex-wrap items-center justify-end gap-x-2 gap-y-0.5 t-meta-sm font-semibold text-muted-foreground">
            <span>{run.access?.mode === 'shared' ? t.sharing.owner : t.chat.you}</span>
            <span className="whitespace-nowrap tabular-nums">
              {formatMessageTimestamp(run.createdAt, locale)}
            </span>
            {run.autonomy && (
              <span className="rounded-full border border-border bg-background px-1.5 py-px t-hint font-semibold">
                {autonomyModeLabel(run.autonomy, t)}
              </span>
            )}
            {tierBadge && (
              <span
                className={cn(
                  'rounded-full border px-1.5 py-px t-hint font-semibold',
                  tierBadge.deep
                    ? 'border-brand/30 bg-brand-subtle text-brand'
                    : 'border-border bg-background',
                )}
                data-testid="agent-run-tier"
              >
                {tierBadge.label}
              </span>
            )}
          </div>
          {run.canvasContextMeta
            && run.canvasContextMeta.comments.length > 0 && (
            <div className="mb-1.5 max-w-[min(72%,44rem)] rounded-md border border-border/70 bg-surface/60 text-left">
              {/* The chat chain-trace design language — full-width
                  header button, bordered rows — records which comments
                  rode this submission (replay-durable). The box sizes to
                  its own content and may exceed the bubble's width when
                  expanded, because it is a SIBLING of the bubble rather
                  than its container. */}
              <button
                aria-expanded={contextExpanded}
                className="flex w-full items-center gap-1.5 px-2.5 py-1.5 text-left t-meta-sm font-semibold text-muted-foreground transition hover:text-foreground"
                onClick={() => setContextExpanded((current) => !current)}
                type="button"
              >
                <MessageSquareText className="size-3.5 shrink-0" />
                <span className="min-w-0 flex-1 truncate">
                  {countLabel(
                    run.canvasContextMeta.comments.length,
                    t.agent.timeline.sentCanvasCommentsOne,
                    t.agent.timeline.sentCanvasComments,
                  )
                    .replace(
                      '{name}',
                      () => artifactNames?.[run.canvasContextMeta!.artifactId]
                        || t.agent.canvas.views.document,
                    )}
                </span>
                <ChevronRight
                  className={cn(
                    'size-3.5 shrink-0 transition-transform',
                    contextExpanded && 'rotate-90',
                  )}
                />
              </button>
              {contextExpanded && (
                <div className="border-t border-border/70 px-2.5 py-1">
                  {run.canvasContextMeta.comments.map((comment, index) => (
                    <div
                      className="flex min-w-0 gap-1.5 border-b border-border/40 py-1 last:border-0"
                      key={index}
                    >
                      <span className="grid size-4 shrink-0 place-items-center rounded-[4px] bg-brand-subtle t-hint font-semibold tabular-nums text-brand">
                        {index + 1}
                      </span>
                      <span className="min-w-0 t-meta-sm">
                        <span className="text-muted-foreground">
                          „{comment.quotePreview}“
                        </span>{' '}
                        <span className="text-foreground">
                          {comment.comment}
                        </span>
                      </span>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
          <div className="inqtrix-user-bubble min-w-0 max-w-[min(72%,44rem)] rounded-lg px-3 py-2.5 text-sm leading-6 shadow-card">
            <ClippedQuestion readRun={actions.readRun} run={run} />
          </div>
          {/* The rules this turn ran under, each with the revision it is
              frozen at — the one thing the question text cannot show. */}
          {run.requirementMeta && run.requirementMeta.rules.length > 0 && (
            <p className="mt-1 flex max-w-[min(72%,44rem)] items-center gap-1 t-hint text-muted-foreground">
              <BookOpen aria-hidden="true" className="size-3 shrink-0" />
              <span className="min-w-0 break-words" data-testid="agent-run-requirement">
                {requirementLine(run.requirementMeta, ruleTitles, t)}
              </span>
            </p>
          )}
      </div>

      {inputs}
      <section
        aria-label={completed && !run.partialResult ? t.agent.timeline.recapTitle : undefined}
        className="@container/turn mx-1 min-w-0 mb-1!"
        data-run-recap={completed ? run.partialResult ? 'partial' : 'complete' : undefined}
        data-testid={isActive ? 'agent-run-status' : undefined}
      >
        <div className={cn(
          'flex min-h-control-sm flex-wrap items-center gap-y-1 t-meta-sm text-muted-foreground',
          isActive ? 'gap-x-1 @md/turn:gap-x-1.5' : 'gap-x-2',
        )}>
          <span className="t-list text-foreground">{t.chat.assistant}</span>
          {(draftLabel || answerState === 'stopped') && (
            <span>
              {draftLabel === 'draft-reviewing'
                ? t.agent.timeline.answerDraftReviewing
                : draftLabel === 'draft-unreviewed'
                  ? t.agent.timeline.answerDraftUnreviewed
                  : t.agent.timeline.answerStopped}
            </span>
          )}
          {isActive && (
            <AgentActivityLine
              className="min-w-0 flex-1 @max-[21rem]/turn:min-h-[2lh]"
              gate={gate}
              text={runHeadline(run, t)}
            />
          )}
          {!isActive && run.finishedAt && (
            <time className="whitespace-nowrap tabular-nums" dateTime={run.finishedAt}>
              {formatMessageTimestamp(run.finishedAt, locale)}
            </time>
          )}
          {!isActive && model && (
            <span className="min-w-0 [overflow-wrap:anywhere]" data-testid="agent-answer-model" title={run.modelResolution?.modelSource}>
              {model}
            </span>
          )}
          {!showLiveWork && hasHistory && (
            <button
              aria-controls={historyId}
              aria-expanded={historyExpanded}
              aria-label={stepCount ? `${t.agent.timeline.history} · ${summary}` : summary}
              className="inline-flex min-h-control-sm items-center gap-1 whitespace-nowrap rounded-sm t-meta text-muted-foreground transition-colors hover:text-foreground inqtrix-focus"
              onClick={() => {
                if (!historyExpanded) onHistoryOpen?.()
                setHistoryExpanded(!historyExpanded)
              }}
              type="button"
            >
              {isActive ? (
                <><ListChecks aria-hidden className="icon-sm" />{hiddenCount ? null : stepCount || null}</>
              ) : summary}
              <ChevronRight aria-hidden="true" className={cn(
                'icon-xs shrink-0 motion-safe:transition-transform', historyExpanded && 'rotate-90',
              )} />
            </button>
          )}
          {isActive && (
            <RunClock
              capacitySince={capacitySince}
              clockOffset={run.clockOffsetSeconds}
              queuedSince={run.status === 'queued' ? run.queuedSince : undefined}
              startedAt={run.startedAt}
              waitedSeconds={run.waitedSeconds}
              waitingSince={run.waitingSince}
            />
          )}
          {isActive && canEditAgentRun(run) && (
            <Button
              aria-label={t.agent.composer.stop}
              onClick={() => actions.onCancelRun(run.runId)}
              size="icon"
              type="button"
              variant="ghost"
            >
              <X className="icon-sm" />
            </Button>
          )}
        </div>
        {isActive && (
          <RunQuietLine
            clockOffset={run.clockOffsetSeconds}
            lastProgressAt={run.lastProgressAt}
            t={t}
            waiting={gate || run.status === 'queued' || capacitySince !== undefined}
          />
        )}
        {completed && run.partialResult && (
          <p className="flex items-center gap-1.5 t-list text-warning">
            <CirclePause className="icon-sm shrink-0" />
            {t.agent.timeline.recapPartialTitle}
          </p>
        )}
        {completed && completionRecap.outcome === 'missing' && (
          <p className="t-meta text-muted-foreground">{t.agent.timeline.recapNoOutcome}</p>
        )}
        {completed && typeof completionRecap.outcome === 'object' && run.outcome && (
          <div>
            <p className="t-meta text-muted-foreground">{completionRecap.outcome.summary}</p>
            {reviewLocation === 'recap' && <ReviewDetails outcome={run.outcome} t={t} />}
          </div>
        )}
        {!completed && runSettings.length > 0 && (
          <RunSettingsLine modelSource={run.modelResolution?.modelSource} settings={runSettings} t={t} />
        )}
        {hasHistory && (
          <motion.div
            animate={showSteps ? { height: 'auto', opacity: 1 } : { height: 0, opacity: 0 }}
            aria-hidden={!showSteps}
            className={cn('overflow-hidden', !showSteps && (reduceMotion ? 'hidden' : 'invisible'))}
            id={historyId}
            inert={!showSteps ? true : undefined}
            initial={false}
            transition={reduceMotion ? { duration: 0 } : appMotion.list}
          >
            <div className="my-1 space-y-1 border-l border-border py-1 pl-3">
              {facts.length > 0 && (
                <p className="t-meta tabular-nums text-muted-foreground">{facts.join(' · ')}</p>
              )}
              {completed && runSettings.length > 0 && (
                <RunSettingsLine modelSource={run.modelResolution?.modelSource} settings={runSettings} t={t} />
              )}
              <BudgetMeter run={run} />
              {/* The bound of the log hides its oldest steps visibly: their
                  number, and the way to read them from the run's events. */}
              {hiddenCount > 0 && (
                <p
                  className="flex flex-wrap items-center gap-x-1.5 t-meta text-muted-foreground"
                  data-testid="agent-hidden-steps"
                >
                  <span>
                    {countLabel(hiddenCount, t.agent.progress.hiddenStepsOne, t.agent.progress.hiddenSteps)}
                  </span>
                  <span aria-hidden="true">·</span>
                  <Button onClick={showOlderSteps} size="sm" type="button" variant="link">
                    {t.agent.progress.showAllSteps}
                  </Button>
                  {olderFailed && <span role="status">{t.agent.progress.hiddenStepsFailed}</span>}
                </p>
              )}
              {groups.map((item) => item.kind === 'sections' ? (
                <SectionLines
                  active={isActive && item.entries[item.entries.length - 1] === run.stepLog[run.stepLog.length - 1]}
                  entries={item.entries}
                  key={`sections-${item.seq}`}
                  t={t}
                />
              ) : item.kind === 'evidence' ? (
                <EvidenceReadGroup
                  entries={item.entries}
                  historical={historical}
                  key={`evidence-${item.seq}`}
                  runStatus={run.status}
                  t={t}
                />
              ) : (
                <StreamEntry
                  actions={actions}
                  artifactNames={artifactNames}
                  entry={item.entry}
                  historicalRun={historical}
                  isLatest={isActive && item.entry === run.stepLog[run.stepLog.length - 1]}
                  key={item.entry.seq}
                  locale={locale}
                  run={run}
                  t={t}
                />
              ))}
              {turn && <ModelTurnLine entry={turn} locale={locale} t={t} />}
            </div>
          </motion.div>
        )}
      </section>

      {answer || draft || live ? (
        <AgentAnswerBlock
          actions={actions}
          answer={answer}
          artifactRows={artifactRows}
          draft={draft}
          presentation={presentation}
          run={run}
          t={t}
          workPlan={workPlan}
        />
      ) : (
        artifactRows && <div className="px-1">{artifactRows}</div>
      )}

      {(run.status === 'failed' || run.status === 'cancelled') && (
        <div className="flex items-start gap-2 px-1" data-testid="agent-run-end">
          {stopped
            ? <X className="mt-0.5 icon-sm shrink-0 text-muted-foreground" />
            : <AlertTriangle className="mt-0.5 icon-sm shrink-0 text-destructive" />}
          <div className="min-w-0">
            <p className={cn('break-words t-meta', stopped ? 'text-muted-foreground' : 'text-destructive/90')}>
              {run.status === 'cancelled'
                ? bindingEndText(run, t) ?? t.agent.timeline.cancelled
                : (run.error || run.errorCode)
                  ? t.agent.timeline.taskFailed.replace(
                    '{error}',
                    () => runFailureText(run.error ?? '', t, run.errorCode),
                  )
                  : t.agent.timeline.failure}
            </p>
            {offersRestart(run) && (
              <>
                <button
                  aria-describedby={`agent-run-restart-hint-${run.runId}`}
                  className="mt-1 inline-flex items-center gap-1.5 t-meta text-foreground underline underline-offset-2 hover:opacity-80"
                  data-testid="agent-run-restart"
                  onClick={() => actions.onRestartRun(run)}
                  title={t.agent.timeline.restartRunHint}
                  type="button"
                >
                  <RotateCcw className="icon-xs" />
                  {t.agent.timeline.restartRun}
                </button>
                <span className="sr-only" id={`agent-run-restart-hint-${run.runId}`}>
                  {t.agent.timeline.restartRunHint}
                </span>
                {actions.restartNotice?.runId === run.runId
                  && actions.restartNotice.kind === 'read_failed' && (
                  <p
                    className="mt-1 break-words t-meta text-destructive/90"
                    data-testid="agent-run-restart-failed"
                    role="alert"
                  >
                    {t.agent.timeline.restartReadFailed}
                  </p>
                )}
                {actions.restartNotice?.runId === run.runId
                  && actions.restartNotice.kind === 'replace' && (
                  <div
                    className="mt-1 flex flex-wrap items-center gap-x-3 gap-y-1"
                    data-testid="agent-run-restart-replace"
                    role="group"
                  >
                    <p className="t-meta text-foreground" role="status">
                      {t.agent.timeline.restartReplacePrompt}
                    </p>
                    <button
                      className="t-meta text-foreground underline underline-offset-2 hover:opacity-80"
                      data-testid="agent-run-restart-replace-confirm"
                      onClick={actions.onConfirmRestart}
                      type="button"
                    >
                      {t.agent.timeline.restartReplace}
                    </button>
                    <button
                      className="t-meta text-muted-foreground underline underline-offset-2 hover:opacity-80"
                      onClick={actions.onDismissRestart}
                      type="button"
                    >
                      {t.agent.timeline.restartKeepDraft}
                    </button>
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      )}

      {(run.error || run.errorCode)
        && run.status !== 'failed'
        && run.status !== 'cancelled' && (
        <p
          className="flex items-start gap-1.5 px-1 t-meta text-destructive/90"
          data-testid="agent-run-surface-error"
          role="status"
        >
          <AlertTriangle className="mt-0.5 icon-xs shrink-0" />
          <span className="min-w-0 break-words">
            {runFailureText(run.error ?? '', t, run.errorCode)}
          </span>
        </p>
      )}

      {isActive && transportDegraded && (
        <p className="flex items-center gap-1.5 px-1 t-hint text-muted-foreground">
          <AlertTriangle className="icon-xs shrink-0 text-warning" />
          {t.agent.timeline.transportDegraded}
        </p>
      )}
      {/* Neither the stack nor the stream may carry the text while it is
          written; the answer still comes whole. */}
      {isActive && (liveTextOff || liveTextDegraded(run.liveAnswer)) && (
        <p className="flex items-center gap-1.5 px-1 t-hint text-muted-foreground" data-testid="agent-live-text-off">
          <Info className="icon-xs shrink-0" />
          {t.agent.timeline.liveTextOff}
        </p>
      )}
      {/* The answer block carries the plan as soon as it stands, as a
          draft too. */}
      {!answer && !draft && !live && workPlan && (
        <div className="px-1">{workPlan}</div>
      )}
    </motion.div>
  )
}

/** The model-reported work plan; execution activity is shown separately.
 * The list is a report the model writes when it wants to, with no beat of
 * its own, so it carries no age. */
function AgentTodoList({
  folded,
  onToggle,
  open,
  stepLog,
  t,
  todos,
}: {
  /** Once the answer is written, and after the run ended, the list folds
   * to its headline ("3/3 erledigt") until the reader opens it. */
  folded: boolean
  onToggle: () => void
  open: boolean
  stepLog: AgentStepEntry[]
  t: TranslationDictionary
  todos: { content: string; status: string }[]
}) {
  const doneCount = todos.filter((todo) => todo.status === 'completed').length
  const showItems = !folded || open
  return (
    <div
      className="rounded-lg border border-border/60 bg-muted/30 px-2.5 py-1.5"
      data-testid="agent-todo-list"
    >
      <p className="t-caption text-muted-foreground">
        {folded ? (
          <button
            aria-expanded={open}
            className="inline-flex items-center gap-1 uppercase tracking-wide hover:text-foreground"
            data-testid="agent-todo-toggle"
            onClick={onToggle}
            type="button"
          >
            <span aria-hidden="true">{open ? '▾' : '▸'}</span>
            {t.agent.timeline.todoTitle}
            {' · '}
            {t.agent.timeline.todoDone
              .replace('{done}', String(doneCount))
              .replace('{total}', String(todos.length))}
          </button>
        ) : (
          t.agent.timeline.todoTitle
        )}
      </p>
      {showItems && (
      <ul className="mt-1 space-y-0.5">
        {todos.map((todo, index) => {
          const done = todo.status === 'completed'
          const active = todo.status === 'in_progress'
          const steps = todoStepText(todoStepStats(stepLog, index), t)
          return (
            <li
              className={cn(
                'flex items-start gap-1.5 t-meta',
                done
                  ? 'text-muted-foreground line-through'
                  : active
                    ? 'text-foreground/90'
                    : 'text-muted-foreground',
              )}
              key={`${index}:${todo.content}`}
            >
              {done ? (
                <Check className="mt-0.5 icon-xs shrink-0 text-success/80" />
              ) : active ? (
                <span
                  aria-hidden="true"
                  className="mt-1.5 size-1.5 shrink-0 rounded-full bg-brand"
                />
              ) : (
                <span
                  aria-hidden="true"
                  className="mt-1.5 size-1.5 shrink-0 rounded-full border border-muted-foreground/50"
                />
              )}
              <span className="min-w-0 break-words">
                {todo.content}
                {steps && (
                  <span className="ml-1.5 t-hint tabular-nums text-muted-foreground">
                    {steps}
                  </span>
                )}
              </span>
            </li>
          )
        })}
      </ul>
      )}
    </div>
  )
}

/** One isolated 1 s tick for a span that shows time: only the span repaints. */
function useSecondTick(): void {
  const [, setTick] = useState(0)
  useEffect(() => {
    // A plain interval: rAF pauses in background tabs.
    const id = window.setInterval(() => setTick((n) => n + 1), 1000)
    return () => window.clearInterval(id)
  }, [])
}

/** Server time now (s): the client clock minus the measured offset. */
function serverNow(clockOffset: number | undefined): number {
  return Date.now() / 1000 - (clockOffset ?? 0)
}

/**
 * The run line's clock, in server time, so a skewed client clock neither
 * invents nor hides time: while the run waits for the person, how long this
 * wait has lasted; otherwise how long the run has worked, its waits for the
 * person left out (`runClockSeconds`).
 */
function RunClock({
  capacitySince,
  clockOffset,
  queuedSince,
  startedAt,
  waitedSeconds,
  waitingSince,
}: {
  capacitySince: number | undefined
  clockOffset: number | undefined
  queuedSince: number | undefined
  startedAt: string | undefined
  waitedSeconds: number | undefined
  /** Set while the run waits for the person. */
  waitingSince: number | undefined
}) {
  useSecondTick()
  const seconds = runClockSeconds({
    now: serverNow(clockOffset), startedAt, waitedSeconds, waitingSince: queuedSince ?? capacitySince ?? waitingSince,
  })
  if (seconds === null || (queuedSince !== undefined && seconds < 5)) return null
  return (
    <span
      className="shrink-0 t-meta-sm tabular-nums text-muted-foreground"
      data-clock={queuedSince !== undefined ? 'queue' : capacitySince !== undefined ? 'capacity' : waitingSince === undefined ? 'work' : 'wait'}
      data-testid="agent-run-clock"
    >
      {formatDuration(seconds)}
    </span>
  )
}

/**
 * One calm line under the run line once a minute passed without any event
 * of the run, counted from the newest event's own time (`runQuietMinutes`):
 * "Keine neuen Zwischenstände seit 1 min". It says a fact, warns of nothing,
 * and is no live region.
 */
function RunQuietLine({
  clockOffset,
  lastProgressAt,
  t,
  waiting,
}: {
  clockOffset: number | undefined
  lastProgressAt: number | undefined
  t: TranslationDictionary
  waiting: boolean
}) {
  useSecondTick()
  const minutes = runQuietMinutes({ lastProgressAt, now: serverNow(clockOffset), waiting })
  if (minutes === null) return null
  return (
    <p className="mt-0.5 t-hint text-muted-foreground" data-testid="agent-run-quiet">
      {fill(t.agent.timeline.noNewProgress, { minutes })}
    </p>
  )
}

/** The run's conditions as one quiet line (see `runSettingsSummary`). */
function RunSettingsLine({
  className,
  modelSource,
  settings,
  t,
}: {
  className?: string
  /** Where the model came from (live resolution only) — a tooltip, not
   * a claim: after a reload it is honestly absent. */
  modelSource?: string
  settings: readonly string[]
  t: TranslationDictionary
}) {
  return (
    <p
      aria-label={t.agent.timeline.recapSettingsLabel}
      className={cn('t-meta-sm text-muted-foreground', className)}
      data-testid="agent-run-settings"
      title={modelSource}
    >
      {settings.join(' \u00b7 ')}
    </p>
  )
}

function completionFacts(recap: ReturnType<typeof agentRunCompletionRecap>, t: TranslationDictionary) {
  return [
    recap.referenceCount > 0
      ? countLabel(
        recap.referenceCount,
        t.agent.timeline.recapReferencesOne,
        t.agent.timeline.recapReferences,
      )
      : '',
    recap.elapsedSeconds !== undefined
      ? t.agent.timeline.recapElapsed.replace(
        '{duration}',
        () => formatDuration(recap.elapsedSeconds!),
      )
      : '',
    // The wait for the person stands apart from the run's work.
    recap.waitedSeconds !== undefined
      ? t.agent.timeline.recapWaited.replace(
        '{duration}',
        () => formatDuration(recap.waitedSeconds!),
      )
      : '',
  ].filter(Boolean)
}

function ArtifactFileRows({
  actions,
  artifactNames,
  expandedDiffs,
  historical,
  onToggleDiff,
  reduceMotion,
  run,
  t,
}: {
  actions: AgentTimelineActions
  artifactNames?: Record<string, string>
  expandedDiffs: Record<string, boolean>
  historical: boolean
  onToggleDiff: (artifactId: string) => void
  reduceMotion: boolean
  run: AgentRunRecord
  t: TranslationDictionary
}) {
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap items-center gap-1.5">
        {run.touchedArtifacts.map((touched) => {
          // File-row identity: the derived session file name leads;
          // title stays the honest fallback while the session index
          // has not loaded (never a fake unsuffixed name).
          const label = artifactNames?.[touched.artifactId]
            || touched.title
            || run.artifacts[touched.artifactId]?.title
            || t.agent.canvas.views.document
          // The ± badge needs a diffable base revision AND a complete
          // server-counted sum — otherwise it stays honestly absent.
          const showDelta = touched.fromRevision >= 1
            && touched.linesAdded !== undefined
            && touched.linesRemoved !== undefined
          const expanded = Boolean(expandedDiffs[touched.artifactId])
          return (
            <motion.span
              animate={{ opacity: 1, y: 0 }}
              className="inline-flex h-control-sm min-w-0 max-w-80 items-stretch overflow-hidden rounded-full border border-border bg-surface t-hint font-semibold text-muted-foreground"
              // Same live-boundary rule as the step rows: only a chip
              // that arrived on the live side of its stream rises.
              initial={
                reduceMotion || historical || !touched.arrivedLive
                  ? false
                  : { opacity: 0, y: 4 }
              }
              key={touched.artifactId}
              transition={appMotion.list}
            >
              <button
                className="inline-flex min-w-0 items-center gap-1.5 pl-2.5 pr-2 transition-colors hover:text-foreground"
                onClick={() => actions.onOpenCanvas({
                  artifactId: touched.artifactId,
                  runId: run.runId,
                  view: 'document',
                })}
                // Full name stays reachable at the visual cut.
                title={label}
                type="button"
              >
                <FileText className="icon-xs shrink-0" />
                <span className="truncate">{label}</span>
                <span className="shrink-0 rounded-full border border-border bg-background px-1.5 py-px t-hint font-semibold">
                  {touched.created
                    ? t.agent.timeline.artifactCreated
                    : t.agent.timeline.artifactUpdated}
                </span>
              </button>
              {showDelta && (
                <button
                  aria-expanded={expanded}
                  aria-label={t.agent.timeline.artifactDiff
                    .replace('{from}', String(touched.fromRevision))
                    .replace('{to}', String(touched.revision))}
                  className="inline-flex shrink-0 items-center gap-1 border-l border-border px-2 tabular-nums transition-colors hover:bg-background"
                  onClick={() => onToggleDiff(touched.artifactId)}
                  title={t.agent.timeline.artifactDiff
                    .replace('{from}', String(touched.fromRevision))
                    .replace('{to}', String(touched.revision))}
                  type="button"
                >
                  <span className="text-success">
                    +{touched.linesAdded}
                  </span>
                  <span className="text-destructive">
                    −{touched.linesRemoved}
                  </span>
                  <ChevronRight
                    className={cn(
                      'size-3 shrink-0 transition-transform',
                      expanded && 'rotate-90',
                    )}
                  />
                </button>
              )}
            </motion.span>
          )
        })}
      </div>
      {run.touchedArtifacts
        .filter((touched) => expandedDiffs[touched.artifactId])
        .map((touched) => (
          <ArtifactInlineDiff
            actions={actions}
            artifactId={touched.artifactId}
            fromRevision={touched.fromRevision}
            key={touched.artifactId}
            runId={run.runId}
            t={t}
            toRevision={touched.revision}
          />
        ))}
    </div>
  )
}

/**
 * Inline hunk diff of one turn's revision span: changed regions
 * only — git-style context, visible "unchanged lines" gaps, an inner
 * scroll bound — with the canvas full-document diff one click away.
 */
function ArtifactInlineDiff({
  actions,
  artifactId,
  fromRevision,
  runId,
  t,
  toRevision,
}: {
  actions: AgentTimelineActions
  artifactId: string
  fromRevision: number
  runId: string
  t: TranslationDictionary
  toRevision: number
}) {
  const [plan, setPlan] = useState<DiffHunkPlan | null>(null)
  const [error, setError] = useState<string | null>(null)
  // The actions change with every event of a running run; the revisions do
  // not, so the diff loads once per revision pair through the latest loader.
  const loadRevisionRef = useRef(actions.loadArtifactRevision)
  loadRevisionRef.current = actions.loadArtifactRevision

  useEffect(() => {
    let cancelled = false
    setPlan(null)
    setError(null)
    void Promise.all([
      loadRevisionRef.current(runId, artifactId, fromRevision),
      loadRevisionRef.current(runId, artifactId, toRevision),
    ])
      .then(([from, to]) => {
        if (cancelled) return
        setPlan(diffHunkPlan(from.content_markdown, to.content_markdown))
      })
      .catch(() => {
        if (!cancelled) setError(t.agent.timeline.diffLoadFailed)
      })
    return () => {
      cancelled = true
    }
  }, [artifactId, fromRevision, runId, t, toRevision])

  const gap = (count: number, key: string) => (
    <p
      className="px-2 py-0.5 t-hint text-muted-foreground"
      key={key}
    >
      {countLabel(count, t.agent.timeline.diffSkippedLinesOne, t.agent.timeline.diffSkippedLines)}
    </p>
  )

  return (
    <div className="min-w-0 max-w-4xl rounded-md border border-border bg-surface">
      {error ? (
        <p className="px-2 py-1.5 t-hint text-destructive/90" role="status">
          {error}
        </p>
      ) : plan === null ? (
        <p className="px-2 py-1.5 t-hint text-muted-foreground">…</p>
      ) : (
        <div className="max-h-72 overflow-y-auto py-1 font-mono t-hint leading-5">
          {plan.hunks.map((hunk, hunkIndex) => (
            <div key={hunkIndex}>
              {hunk.skippedBefore > 0
                && gap(hunk.skippedBefore, `gap-${hunkIndex}`)}
              {hunk.lines.map((line, lineIndex) => (
                <p
                  className={cn(
                    'flex min-w-0 gap-2 whitespace-pre-wrap break-words px-2',
                    line.type === 'insert'
                      && 'bg-success/10 text-success',
                    line.type === 'delete'
                      && 'bg-destructive/10 text-destructive',
                    line.type === 'context' && 'text-muted-foreground',
                  )}
                  key={lineIndex}
                >
                  <span aria-hidden="true" className="w-3 shrink-0 select-none">
                    {line.type === 'insert'
                      ? '+'
                      : line.type === 'delete'
                        ? '−'
                        : ' '}
                  </span>
                  <span className="min-w-0 flex-1">{line.text || ' '}</span>
                </p>
              ))}
            </div>
          ))}
          {plan.skippedAfter > 0 && gap(plan.skippedAfter, 'gap-tail')}
        </div>
      )}
      <div className="border-t border-border/70 px-2 py-1">
        <button
          className="t-hint text-muted-foreground transition-colors hover:text-foreground"
          onClick={() => actions.onOpenCanvas({
            artifactId,
            fromRevision,
            runId,
            toRevision,
            view: 'diff',
          })}
          type="button"
        >
          {t.agent.timeline.openFullDiff}
        </button>
      </div>
    </div>
  )
}

function GateLine({ icon: Icon, children }: { icon: LucideIcon; children: React.ReactNode }) {
  return (
    <p className="flex items-start gap-1.5 t-meta text-muted-foreground">
      <Icon aria-hidden className="mt-0.5 icon-xs shrink-0" />
      <span className="min-w-0 break-words">{children}</span>
    </p>
  )
}

/** A written reply stays on the reader's side of the conversation. */
function ClarificationReceipt({ children }: { children: React.ReactNode }) {
  return (
    <div className="my-2 flex min-w-0 justify-end px-1">
      <div className="w-fit max-w-[min(78%,48rem)] space-y-1 border-r border-border/80 py-0.5 pr-2 text-right text-foreground/75">
        {children}
      </div>
    </div>
  )
}

/** The dot that says an answer is still being written: after its text, or
 * alone before the first part arrived. It owns its size, so every such dot
 * of the answer block looks the same; it pulses unless the person asked for
 * reduced motion. */
function WritingDot({
  reduceMotion,
  spaced = false,
  testId,
}: {
  reduceMotion: boolean
  /** Set off from the text it follows. */
  spaced?: boolean
  testId?: string
}) {
  return (
    <span
      aria-hidden="true"
      className={cn(
        'inline-block size-2 rounded-full bg-brand align-middle',
        spaced && 'ml-1',
        !reduceMotion && 'animate-pulse',
      )}
      data-testid={testId}
    />
  )
}

function answerPresentation(
  run: AgentRunRecord,
  answer: AgentArtifactRecord | undefined,
  live: LiveAnswerView | null,
) {
  const draft = run.answerDraft
  // The published answer, once its text is here; until then the draft and
  // the live text stand, so the answer never blanks while it is read.
  const published = isPublishedAnswer(answer)
  // What the current revision of an answer the run did not publish holds:
  // the text a stop cut off, or a draft the run never published.
  const unpublished = answer?.status === 'interrupted'
    ? answer.revisions?.find((revision) => revision.revision === answer.revision)?.status
    : undefined
  const showsDraft = draft !== undefined && !published
  const liveText = !published && !showsDraft && live?.kind === 'text' ? live : null
  const liveBrokenOff = !published && !showsDraft && live?.kind === 'broken_off'
  const body = showsDraft ? draft.markdown : liveText ? liveText.text : answer?.contentMarkdown
  const writing = !showsDraft && !liveText && answer?.status === 'writing'
  const ready = !showsDraft && !liveText && published
  // A completed run published its reviewed answer: while that text is read,
  // the draft stands as it stood during the review. A run that ended without
  // it leaves the draft unreviewed.
  const reviewedAnswerRead = run.status === 'completed' && answer?.status === 'ready'
  const answerState = showsDraft
    ? (isActiveAgentRun(run.status) || reviewedAnswerRead ? 'draft-reviewing' : 'draft-unreviewed')
    : liveText
      ? 'live'
      : unpublished === 'interrupted'
        ? 'stopped'
        : unpublished === 'draft'
          ? 'draft-unreviewed'
          : answer?.status
  // A text that is no published answer stays in the block: no copy of it.
  const provisional = showsDraft || liveText !== null || answerState === 'stopped' || unpublished === 'draft'
  const draftLabel = showsDraft
    ? answerState
    : liveText?.label === 'reviewing'
      ? 'draft-reviewing'
      : liveText?.label === 'unreviewed' || unpublished === 'draft'
        ? 'draft-unreviewed'
        : null
  return { answerState, body, draftLabel, liveBrokenOff, liveText, provisional, ready, showsDraft, writing }
}

/**
 * The chat-form deliverable, rendered FLAT like the chat mode's
 * assistant answers (ChatWorkspace pattern — meta header line, body
 * directly on the surface, NO bubble): only the user question keeps a
 * bubble, so Agent Desk and Chat read as one design language.
 *
 * The text the model writes shows here first, from its first frame and
 * labelled as a draft (`live`), busy while it grows and announced to no
 * screen reader part by part. A reviewed kernel run then shows its draft
 * (`run.answerDraft`) in the same block, so the reviewed answer replaces it
 * in place, and the block says once, politely, that the draft stands. Draft
 * and live text stand until the published answer is here, also while that
 * one is read; a run that ends without it keeps the draft as unreviewed. The
 * reviewed answer then marks what the review changed, and the draft stays
 * one disclosure away. A draft has no copy and no export, and neither has
 * the live text, nor the text a stop cut off.
 */
function AgentAnswerBlock({
  actions,
  answer,
  artifactRows,
  draft,
  presentation,
  run,
  t,
  workPlan,
}: {
  actions: AgentTimelineActions
  answer: AgentArtifactRecord | undefined
  /** The turn's file rows — output belongs to the answer, above
   * its copy bar, not above the run status. */
  artifactRows?: React.ReactNode
  draft: AgentAnswerDraft | undefined
  /** What the answer area shows of the text the model writes. */
  presentation: ReturnType<typeof answerPresentation>
  run: AgentRunRecord
  t: TranslationDictionary
  /** Model-reported work, between the answer and its sources/output controls. */
  workPlan?: React.ReactNode
}) {
  const reduceMotion = Boolean(useReducedMotion())
  const { locale } = useLocale()
  const clipboard = useReadingCopy(actions.saveRegistry, answer?.artifactId)
  const { answerState, body, liveBrokenOff, liveText, provisional, ready, showsDraft, writing } = presentation
  // The record describes the answer the run delivered; once the user
  // edited it, the line would describe text that is gone.
  const outcome = answer ? documentOutcome(run.outcome, answer) : undefined
  // Its marks belong to the published answer, never to the draft.
  const claimMarks = useMemo(
    () => (ready && answer ? artifactClaimMarks(outcome, answer) : []),
    [answer, outcome, ready],
  )
  const claimNote = useClaimNote()
  // The single citation path: the chat answer reuses the
  // canvas machinery \u2014 same refs, same linkify, same label semantics.
  // While writing, labels stay plain text (no chips, no sources yet).
  const references = useMemo(
    () => (provisional || writing || !answer ? [] : agentArtifactReferences(answer.refs)),
    [answer, provisional, writing],
  )
  // Drafts and live text have no final source numbering. Keep their
  // announced labels until the stored answer and its references arrive.
  const reading = useMemo(() => ready && body !== undefined && references.length
    ? readingSources(body, references, locale) : null, [body, ready, references, locale])
  const citationLabels = useMemo(
    () => answerCitationLabels(
      provisional || writing,
      showsDraft ? draft?.referenceLabels : answer?.publicationRefLabels,
      references,
    ),
    [answer?.publicationRefLabels, draft, provisional, references, showsDraft, writing],
  )
  const linkedBody = useMemo(
    () => reading ? reading.linked :
      body !== undefined && citationLabels.length > 0
        ? linkifyAgentArtifactCitations(body, citationLabels)
        : body,
    [body, citationLabels, reading],
  )
  // What the review changed against the draft the reader read; a review
  // that published the draft's own text changes only the state.
  const revisedDraft = ready && draft !== undefined && body !== undefined
    && !reviewKeptDraft(draft.markdown, body)
    ? draft
    : undefined
  const changedLines = useMemo(
    () => (revisedDraft && body !== undefined
      ? reviewChangedLines(revisedDraft.markdown, body)
      : undefined),
    [body, revisedDraft],
  )
  const onCitationClick = (event: MouseEvent<HTMLDivElement>) => {
    const anchor = (event.target as HTMLElement | null)?.closest('a')
    const label = agentCitationLabelFromHref(anchor?.getAttribute('href'))
    if (!label || !answer) return
    const reference = references.find((item) => item.label === label)
    if (!reference) return
    event.preventDefault()
    event.stopPropagation()
    actions.onOpenCanvas({
      artifactId: answer.artifactId,
      label,
      runId: run.runId,
      view: 'evidence',
    })
  }
  const copy = () => {
    if (body === undefined || !answer) return
    void clipboard.copy(reading?.markdown ?? body, actions.exportOptions
      ? { runId: run.runId, artifact: answer, options: actions.exportOptions } : undefined)
  }
  return (
    <div
      className="px-1"
      // Busy while the text grows; no live region holds the text, so a
      // screen reader hears no part of it as it arrives.
      aria-busy={liveText?.streaming || writing ? true : undefined}
      data-numbered-sources={reading ? true : undefined}
      data-answer-state={answerState}
      data-testid="agent-answer"
    >
      {/* The one announcement of the block: once, politely, when the draft
          stands and its review runs. */}
      <span className="sr-only" data-testid="agent-answer-announcement" role="status">
        {answerState === 'draft-reviewing' ? t.agent.timeline.answerDraftAnnouncement : ''}
      </span>
      {liveBrokenOff ? (
        <p className="t-meta text-muted-foreground" data-testid="agent-live-text-broken-off">
          {t.agent.timeline.liveTextInterrupted}
        </p>
      ) : body !== undefined ? (
        <MarkdownSelectionCopyMenu
          aiGenerated
          className="max-w-4xl text-sm leading-snug text-foreground"
          data-testid={provisional ? 'agent-answer-text' : undefined}
          enabled={!provisional}
          markdown={reading?.selectable ?? body}
          onBlurCapture={claimNote.onBlurCapture}
          onClickCapture={(event: MouseEvent<HTMLDivElement>) => {
            claimNote.onClickCapture(event)
            onCitationClick(event)
          }}
          onFocusCapture={claimNote.onFocusCapture}
        >
          <MarkdownRenderer
            changedLines={changedLines}
            claimMarks={claimMarks}
            isStreaming={liveText?.streaming || writing}
            markdown={linkedBody ?? body}
            variant="chat"
          />
          {(liveText?.streaming || writing) && (
            <WritingDot reduceMotion={reduceMotion} spaced testId={liveText?.streaming ? 'agent-answer-caret' : undefined} />
          )}
        </MarkdownSelectionCopyMenu>
      ) : (
        <WritingDot reduceMotion={reduceMotion} />
      )}
      {claimMarks.length > 0 && (
        <ClaimNote
          anchor={claimNote.anchor}
          line={claimNote.line}
          note={claimNote.note}
          onClose={claimNote.close}
        />
      )}
      {!provisional && answer?.status === 'interrupted' && (
        <p className="mt-1 t-meta text-destructive" role="status">
          {t.agent.timeline.answerInterrupted}
        </p>
      )}
      {revisedDraft && (
        <div className="mt-2 max-w-4xl" data-testid="agent-answer-revision">
          <p className="t-meta-sm text-muted-foreground">
            {t.agent.timeline.answerRevisedMarks}
          </p>
          <AgentDisclosure
            summary={t.agent.timeline.answerShowDraft}
            testId="agent-answer-draft"
          >
            <div className="border-l border-border/60 py-1 pl-3 text-sm leading-snug text-muted-foreground">
              <MarkdownRenderer
                markdown={linkifyAgentArtifactCitations(
                  revisedDraft.markdown,
                  answerCitationLabels(true, revisedDraft.referenceLabels, []),
                )}
                variant="chat"
              />
            </div>
          </AgentDisclosure>
        </div>
      )}
      {workPlan && <div className="mt-3 max-w-4xl">{workPlan}</div>}
      {reading?.tail && <MarkdownRenderer markdown={reading.tail} variant="chat" />}
      {ready && answer && reading && (
        <AgentSources
          folded
          reading={reading}
          onOpenEvidence={(label) =>
            actions.onOpenCanvas({
              artifactId: answer.artifactId,
              label,
              runId: run.runId,
              view: 'evidence',
            })}
        />
      )}
      {artifactRows && <div className="mt-2">{artifactRows}</div>}
      {ready && outcome && (
        <RunOutcomeLine className="mt-2 max-w-4xl" outcome={outcome} t={t} />
      )}
      {body !== undefined && ready && answer && (
        <div className="mt-1 flex items-center gap-1">
          <Button
            aria-label={t.agent.timeline.answerCopy}
            onClick={copy}
            disabled={clipboard.blocked || clipboard.state === 'copying'}
            title={clipboard.blocked ? t.agent.canvas.saveBeforeCopy : undefined}
            size="icon"
            type="button"
            variant="ghost"
          >
            {clipboard.state === 'copied' ? (
              <Check className="icon-xs text-success" />
            ) : (
              <Copy className="icon-xs" />
            )}
          </Button>
          <span role="status" className={clipboard.state === 'failed' ? 't-meta text-warning' : 'sr-only'}>
            {clipboard.message}
          </span>
          <Button
            aria-label={t.agent.timeline.answerOpenCanvas}
            onClick={() =>
              actions.onOpenCanvas({
                artifactId: answer.artifactId,
                runId: run.runId,
                view: 'document',
              })}
            size="icon"
            type="button"
            variant="ghost"
          >
            <ExternalLink className="icon-xs" />
          </Button>
        </div>
      )}
    </div>
  )
}

/**
 * How the run's review ended, under the output it describes: the
 * record's summary as one line, what the review did besides it and what
 * it left open each behind a disclosure. Every word is the server's;
 * nothing here is counted.
 */
export function RunOutcomeLine({
  className,
  outcome,
  t,
}: {
  className?: string
  outcome: AgentRunOutcome
  t: TranslationDictionary
}) {
  return (
    <div className={className} data-testid="agent-run-outcome">
      <p className="t-meta-sm text-muted-foreground">{outcome.summary}</p>
      <ReviewDetails outcome={outcome} t={t} />
    </div>
  )
}

function ReviewDetails({ outcome, t }: { outcome: AgentRunOutcome; t: TranslationDictionary }) {
  return (
    <>
      {outcome.details && (
        <AgentDisclosure
          summary={t.agent.timeline.outcomeDetailsToggle}
          testId="agent-run-outcome-details"
        >
          <p className="ml-1.5 break-words border-l border-border/60 py-1 pl-3 t-meta text-muted-foreground">
            {outcome.details}
          </p>
        </AgentDisclosure>
      )}
      {outcome.lines.length > 0 && (
        <AgentDisclosure
          summary={t.agent.timeline.outcomeLinesToggle}
          testId="agent-run-outcome-lines"
        >
          <ul className="ml-1.5 space-y-1 border-l border-border/60 py-1 pl-3">
            {outcome.lines.map((line, index) => (
              <li
                className="break-words t-meta text-muted-foreground"
                data-line-kind={line.kind}
                key={index}
              >
                {line.text}
              </li>
            ))}
          </ul>
        </AgentDisclosure>
      )}
    </>
  )
}

/** The run's model turn while it runs: the word of its kernel row, and under
 * it where the turn stands and how alive its provider calls are, from the
 * progress of the turn. No stored row marks a turn. */
function ModelTurnLine({
  entry,
  locale,
  t,
}: {
  entry: AgentProgressEntry
  locale: Locale
  t: TranslationDictionary
}) {
  const descriptor = describeProgressScope(entry.scopeId)
  return (
    <>
      <p className="flex items-start gap-1.5 t-meta text-muted-foreground" data-testid="agent-model-turn">
        <KeyGlyph iconKey={descriptor?.iconKey ?? 'generic'} />
        <span className="min-w-0 break-words">{translationAt(t, descriptor?.labelKey) ?? ''}</span>
      </p>
      <ProgressRow entry={entry} locale={locale} t={t} />
    </>
  )
}

/** One transcript line, dispatched by step kind. */
function StreamEntry({
  actions,
  artifactNames,
  entry,
  historicalRun = false,
  isLatest = false,
  locale,
  run,
  t,
}: {
  actions: AgentTimelineActions
  /** Session file names by artifact id: tool rows name the document. */
  artifactNames?: Record<string, string>
  entry: AgentStepEntry
  historicalRun?: boolean
  /** Newest line of an ACTIVE run — the only one that types itself. */
  isLatest?: boolean
  locale: Locale
  run: AgentRunRecord
  t: TranslationDictionary
}) {
  switch (entry.kind) {
    case 'phase':
      return <p className="pt-1.5 t-caption text-muted-foreground">{stationLabel(entry.phase, t)}</p>
    case 'activity': {
      const review = reviewRowText(entry, t)
      if (review) {
        return (
          <AgentDisclosure
            icon={<Info aria-hidden className="icon-xs shrink-0" />}
            summary={(
              <>
                {review}
                {entry.findings?.length ? <span className="sr-only"> · {t.agent.timeline.reviewFindingsToggle}</span> : null}
              </>
            )}
            testId="agent-review-findings"
          >
            <ul className="ml-1.5 space-y-1.5 border-l border-border/60 py-1 pl-3 t-meta text-muted-foreground">
              {entry.findings?.map((finding, index) => (
                <li className="min-w-0 break-words" key={`quote-${index}`}>
                  <q className="block text-foreground/80">{finding.quote}</q>
                  {finding.finding}
                </li>
              ))}
              {entry.unapplied?.map((finding, index) => (
                <li className="min-w-0 break-words" key={`reason-${index}`}>{unappliedFindingText(finding, t)}</li>
              ))}
            </ul>
          </AgentDisclosure>
        )
      }
      const delegated = delegatedChildren(run.children, entry.activityKey)
      const question = delegated.length === 1 ? delegated[0].researchQuestion : undefined
      const text = activityStepDisplayText(
        question ? { ...entry, detail: question } : entry,
        t,
        (artifactId) => artifactNames?.[artifactId] ?? run.artifacts[artifactId]?.title,
      )
      if (!text) return null
      // Each invocation keeps its row and its own status when the task settles.
      const failed = entry.status === 'failed'
      const settled = entry.status === 'completed'
      // The tool can return normally even when a delegated assignment did not finish.
      const incomplete = delegated.some(child => child.runStatus === 'failed' || child.runStatus === 'cancelled'
        || (child.runStatus === 'completed' && child.snapshot?.stop_reason))
      const warning = entry.fallback === true || (settled && incomplete)
      const displayText = failed && entry.error
        ? `${text} · ${entry.error}`
        : text
      const line = (
        <p
          className={cn(
            'flex items-start gap-1.5 t-meta',
            entry.taskId && 'pl-5',
            failed
              ? 'text-destructive/90'
              : warning
                ? 'text-warning'
                : 'text-muted-foreground',
          )}
          data-testid="agent-activity-item"
        >
          {failed || warning ? (
            <AlertTriangle className="mt-0.5 icon-xs shrink-0" />
          ) : entry.evidenceLimit ? (
            // A note about the evidence, neither an alarm nor a plain
            // success: the row keeps the muted tone and names the limit.
            <Info className="mt-0.5 icon-xs shrink-0" />
          ) : settled ? (
            <Check className="mt-0.5 icon-xs shrink-0 text-success/80" />
          ) : entry.status === 'unknown' ? (
            // It may already have worked: neither an alarm nor done, a note.
            <Info className="mt-0.5 icon-xs shrink-0" />
          ) : entry.status === 'cancelled' || entry.status === 'declined' ? (
            // Stopped with its run, or declined: neither an alarm nor done.
            <X className="mt-0.5 icon-xs shrink-0" />
          ) : (
            <ActivityGlyph code={entry.activityOperationCode} />
          )}
          <ClampedText text={displayText} />
        </p>
      )
      // Where the call or the model turn of the row stands, under the row,
      // while it runs.
      const progress = stepProgress(run, entry)
      const row = progress ? (
        <>
          {line}
          <ProgressRow entry={progress} locale={locale} t={t} />
        </>
      ) : line
      if (delegated.length === 0) return row
      const storedMission = describeOperation(entry.activityOperationCode)?.rendererId === STORED_MISSION_RENDERER
      if ((settled || failed) && storedMission) {
        // A stored kernel run's delegated MISSION keeps one line of how it
        // ended: its status and its review's summary.
        const ended = delegated.flatMap((child) => childDelegationLine(child, t) ?? [])
        if (ended.length === 0) return row
        return (
          <>
            {row}
            {ended.map((line, index) => (
              <p
                className="flex items-start gap-1.5 pl-5 t-meta text-muted-foreground"
                data-testid="agent-child-delegation"
                key={index}
              >
                <span className="min-w-0 break-words">{line}</span>
              </p>
            ))}
          </>
        )
      }
      if ((settled || failed) && !incomplete) return row
      // A delegation is ONE tool row that can own the run for tens of
      // minutes. Each of its children reports phase and task all along;
      // this is where that reaches the reader.
      return (
        <>
          {row}
          <DelegatedChildRows actions={actions} delegated={delegated} locale={locale} run={run} t={t} />
        </>
      )
    }
    case 'plan': {
      // A plan of a stored run of the retired mission engine: the line it
      // showed, as text — no plan view stands behind it any more.
      const label = (
        entry.autoApproved
          ? t.agent.timeline.planRevisedAuto
          : entry.version !== undefined && entry.version > 1
            ? t.agent.timeline.planRevised
            : t.agent.timeline.planProposed
      ).replace('{version}', String(entry.version ?? 1))
      return (
        <p className="flex items-center gap-1.5 t-meta text-foreground/85">
          <ListChecks className="icon-xs shrink-0 text-muted-foreground" />
          <span className="min-w-0 break-words">{label}</span>
        </p>
      )
    }
    case 'task_started':
    case 'task_finished':
    case 'task_failed': {
      // A task of a stored mission run, as text: its start line until
      // its outcome line follows, then the outcome alone.
      if (entry.kind === 'task_started' && taskStartConcluded(entry, run.stepLog)) {
        return null
      }
      const { title, result } = retiredTaskRow(entry, run.stepLog)
      const outcome = retiredTaskOutcome(entry, result, t)
      return (
        <div className="flex items-start gap-1.5 py-1 pl-0.5" data-testid="agent-task-row">
          <RetiredTaskGlyph active={isActiveAgentRun(run.status)} entry={entry} />
          <div className="min-w-0 flex-1 t-meta">
            <p
              className={cn(
                'break-words font-medium',
                outcome?.tone === 'warning'
                  ? 'text-warning'
                  : outcome?.tone === 'destructive'
                    ? 'text-destructive/90'
                    : 'text-foreground/85',
              )}
            >
              {title}
            </p>
            {outcome && (
              <p className="mt-0.5 break-words pr-1 text-muted-foreground">
                {outcome.text}
              </p>
            )}
          </div>
        </div>
      )
    }
    case 'clarification_answered': {
      const clarification = run.clarifications.find(
        (item) => item.clarificationId === entry.clarificationId,
      )
      if (!clarification) return null
      const lines = clarificationAnswerSummary(clarification)
      if (lines.length === 0) return null
      return (
        <ClarificationReceipt>
          {lines.map((line) => (
            <p
              className="break-words t-meta text-foreground/90"
              key={line.prompt}
            >
              <span className="text-muted-foreground">{line.prompt}</span>
              {` — ${line.answer}`}
            </p>
          ))}
        </ClarificationReceipt>
      )
    }
    case 'approval_decided': {
      const approval = run.approvals.find(
        (item) => item.approvalId === entry.approvalId,
      )
      // The kind from the row, else from the request line of the same
      // gate; a gate whose kind is unknown gets the plain receipt.
      const kind = approval?.kind ?? requestedApprovalKind(run.stepLog, entry.approvalId)
      const status = entry.detail ?? approval?.status ?? ''
      const label = kind === 'tool' && status === 'approved' && approval?.decisionPayload?.approval_scope === 'run'
        ? t.agent.timeline.gateGrantedForRun
        : decisionLabel(kind, status, t)
      if (!label) return null
      const icon = status === 'approved' ? ShieldCheck
        : status === 'edited' ? PenLine
          : status === 'rejected' ? XCircle : Shield
      return <GateLine icon={icon}>{label}</GateLine>
    }
    case 'narration': {
      // The model's prose or a stored line as it came; a runtime line in
      // its own language, from its template.
      const text = narrationText(entry, run.outcome)
      // A finished task's narration repeats its row's result line.
      if (!text || taskResultShownByRow(entry, run)) return null
      // Keep the counted review step, with its verdict only under the
      // answer. A missing verdict must never read as a successful review.
      if (entry.narrationId === KERNEL_REVIEW_NARRATION_ID) {
        if (entry.open) return <p className="t-meta text-muted-foreground">{t.agent.stations.critic}</p>
        if (answerReviewLocation(run)) {
          const checked = run.outcome?.review === 'completed'
          const Icon = checked ? Check : Info
          return (
            <p className="flex items-center gap-1.5 t-meta text-muted-foreground">
              <Icon aria-hidden className="icon-xs" />
              {checked ? t.agent.phases.review.done : t.agent.stations.critic}
            </p>
          )
        }
      }
      return (
        <NarrationText
          animate={shouldAnimateAgentNarration({
            entry,
            historicalRun,
            isLatest,
          })}
          text={text}
        />
      )
    }
    case 'notice': {
      const label = noticeDisplayText(entry, t)
      if (!label) return null
      const calm = noticeTone(entry) === 'calm'
      const Icon = calm ? Info : AlertTriangle
      return (
        <p
          className={cn('flex items-start gap-1.5 t-meta', calm ? 'text-muted-foreground' : 'text-warning')}
          data-testid="agent-notice-item"
        >
          <Icon className="mt-0.5 icon-xs shrink-0" />
          <span className="min-w-0 break-words">{label}</span>
        </p>
      )
    }
    case 'gate_requested': {
      // The request marker stays visible even when its row is gone —
      // unlike the decision receipts, history must never lose WHAT was
      // asked (the rows only enrich the line).
      const clarification = entry.clarificationId
        ? run.clarifications.find(
          (item) => item.clarificationId === entry.clarificationId,
        )
        : undefined
      const approval = entry.approvalId
        ? run.approvals.find(
          (item) => item.approvalId === entry.approvalId,
        )
        : undefined
      const label = entry.clarificationId
        ? t.agent.timeline.gateRequestedClarification
        : gateRequestedLabel(entry.detail ?? approval?.kind ?? '', t)
      const detail = clarification?.question ?? ''
      // The result requirement shaped every section of the report. It
      // lived only in the decision payload, so after the gate closed
      // the user had no way to see what was still in force.
      const guidance = approval ? decidedReportGuidance([approval]) : ''
      return (
        <div className="space-y-0.5">
          <GateLine icon={entry.clarificationId ? MessageSquareText : Shield}>
            {label}
            {detail ? ` · ${detail}` : ''}
          </GateLine>
          {guidance && <GateGuidanceLine guidance={guidance} />}
        </div>
      )
    }
    case 'presented': {
      // A type the desk has no handler for, as the server's catalog
      // presents it: its words from their key, then the fields it names.
      const label = translationAt(t, entry.labelKey)
      if (!label) return null
      return (
        <p className="t-meta text-muted-foreground" data-testid="agent-presented-item">
          <span className="min-w-0 break-words">
            {label}
            {entry.detail ? ` · ${entry.detail}` : ''}
          </span>
        </p>
      )
    }
    default:
      return null
  }
}

/**
 * The result requirement in force after a decided plan gate of a stored
 * run of the retired mission engine — the text the user typed, never the
 * composed prompt text with its rule markers.
 *
 * Presence decides, in decision order: an approval that carried no
 * requirement key leaves the earlier one standing, an explicitly emptied
 * one clears it. Only plan and replan gates carried it.
 */
function decidedReportGuidance(
  approvals: readonly AgentApprovalRecord[],
): string {
  let effective = ''
  for (const approval of approvals) {
    if (approval.kind !== 'plan' && approval.kind !== 'replan') continue
    if (approval.status === 'pending') continue
    const payload = approval.decisionPayload
    // The parts, when the decision kept them; older decisions have only
    // the composed value and fall back to it.
    if (payload && 'report_requirement' in payload) {
      const requirement = payload.report_requirement
      const freeText =
        requirement && typeof requirement === 'object'
          ? (requirement as { free_text?: unknown }).free_text
          : undefined
      effective = typeof freeText === 'string' ? freeText.trim() : ''
      continue
    }
    if (!payload || !('report_guidance' in payload)) continue
    const value = payload.report_guidance
    effective = typeof value === 'string' ? value.trim() : ''
  }
  return effective
}

/** The result requirement of a decided plan gate, collapsed by default.
 *
 * Collapsed because it can be 2000 characters and the transcript is a
 * conversation, not a form; present because a requirement the user
 * cannot re-read is one they have to remember. */
function GateGuidanceLine({ guidance }: { guidance: string }) {
  const { t } = useLocale()
  const [expanded, setExpanded] = useState(false)
  return (
    <div className="pl-[1.125rem]">
      <button
        aria-expanded={expanded}
        className="flex items-center gap-1 t-hint text-muted-foreground transition-colors hover:text-foreground"
        onClick={() => setExpanded((current) => !current)}
        type="button"
      >
        <ChevronRight
          className={cn(
            'icon-xs transition-transform',
            expanded && 'rotate-90',
          )}
        />
        {t.agent.timeline.reportGuidanceEffective}
      </button>
      {expanded && (
        <p className="mt-0.5 whitespace-pre-line break-words t-meta text-foreground/85">
          {guidance}
        </p>
      )}
    </div>
  )
}


/** How a runtime notice row reads: `calm` for a status the run is still
 * working through (the evidence is not yet sufficient), `warning` for
 * something that went wrong or was cut. Exported for unit tests. */
export function noticeTone(entry: Pick<AgentStepEntry, 'noticeCode'>): 'calm' | 'warning' {
  return entry.noticeCode === 'sufficiency_gap' ? 'calm' : 'warning'
}

/** i18n label of one runtime notice row (the row carries only its code).
 * Exported for unit tests (node env cannot render the component). */
export function noticeDisplayText(
  entry: Pick<AgentStepEntry, 'current' | 'detail' | 'noticeCode' | 'status' | 'total'>,
  t: TranslationDictionary,
): string {
  switch (entry.noticeCode) {
    case 'tool_limit':
      return t.agent.timeline.noticeToolLimit
        .replace('{used}', String(entry.current ?? '—'))
        .replace('{limit}', String(entry.total ?? '—'))
    case 'citation_validation':
      return entry.status === 'degraded'
        ? t.agent.timeline.noticeCitationsDegraded.replace(
          '{labels}',
          () => entry.detail ?? '',
        )
        : t.agent.timeline.noticeCitationsRepaired
    case 'sufficiency_gap': {
      // Server facts only: the judge's gaps are steering text for the model.
      const open = entry.current ?? 0
      return open > 0
        ? `${t.agent.timeline.noticeSufficiencyGap} · ${countLabel(
          open,
          t.agent.timeline.noticeSufficiencyOpenOne,
          t.agent.timeline.noticeSufficiencyOpen,
        )}`
        : t.agent.timeline.noticeSufficiencyGap
    }
    default:
      return ''
  }
}

function gateRequestedLabel(kind: string, t: TranslationDictionary): string {
  switch (kind) {
    case 'plan':
    case 'replan':
      return t.agent.timeline.gateRequestedPlan
    case 'discovery':
      return t.agent.timeline.gateRequestedDiscovery
    case 'patch':
      return t.agent.timeline.gateRequestedPatch
    case 'tool':
      return t.agent.timeline.gateRequestedTool
    default:
      return t.agent.timeline.gateRequested
  }
}

/** Consecutive retained reads share one status line; details keep every invocation. */
export function EvidenceReadGroup({
  entries, historical, runStatus, t,
}: {
  entries: AgentStepEntry[]
  historical: boolean
  runStatus: AgentRunRecord['status']
  t: TranslationDictionary
}) {
  const { done, failed, settled, summary } = evidenceReadSummary(entries, runStatus, t)
  return (
    <AgentDisclosure testId="agent-evidence-reads" summary={summary} warning={failed > 0}
      animateEntrance={!historical && Boolean(entries[0].arrivedLive)}
      icon={failed ? <AlertTriangle className="icon-xs shrink-0" />
        : settled ? <Check className="icon-xs shrink-0 text-success/80" />
          : <BookSearch className="icon-xs shrink-0" />}
      suffix={!settled && done > 0 && isActiveAgentRun(runStatus) ? (
        <span className="shrink-0 t-hint tabular-nums">
          {t.agent.timeline.evidenceReadProgress.replace('{done}', String(done)).replace('{count}', String(entries.length))}
        </span>
      ) : undefined}>
      <ul className="ml-1.5 space-y-1 border-l border-border/60 py-1 pl-3">
        {entries.map((entry) => (
          <li className="flex items-start gap-1.5 t-meta text-muted-foreground" key={entry.activityKey ?? entry.seq}>
            {entry.status === 'failed'
              ? <AlertTriangle className="mt-0.5 icon-xs shrink-0 text-warning" />
              : entry.status === 'completed'
                ? <Check className="mt-0.5 icon-xs shrink-0 text-success/80" />
                : <BookSearch className="mt-0.5 icon-xs shrink-0" />}
            <span className="min-w-0 break-words">
              {entry.detail?.trim() || t.agent.activityOperations.evidenceIndex}
              {entry.error && <span className="block text-warning">{entry.error}</span>}
            </span>
          </li>
        ))}
      </ul>
    </AgentDisclosure>
  )
}

function SectionLines({
  active,
  entries,
  t,
}: {
  active: boolean
  entries: AgentStepEntry[]
  t: TranslationDictionary
}) {
  const [open, setOpen] = useState(false)
  const newest = entries[entries.length - 1]
  const summary = active && newest?.text
    ? newest.text
    : countLabel(entries.length, t.agent.timeline.sectionsWrittenOne, t.agent.timeline.sectionsWritten)
  return (
    <div>
      <button
        aria-expanded={open}
        className="flex w-full items-center gap-1.5 py-0.5 text-left text-sm leading-snug text-foreground/90 transition-colors hover:text-foreground"
        onClick={() => setOpen((current) => !current)}
        type="button"
      >
        <ChevronRight
          className={cn('size-3 shrink-0 text-muted-foreground transition-transform', open && 'rotate-90')}
        />
        <span className="min-w-0 truncate">{renderInlineMarkdown(summary)}</span>
      </button>
      {open && (
        <div className="ml-4 border-l border-border/60 pl-3">
          {entries.map((entry) => (
            <p className="py-0.5 t-meta text-muted-foreground" key={entry.seq}>
              {renderInlineMarkdown(entry.text ?? '')}
            </p>
          ))}
        </div>
      )}
    </div>
  )
}

/**
 * Narration prose with the "writes itself" feel: the NEWEST
 * line of an active run types in; history and replays render instantly
 * (the events are persisted paragraphs, the animation is presentation).
 */
function NarrationText({ animate, text }: { animate: boolean; text: string }) {
  const reduceMotion = Boolean(useReducedMotion())
  const typing = animate && !reduceMotion
  const [visible, setVisible] = useState(typing ? 0 : text.length)
  useEffect(() => {
    if (!typing) {
      setVisible(text.length)
      return undefined
    }
    if (visible >= text.length) return undefined
    const id = window.setTimeout(
      () => setVisible((count) => Math.min(count + 3, text.length)),
      18,
    )
    return () => window.clearTimeout(id)
  }, [text, typing, visible])
  return (
    <p className="whitespace-pre-wrap break-words py-0.5 t-meta text-muted-foreground">
      {renderInlineMarkdown(text.slice(0, visible))}
      {typing && visible < text.length && (
        <span aria-hidden="true" className="text-brand">
          ▍
        </span>
      )}
    </p>
  )
}

/** Which words a decided gate's receipt uses. The retired mission engine's
 * kinds keep theirs — a `replan` decided a plan, too. */
const DECISION_TEXTS: Readonly<Record<string, 'discovery' | 'patch' | 'plan' | 'tool'>> = {
  discovery: 'discovery',
  patch: 'patch',
  plan: 'plan',
  replan: 'plan',
  tool: 'tool',
}

/** The decision line for the transcript (rows carry kind + status). A kind
 * this desk does not know gets the plain receipt, never another kind's. */
function decisionLabel(
  kind: string,
  status: string,
  t: TranslationDictionary,
): string | null {
  const map = t.agent.timeline.decisions as Record<
    string,
    Record<string, string | undefined> | undefined
  >
  const byKind = map[DECISION_TEXTS[kind] ?? 'generic']
  if (!byKind) return null
  return byKind[status] ?? byKind.approved ?? null
}

/** The kind the request line of a gate named (`approval.requested`). */
function requestedApprovalKind(
  stepLog: readonly AgentStepEntry[],
  approvalId: string | undefined,
): string {
  if (!approvalId) return ''
  return stepLog.find(
    (item) => item.kind === 'gate_requested' && item.approvalId === approvalId,
  )?.detail ?? ''
}

/** The second line of a stored mission task: its outcome in words. The
 * status says what happened — skipped, cancelled and insufficient evidence
 * are not "done" — and a finished task shows its result head. */
function retiredTaskOutcome(
  entry: AgentStepEntry,
  result: string,
  t: TranslationDictionary,
): { text: string; tone: 'destructive' | 'muted' | 'warning' } | null {
  const words = t.agent.task
  if (entry.kind === 'task_started') {
    if (entry.status === 'cancel_requested') return { text: words.statusCancelRequested, tone: 'muted' }
    if (entry.status === 'cancelled') return { text: words.statusCancelled, tone: 'muted' }
    return null
  }
  if (entry.status === 'insufficient_evidence') {
    return { text: words.statusInsufficientEvidence, tone: 'warning' }
  }
  if (entry.status === 'skipped') return { text: words.statusSkipped, tone: 'muted' }
  if (entry.status === 'cancelled') return { text: words.statusCancelled, tone: 'muted' }
  if (entry.kind === 'task_failed' || entry.status === 'failed') {
    const reason = entry.error || result
    return {
      text: reason
        ? t.agent.timeline.taskFailed.replace('{error}', () => reason)
        : words.statusFailed,
      tone: 'destructive',
    }
  }
  return result ? { text: result, tone: 'muted' } : null
}

function RetiredTaskGlyph({
  active,
  entry,
}: {
  /** The run is still alive: a start line marks running work. */
  active: boolean
  entry: AgentStepEntry
}) {
  const className = 'mt-0.5 icon-xs shrink-0'
  if (entry.kind === 'task_started') {
    if (entry.status === 'cancel_requested' || entry.status === 'cancelled') {
      return <X className={cn(className, 'text-muted-foreground')} />
    }
    return (
      <span
        aria-hidden="true"
        className={cn(
          'mt-1.5 size-1.5 shrink-0 rounded-full',
          active ? 'bg-brand inqtrix-running-dot' : 'bg-muted-foreground/50',
        )}
      />
    )
  }
  if (entry.status === 'insufficient_evidence') {
    return <AlertTriangle className={cn(className, 'text-warning')} />
  }
  if (entry.kind === 'task_failed' || entry.status === 'failed') {
    return <X className={cn(className, 'text-destructive')} />
  }
  if (entry.status === 'skipped' || entry.status === 'cancelled') {
    return <X className={cn(className, 'text-muted-foreground')} />
  }
  return <Check className={cn(className, 'text-success')} />
}

/** The glyph of a running row, as its descriptor names it. */
function ActivityGlyph({
  code,
}: {
  code: AgentStepEntry['activityOperationCode']
}) {
  return <KeyGlyph iconKey={operationIcon(code)} />
}

/** The open progress a step row shows under itself: of the call it stands for. */
function stepProgress(run: AgentRunRecord, entry: AgentStepEntry): AgentProgressEntry | undefined {
  return entry.invocationId ? invocationProgress(run, entry.invocationId) : undefined
}

/** The rows of the children a running delegation started: one per child, in
 * the order of their assignments, each with its own stop while the child
 * works and the reader may change the run, and under its line what the
 * child's progress frames say while it works (its phase counters and its
 * liveness, those of the runs below it included). The stop asks for the CHILD's
 * end; its siblings and the delegating run go on. Free of hooks, so the stop
 * can be pressed in a test without a DOM. */
export function DelegatedChildRows({
  actions,
  delegated,
  locale,
  run,
  t,
}: {
  actions: Pick<AgentTimelineActions, 'cancelChildRun'>
  delegated: readonly AgentChildProgressRecord[]
  locale: Locale
  run: AgentRunRecord
  t: TranslationDictionary
}) {
  const editable = canEditAgentRun(run)
  return (
    <>
      {delegated.map((child) => {
        const numbered = delegated.length > 1
        const label = childRunLabel(child, numbered, t)
        const line = childProgressLine(child, t, locale, numbered ? label : undefined)
        if (!line) return null
        const working = isActiveAgentRun(child.runStatus as AgentRunRecord['status'])
        const stoppable = editable && !child.cancelRequested && working
        // What the child's frames, and those of the runs below it, say while it works.
        const progress = working ? childProgressDetail(run, child.childRunId, t, locale) : undefined
        const activity = !child.cancelRequested && progress?.activity
        const detail = progress?.detail
        return (
          <div
            className="flex items-center gap-1.5 pl-5 t-meta text-muted-foreground"
            data-testid="agent-child-progress"
            key={child.childRunId}
          >
            <span className="min-w-0 flex-1 break-words">
              {activity ? (numbered ? `${label} · ${activity}` : activity) : line}
              {detail && (
                <span className="block t-hint" data-testid="agent-child-progress-detail">{detail}</span>
              )}
            </span>
            {stoppable && (
              <Button
                aria-label={t.agent.timeline.childStop.replace('{child}', () => label)}
                className="shrink-0"
                onClick={() => actions.cancelChildRun(run.runId, child.childRunId)}
                size="icon"
                type="button"
                variant="ghost"
              >
                <X />
              </Button>
            )}
          </div>
        )
      })}
    </>
  )
}

function ClampedText({ text }: { text: string }) {
  const [expanded, setExpanded] = useState(false)
  const label = useRef<HTMLSpanElement>(null)
  const edges = useOverflowEdges(label, text)
  const toggle = expanded || edges.end || edges.start
  return (
    <button
      aria-expanded={expanded}
      className="flex min-w-0 flex-1 items-start gap-1.5 rounded-sm text-left inqtrix-focus enabled:hover:text-foreground"
      data-testid="agent-activity-text"
      disabled={!toggle}
      onClick={() => setExpanded((value) => !value)}
      title={toggle && !expanded ? text : undefined}
      type="button"
    >
      <span className={cn('min-w-0 flex-1', expanded ? 'whitespace-pre-wrap break-words' : 'truncate')} ref={label}>{text}</span>
      <ChevronRight aria-hidden="true" className={cn(
        'mt-0.5 icon-xs shrink-0 motion-safe:transition-transform', !toggle && 'invisible', expanded && 'rotate-90',
      )} />
    </button>
  )
}

function stationLabel(
  phase: string | undefined,
  t: TranslationDictionary,
): string | undefined {
  const stations = t.agent.stations as Record<string, string | undefined>
  return phase && Object.hasOwn(stations, phase) ? stations[phase] : undefined
}

/** The live activity readout: explicit activity event > phase default. */
export function activityText(
  run: AgentRunRecord,
  t: TranslationDictionary,
  locale: Locale,
): string {
  // A queue interval identifies a real wait even when no rank is available.
  if (run.status === 'queued') {
    return run.queuedSince !== undefined || (run.queuePosition ?? 0) > 0
      ? t.agent.activity.queued
      : t.agent.activity.starting
  }
  const wait = personWaitStatus(run)
  if (wait === 'waiting_for_approval') {
    return t.agent.activity.waitingApproval
  }
  if (wait === 'waiting_for_input') return t.agent.activity.waitingInput
  // Waiting for children is NOT idling: the delegated run is doing the
  // work, and its progress arrives here as `child.progress`. Without
  // this branch the line fell through to the parent's own last tool
  // row, which froze the moment it delegated — one unchanging sentence
  // for twenty minutes, on BOTH surfaces that render this text (the
  // transcript's running line and the follow-execution panel). The run
  // looked hung while it was verifying its twelfth finding.
  if (run.status === 'waiting_for_children') {
    for (const child of Object.values(run.children)) {
      const line = childProgressLine(child, t, locale)
      if (line) return line
    }
  }
  if (isEvidenceRead(run.activity?.operationCode)) {
    const currentReads: AgentStepEntry[] = []
    for (let index = run.stepLog.length - 1; index >= 0; index -= 1) {
      const entry = run.stepLog[index]
      if (!isEvidenceReadEntry(entry)) break
      currentReads.push(entry)
    }
    if (currentReads.length > 0) {
      const { summary, done, settled } = evidenceReadSummary(currentReads, run.status, t)
      return !settled && done > 0
        ? `${summary} · ${t.agent.timeline.evidenceReadProgress.replace('{done}', String(done)).replace('{count}', String(currentReads.length))}`
        : summary
    }
  }
  if (run.activity && describeOperation(run.activity.operationCode)) {
    return activityDisplayText(run.activity, t)
  }
  if (run.activity?.kind === 'searching') {
    // A tool row nobody describes carries the tool's name as its label:
    // say the tool and its subject instead of the generic "Durchsucht
    // Quellen", which stood for eighteen minutes during a delegation.
    if (run.activity.label) return activityDisplayText(run.activity, t)
    return run.activity.detail
      ? `${t.agent.activity.searching} · ${run.activity.detail}`
      : t.agent.activity.searching
  }
  // A review's findings while the revision runs, and how the revision
  // ended after it: the findings type carries no label, so the line takes
  // the words of their row.
  if (run.activity?.findingCount !== undefined) return reviewFindingsTitle(run.activity.findingCount, t)
  if (run.activity?.revisionState) return revisionDiscardedTitle(run.activity.revisionState, t)
  // The server label follows the run's language, so no event kind is
  // re-worded here. A local re-wording would contradict the transcript for
  // the same moment ("Recherche-Limit erreicht" against "Recherche-Cap
  // erreicht"), and an override for `critic_research_exhausted` would
  // flatten distinct server reasons into one sentence, so the reader could
  // not tell which one applied. The server label is the single source.
  if (run.activity?.label) return run.activity.label
  const key = run.phase as keyof TranslationDictionary['agent']['activity']
  const label = t.agent.activity[key]
  return typeof label === 'string' ? label : t.agent.activity.execution
}
