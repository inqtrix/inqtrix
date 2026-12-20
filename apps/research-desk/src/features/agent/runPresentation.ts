import type { TranslationDictionary } from '@/i18n/translations'
import { operationName } from './presentation/operationDescriptors'
import { countLabel } from '@/i18n/plural'
import { effortLevelLabel } from '@/lib/modelCard'

import type {
  AgentArtifactRecord,
  AgentClaimMark,
  AgentRunOutcome,
  AgentRunRecord,
  AgentStepEntry,
} from './model'
import {
  normalizeAgentExecutionSnapshot,
  type AgentExecutionSnapshot,
} from './executionPolicy'
import {
  agentTierIdOf,
  autonomyModeLabel,
  engineModeLabel,
  tierLabel,
} from './runSetupLabels'

/**
 * The review states whose record a reader is shown: a review that ran, and
 * one that was owed and gave no usable verdict. A Stufe that waives the
 * review and a run that ended without one owe the reader nothing, so
 * their records stay quiet on every surface.
 */
const SHOWN_REVIEWS: ReadonlySet<string> = new Set(['completed', 'unavailable'])

/** *outcome* when a surface shows it, else undefined. */
export function shownOutcome<T extends { review: string }>(
  outcome: T | undefined,
): T | undefined {
  return outcome && SHOWN_REVIEWS.has(outcome.review) ? outcome : undefined
}

/** The outcome shown under a text the run delivered — the chat answer or
 * a document canvas: the run's record, unless the user edited that text
 * since — the record describes the text the run delivered, not the
 * user's edit. */
export function documentOutcome<T extends { review: string }>(
  outcome: T | undefined,
  artifact: Pick<AgentArtifactRecord, 'updatedBy'>,
): T | undefined {
  return artifact.updatedBy === 'user' ? undefined : shownOutcome(outcome)
}

/** The marks of a shown outcome (`documentOutcome`) that belong to
 * *artifact*'s text: the chat answer's on the answer, a canvas's on that
 * canvas. A record names the answer `chat`, never by its artifact id. */
export function artifactClaimMarks(
  outcome: Pick<AgentRunOutcome, 'marks'> | undefined,
  artifact: Pick<AgentArtifactRecord, 'artifactId' | 'kind'>,
): AgentClaimMark[] {
  if (!outcome) return []
  const outputId = artifact.kind === 'answer' ? 'chat' : artifact.artifactId
  return outcome.marks.filter((mark) => mark.outputId === outputId)
}

/** Seconds without any event before the run's status says that nothing new
 * came — a neutral line, never a cancel. */
export const RUN_QUIET_SECONDS = 60

/**
 * The seconds the run line's clock shows at *now* (server seconds): while the
 * run waits for the person (*waitingSince*, from the row that parked it), how
 * long this wait has lasted; otherwise how long the run has worked since the
 * server started it, its ended waits for the person left out. `null` while no
 * start is known.
 */
export function runClockSeconds({
  now,
  startedAt,
  waitedSeconds,
  waitingSince,
}: {
  now: number
  startedAt: string | undefined
  waitedSeconds: number | undefined
  waitingSince: number | undefined
}): number | null {
  if (waitingSince !== undefined) return Math.max(0, Math.floor(now - waitingSince))
  if (!startedAt) return null
  const worked = now - Date.parse(startedAt) / 1000 - (waitedSeconds ?? 0)
  return Number.isFinite(worked) ? Math.max(0, Math.floor(worked)) : null
}

/**
 * The whole minutes the run has gone without any event at *now* (server
 * seconds), counted from the newest event's own time (`lastProgressAt`):
 * its own and its children's rows, its live text, its progress. `null`
 * before {@link RUN_QUIET_SECONDS}, without any event, and while the run
 * waits for the person — a wait is no silence.
 */
export function runQuietMinutes({
  lastProgressAt,
  now,
  waiting,
}: {
  lastProgressAt: number | undefined
  now: number
  waiting: boolean
}): number | null {
  if (waiting || lastProgressAt === undefined) return null
  const quiet = now - lastProgressAt
  return quiet >= RUN_QUIET_SECONDS ? Math.floor(quiet / 60) : null
}

/** The narration slot of the kernel's review pass: one deterministic id per
 * emission site on the server (`agents/kernel/algorithm.py`). Open while the
 * review or its revision runs; its closing text is the outcome's summary. */
export const KERNEL_REVIEW_NARRATION_ID = 'kernel_deep_review'

export function answerArtifact(run: Pick<AgentRunRecord, 'artifactOrder' | 'artifacts'>) {
  const id = run.artifactOrder.find(key => run.artifacts[key]?.kind === 'answer')
  return id ? run.artifacts[id] : undefined
}

// The ready event names the published revision before its text has
// necessarily arrived. The answer and its verdict share that boundary.
export function isPublishedAnswer(answer: AgentArtifactRecord | undefined): boolean {
  return answer?.status === 'ready'
    && answer.publicationNeedsReconcile !== true
    && answer.contentMarkdown !== undefined
}

/**
 * The complete review belongs with the delivered answer. During the
 * fetch of its text the recap holds it. Without an answer, or after a
 * user edit, the recap keeps its plain summary and a document stands alone.
 */
export function answerReviewLocation(
  run: Pick<AgentRunRecord, 'artifactOrder' | 'artifacts' | 'outcome' | 'status'>,
): 'answer' | 'recap' | undefined {
  const answer = answerArtifact(run)
  if (!answer || !documentOutcome(run.outcome, answer)) return undefined
  if (isPublishedAnswer(answer)) return 'answer'
  return run.status === 'completed' ? 'recap' : undefined
}

/**
 * What the recap says about the run's review: the record's own summary;
 * `missing` for a completed agent run whose read stream holds no record
 * (it reads "Ohne Ausgang"); `none` when there is nothing to say — no
 * review was owed, or the run's stream has not been read yet.
 */
export type AgentRecapOutcome = { summary: string } | 'missing' | 'none'

export type AgentRunCompletionRecap = {
  /** How long the run worked: its time from start to end, its waits for the
   * person left out. */
  elapsedSeconds: number | undefined
  /** How long it waited for the person, where that makes a second or more. */
  waitedSeconds: number | undefined
  referenceCount: number
  outcome: AgentRecapOutcome
}

/** Add only runs observed before the authoritative listing settled to the
 * history baseline. Runs first observed afterwards are genuinely new turns. */
export function retainHydratedAgentRunIds(
  current: ReadonlySet<string>,
  observedRunIds: Iterable<string>,
  runsHydrated: boolean,
): ReadonlySet<string> {
  if (runsHydrated) return current
  const next = new Set(current)
  for (const runId of observedRunIds) next.add(runId)
  return next
}

/** A narration types only when its exact event arrived live. Legacy/demo
 * entries may animate on a new run, but never when remounted as history. */
export function shouldAnimateAgentNarration({
  entry,
  historicalRun,
  isLatest,
}: {
  entry: Pick<AgentStepEntry, 'arrivedLive'>
  historicalRun: boolean
  isLatest: boolean
}): boolean {
  if (!isLatest || entry.arrivedLive === false) return false
  return entry.arrivedLive === true || !historicalRun
}

/** Evidence-backed facts for a completed run's compact return-state. */
export function agentRunCompletionRecap(
  run: Pick<
    AgentRunRecord,
    | 'elapsedSeconds'
    | 'kind'
    | 'lastSequence'
    | 'outcome'
    | 'status'
    | 'waitedSeconds'
  >,
  memo: AgentArtifactRecord | undefined,
): AgentRunCompletionRecap {
  // The words are the record's: both engines send one, and a phase or an
  // activity says nothing about how the review ended. A run hydrated
  // from its summary alone has read none of its events yet, and its
  // record may still be on the way.
  const shown = shownOutcome(run.outcome)
  const outcome: AgentRecapOutcome = shown
    ? { summary: shown.summary }
    : run.outcome === undefined
      && run.kind === 'agent'
      && run.status === 'completed'
      && run.lastSequence > 0
      ? 'missing'
      : 'none'
  // The time the run waited for the person is no work of the run; the
  // stored rows that parked it say how long it waited.
  const waited = run.waitedSeconds ?? 0
  return {
    elapsedSeconds: run.elapsedSeconds === undefined ? undefined : Math.max(0, run.elapsedSeconds - waited),
    waitedSeconds: Math.round(waited) >= 1 ? waited : undefined,
    referenceCount: memo?.refsCount ?? 0,
    outcome,
  }
}

/** Only a recorded execution tier belongs in the run header and recap. */
export function runTierBadge(
  run: Pick<AgentRunRecord, 'agentTier'>,
  t: TranslationDictionary,
): { deep: boolean; label: string } | null {
  const tier = agentTierIdOf(run.agentTier)
  if (tier) return { deep: tier === 'tief', label: tierLabel(tier, t) }
  return null
}

/**
 * The conditions a finished turn ran under, as one readable line: engine ·
 * permission · Stufe · model · effort · web · knowledge. Every part is a
 * recorded fact — the accepted run's execution snapshot or the request the
 * server admitted — never a guess: without a snapshot only permission and
 * Stufe remain, without a model there is no model part, and a source that
 * was available but unused reads as "0 searches" rather than vanishing.
 * The engine part names the kernel only: a stored run of the retired
 * mission engine says nothing about an engine the desk no longer offers.
 */
export function runSettingsSummary(
  run: Pick<
    AgentRunRecord,
    'agentTier' | 'autonomy' | 'modelResolution' | 'snapshot'
  > & Partial<Pick<AgentRunRecord, 'children'>>,
  t: TranslationDictionary,
): string[] {
  const execution = normalizeAgentExecutionSnapshot(run.snapshot)
  const parts: string[] = []
  if (execution?.effectiveMode === 'agent_kernel') parts.push(engineModeLabel(t))
  if (run.autonomy) parts.push(autonomyModeLabel(run.autonomy, t))
  const tier = runTierBadge(run, t)
  if (tier) parts.push(tier.label)
  const model = execution?.model ?? run.modelResolution?.model
  if (model) parts.push(model)
  const effort = execution?.reasoningEffort ?? run.modelResolution?.effort
  if (effort) {
    const levels = t.agent.timeline.effortLevels
    const level = Object.hasOwn(levels, effort) ? levels[effort as keyof typeof levels] : effortLevelLabel(effort)
    parts.push(t.agent.timeline.recapEffort.replace('{level}', () => level))
  }
  if (!execution) return parts
  parts.push(
    execution.sourcePolicy.web === 'available'
      ? webSearchesLabel(execution, run.children, t)
      : t.agent.timeline.recapWebOff,
  )
  if (execution.sourcePolicy.knowledge === 'available') {
    const searches = countLabel(
      knowledgeSearchTotal(execution, run.children).searches,
      t.agent.timeline.recapKnowledgeSearchOne,
      t.agent.timeline.recapKnowledgeSearches,
    )
    const scope = knowledgeScopeLabel(execution, t)
    parts.push(scope ? `${searches} (${scope})` : searches)
  } else {
    parts.push(t.agent.timeline.recapKnowledgeOff)
  }
  const labels = t.agent.overview
  const reason = execution.consentReason
  if (reason?.startsWith('explicit_')) parts.push(labels.stateThisMessage)
  if (reason === 'autonomous_policy') parts.push(labels.autoConsent)
  if (reason === 'permission_policy' && !run.autonomy) parts.push(labels.policyConsent)
  if (execution.toolGrants.length) {
    parts.push(`${labels.rowRunGrants} ${execution.toolGrants.map((tool) => operationName(tool, t)).join(', ')}`)
  }
  for (const [key, label] of [['steps', labels.rowSteps], ['tool_calls', labels.rowToolCalls], ['tokens', labels.rowTokens]]) {
    if (key === 'tokens' && run.snapshot?.budget?.run_token_ceiling) continue
    if (key === 'tool_calls' && run.snapshot?.budget?.meters.tool_calls) continue
    const limit = execution.limits[key]
    if (limit && limit.used !== null) parts.push(`${label} ${limit.used} / ${limit.limit}`)
  }
  return parts
}

/**
 * The web searches of a run as its surfaces count them: the research the
 * run delegated and the searches run for it. A delegation is ONE web call
 * of the parent and no search; its searches are the ones the child's
 * provider executed, from the child's typed snapshot. A child that records
 * no searches (a mission, a role, a research that has not searched yet)
 * adds nothing — never a guess. The settings line and the status menu both
 * count here, so they cannot disagree.
 */
export function webSearchTotals(
  execution: Pick<AgentExecutionSnapshot, 'toolUseCounts' | 'webSearches'>,
  children: AgentRunRecord['children'] | undefined,
): { research: number; searches: number } {
  const kids = Object.values(children ?? {})
  if (execution.webSearches === null) {
    // A snapshot from before the count: its counter of source uses and
    // the children's planned queries are all it recorded.
    return {
      research: 0,
      searches: execution.toolUseCounts.web + kids.reduce(
        (total, child) => total + Math.max(0, child.snapshot?.total_queries ?? 0),
        0,
      ),
    }
  }
  const research = kids.filter(
    (child) => typeof child.snapshot?.executed_queries === 'number',
  )
  return {
    research: research.length,
    searches: execution.webSearches + research.reduce(
      (total, child) => total + Math.max(0, child.snapshot?.executed_queries ?? 0),
      0,
    ),
  }
}

/**
 * The searches of the knowledge base a run ran: its own and those of its
 * knowledge subtasks, each from the child's typed snapshot, as
 * :func:`webSearchTotals` counts the research. The counter of source uses
 * takes a document read like a search, so it is no count of them; the run
 * reports its searches beside it. `recorded` is false for a snapshot that
 * carries no such count (a mission, a run from before the count): its
 * counter of source uses is then all there is.
 */
export function knowledgeSearchTotal(
  execution: Pick<AgentExecutionSnapshot, 'knowledgeSearches' | 'toolUseCounts'>,
  children: AgentRunRecord['children'] | undefined,
): { recorded: boolean; searches: number } {
  if (execution.knowledgeSearches === null) {
    return { recorded: false, searches: execution.toolUseCounts.knowledge }
  }
  const delegated = Object.values(children ?? {}).reduce(
    (total, child) => total + Math.max(0, child.snapshot?.knowledge_queries ?? 0),
    0,
  )
  return { recorded: true, searches: execution.knowledgeSearches + delegated }
}

/** The web part of the settings line (:func:`webSearchTotals` in its words). */
function webSearchesLabel(
  execution: Pick<AgentExecutionSnapshot, 'toolUseCounts' | 'webSearches'>,
  children: AgentRunRecord['children'] | undefined,
  t: TranslationDictionary,
): string {
  const { research, searches } = webSearchTotals(execution, children)
  if (research === 0) {
    return countLabel(
      searches,
      t.agent.timeline.recapWebSearchOne,
      t.agent.timeline.recapWebSearches,
    )
  }
  return t.agent.timeline.recapWebResearch
    .replace('{research}', () => countLabel(
      research,
      t.agent.timeline.recapResearchOne,
      t.agent.timeline.recapResearches,
    ))
    .replace('{searches}', () => countLabel(
      searches,
      t.agent.timeline.recapSearchOne,
      t.agent.timeline.recapSearches,
    ))
}

/**
 * One "used" row of the run overview: the value of its pill and, where the
 * pill cannot hold it, one line under the row.
 */
export type SourceUseRow = { hint?: string; value: string }

/**
 * The overview's "web used" row, or `null` where the run did not use the
 * web. It counts where the settings line counts (:func:`webSearchTotals`),
 * so a delegated research never reads as one search: the pill holds the
 * searches and the research stands on the line under it. The pill is
 * narrow; both counts in it would be cut at two-digit numbers, and in
 * English already at one research.
 */
export function webUseRow(
  execution: Pick<AgentExecutionSnapshot, 'toolUseCounts' | 'webSearches'>,
  children: AgentRunRecord['children'] | undefined,
  t: TranslationDictionary,
): SourceUseRow | null {
  const { research, searches } = webSearchTotals(execution, children)
  if (research === 0 && searches === 0 && execution.toolUseCounts.web === 0) {
    return null
  }
  const o = t.agent.overview
  const value = countLabel(searches, o.toolUseCountOne, o.toolUseCount)
  if (research === 0) return { value }
  return {
    hint: o.toolUseResearchHint.replace('{research}', () => countLabel(
      research,
      t.agent.timeline.recapResearchOne,
      t.agent.timeline.recapResearches,
    )),
    value,
  }
}

/**
 * The overview's "knowledge used" row, or `null` where the run did not use
 * the knowledge base (:func:`knowledgeSearchTotal`). A run that used it and
 * searched nothing, itself or through its subtasks, says exactly that: it
 * read documents, and a row of "0 searches" under "used" would read as a
 * contradiction.
 */
export function knowledgeUseRow(
  execution: Pick<AgentExecutionSnapshot, 'knowledgeSearches' | 'toolUseCounts'>,
  children: AgentRunRecord['children'] | undefined,
  t: TranslationDictionary,
): SourceUseRow | null {
  const { recorded, searches } = knowledgeSearchTotal(execution, children)
  const o = t.agent.overview
  if (searches > 0) {
    return { value: countLabel(searches, o.toolUseCountOne, o.toolUseCount) }
  }
  return recorded && execution.toolUseCounts.knowledge > 0
    ? { value: o.toolKnowledgeNoOwnSearch }
    : null
}

/** The boundary a knowledge search ran against — only when the server
 * reported it: the session switch (every visible collection) or the
 * attached chips with their count. An inherited or unreported scope adds
 * nothing rather than a guess. */
function knowledgeScopeLabel(
  execution: Pick<
    AgentExecutionSnapshot,
    'knowledgeCollectionCount' | 'knowledgeScope'
  >,
  t: TranslationDictionary,
): string {
  if (execution.knowledgeScope === 'all') {
    return t.agent.timeline.recapKnowledgeScopeAll
  }
  if (execution.knowledgeScope === 'pinned' && execution.knowledgeCollectionCount > 0) {
    return countLabel(
      execution.knowledgeCollectionCount,
      t.agent.timeline.recapKnowledgeScopePinnedOne,
      t.agent.timeline.recapKnowledgeScopePinned,
    )
  }
  return ''
}
