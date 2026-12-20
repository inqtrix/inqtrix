import type {
  AgentArtifactRecord,
  AgentChildCounts,
  AgentChildProgressRecord,
  AgentRunOutcome,
  AgentRunRecord,
  AgentSessionRecord,
} from '@/features/agent/model'
import { DERIVED_AGENT_SESSION_UPDATED_AT, restoredAgentSessionId } from '@/features/agent/model'
import { isResearchDeskRun } from '@/features/project/selectors'
import type { ResearchRunRecord } from '@/features/project/types'
import type { ResearchRunSnapshot } from '@/features/researchRuns/types'
import { plainCardText } from '@/features/promptLibrary/templates'

/**
 * What the place "Deep Research" lists and what a research's page shows of it,
 * from what its run reported. Nothing here counts on its own: a figure the run
 * did not report stays empty (null), and the page says "–" there instead of a
 * guess.
 */

/** The states of the statements, in the order a bar shows them. */
export const CLAIM_STATES = ['verified', 'attributed', 'contested', 'unverified'] as const
export type ClaimState = (typeof CLAIM_STATES)[number]

/** The levels of the sources, in the order a bar shows them. */
export const SOURCE_TIERS = ['primary', 'mainstream', 'stakeholder', 'unknown', 'low'] as const
export type SourceTierKey = (typeof SOURCE_TIERS)[number]

export type ResearchFigures = {
  /** Statements by state; together they are `claims`. */
  claimStates: Record<ClaimState, number>
  claims: number
  /** Sources the report cites; null where the run did not say. */
  cited: number | null
  /** Out of ten; null before the first judgement or where none was reported. */
  confidence: number | null
  /** Whole minutes the run took; null where no duration is known. */
  minutes: number | null
  rounds: number | null
  searches: number | null
  /** Sources the run looked at. */
  sources: number | null
  tiers: Record<SourceTierKey, number>
}

/** How a research ended; one that runs is not among them yet. */
export type ResearchEnd = 'cancelled' | 'done' | 'failed' | 'running'

export type ResearchEntry = {
  /** Where the research comes from: a report of the earlier research
   * surface, or a session of the Agent Desk marked as a Deep Research. */
  origin: 'agent' | 'earlier'
  /** What opens its page: the run's id of an earlier report, "agent:" and
   * the session's id of a research of the Agent Desk. */
  id: string
  /** The session of a research of the Agent Desk. */
  sessionId?: string
  title: string
  question: string
  /** When it was asked (ISO). */
  createdAt: string
  /** How deep it went, where the run said so. */
  depth: 'gruendlich' | 'tief' | null
  end: ResearchEnd
  /** Someone else's, shared with this person. */
  shared: boolean
  /** Its report is offered under "@" in every conversation. */
  offered: boolean
  /** Whether the review read the report of a finished research of the Agent
   * Desk: "unchecked" where it did not run, could not be reached or was
   * waived; null where no review is part of it (an earlier report), the
   * research did not finish, or the record of its review has not arrived. */
  review?: 'checked' | 'unchecked' | null
  /** A research of the Agent Desk whose runs have not arrived yet: whether it
   * runs is not known, so the sidebar takes it for neither running nor news. */
  pending?: boolean
  /** The gist of the report in plain words: its summary's first paragraph. */
  gist: string
  figures: ResearchFigures
}

export type ResearchFilter = 'all' | 'own' | 'shared'

const ZERO_STATES: Record<ClaimState, number> = { attributed: 0, contested: 0, unverified: 0, verified: 0 }
const ZERO_TIERS: Record<SourceTierKey, number> = { low: 0, mainstream: 0, primary: 0, stakeholder: 0, unknown: 0 }

function count(value: unknown): number {
  return typeof value === 'number' && Number.isFinite(value) && value > 0 ? Math.round(value) : 0
}

function known(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null
}

function statesFrom(counts: Record<string, number> | undefined): Record<ClaimState, number> | null {
  if (!counts) return null
  return Object.fromEntries(CLAIM_STATES.map((state) => [state, count(counts[state])])) as Record<ClaimState, number>
}

function tiersFrom(counts: Record<string, number> | undefined): Record<SourceTierKey, number> {
  if (!counts) return { ...ZERO_TIERS }
  return Object.fromEntries(SOURCE_TIERS.map((tier) => [tier, count(counts[tier])])) as Record<SourceTierKey, number>
}

/** The figures of a run of the earlier research surface: its result where it
 * holds one, else the last state its run reported. */
export function earlierRunFigures(run: ResearchRunRecord): ResearchFigures {
  const metrics = run.result?.metrics
  const snapshot = run.snapshot
  const claimStates = statesFrom(metrics?.claims?.status_counts)
    ?? statesFrom(snapshot?.claim_status_counts)
    ?? (run.result
      ? run.result.topClaims.reduce((states, claim) => {
        const state = CLAIM_STATES.find((key) => key === claim.status)
        return state ? { ...states, [state]: states[state] + 1 } : states
      }, { ...ZERO_STATES })
      : { ...ZERO_STATES })
  const claims = CLAIM_STATES.reduce((sum, state) => sum + claimStates[state], 0)
  const references = run.result?.references
  const cited = known(metrics?.cited_reference_count)
    ?? (references ? references.filter((reference) => reference.cited !== false).length : null)
  const seconds = known(metrics?.elapsed_seconds) ?? known(run.durationSeconds)
  const confidence = known(metrics?.confidence) ?? known(snapshot?.confidence)
  return {
    cited,
    claimStates,
    claims,
    confidence: confidence === null ? null : Math.min(10, Math.round(confidence)),
    minutes: seconds === null ? null : Math.max(1, Math.round(seconds / 60)),
    rounds: known(metrics?.rounds) ?? known(snapshot?.completed_rounds),
    searches: known(metrics?.total_queries) ?? known(snapshot?.executed_queries) ?? known(snapshot?.total_queries),
    sources: known(snapshot?.total_sources) ?? (references ? references.length : null),
    tiers: tiersFrom(metrics?.sources?.tier_counts ?? snapshot?.source_tier_counts),
  }
}

// The report's summary, up to its next section. A report without one gives
// its first paragraph that is not a heading.
const SUMMARY_SECTION = /(?:^|\n)##\s+(?:Executive Summary|Zusammenfassung|Summary)[ \t]*\n([\s\S]*?)(?=\n##\s|$)/i
// A citation is a link whose words are its label ("E13", "12", "K2"); in the
// gist it would only interrupt the sentence.
const CITATION_LINK = /\s?\[[A-Z]{0,2}\d{1,4}\]\([^)]*\)/g

/** The gist of a report in plain words, for a card: the first paragraph of its
 * summary, without citations. Empty when there is no report. */
export function reportGist(markdown: string | undefined): string {
  if (!markdown) return ''
  const body = markdown.replace(/^---\n[\s\S]*?\n---\n/, '')
  const summary = SUMMARY_SECTION.exec(body)?.[1] ?? body
  const paragraph = summary
    .split(/\n\s*\n/)
    .map((part) => part.trim())
    .find((part) => part !== '' && !/^(#{1,6}\s|---|\|)/.test(part)) ?? ''
  return plainCardText(paragraph.replace(CITATION_LINK, ''))
}

function earlierDepth(run: ResearchRunRecord): ResearchEntry['depth'] {
  // The earlier surface ran with a report profile; "deep" is what the Agent
  // Desk calls "Tief". Any other profile is not one of the Agent Desk's steps.
  return run.agentOverrides?.report_profile === 'deep' ? 'tief' : null
}

/** The reports of the earlier research surface that the place lists: every
 * run of that surface that ended, newest first. A run that still runs or
 * waits is not one of them. */
export function earlierResearchEntries(
  runs: Readonly<Record<string, ResearchRunRecord>>,
  order: readonly string[],
): ResearchEntry[] {
  return order.flatMap((runId) => {
    const run = runs[runId]
    if (!run || !isResearchDeskRun(run)) return []
    const end: ResearchEnd | null = run.status === 'completed'
      ? 'done'
      : run.status === 'failed' ? 'failed' : run.status === 'cancelled' ? 'cancelled' : null
    if (!end) return []
    return [{
      createdAt: run.submittedAt,
      depth: earlierDepth(run),
      end,
      figures: earlierRunFigures(run),
      gist: reportGist(run.result?.markdown),
      id: run.runId,
      offered: run.includeInAutocomplete !== false,
      origin: 'earlier' as const,
      question: run.summary.title,
      shared: run.access?.mode === 'shared',
      title: run.summary.title,
    }]
  }).sort((a, b) => b.createdAt.localeCompare(a.createdAt))
}

/** The researches a filter and a query leave: own or shared, and whose title
 * or question holds every word of the query. */
export function filterResearch(
  entries: readonly ResearchEntry[],
  filter: ResearchFilter,
  query: string,
): ResearchEntry[] {
  const words = query.toLocaleLowerCase().split(/\s+/).filter(Boolean)
  return entries.filter((entry) => {
    if (filter === 'own' && entry.shared) return false
    if (filter === 'shared' && !entry.shared) return false
    if (words.length === 0) return true
    const text = `${entry.title}\n${entry.question}`.toLocaleLowerCase()
    return words.every((word) => text.includes(word))
  })
}

export type ResearchTimeGroup = { key: 'earlier' | 'running' | 'week'; entries: ResearchEntry[] }

/** The cards by time: what runs right now, then what was asked in the last
 * seven days, then the rest. A group without a research is left out. */
export function researchTimeGroups(entries: readonly ResearchEntry[], now: number): ResearchTimeGroup[] {
  const weekAgo = now - 7 * 86_400_000
  const running = entries.filter((entry) => entry.end === 'running')
  const ended = entries.filter((entry) => entry.end !== 'running')
  const week = ended.filter((entry) => Date.parse(entry.createdAt) >= weekAgo)
  const earlier = ended.filter((entry) => !(Date.parse(entry.createdAt) >= weekAgo))
  return [
    { entries: running, key: 'running' as const },
    { entries: week, key: 'week' as const },
    { entries: earlier, key: 'earlier' as const },
  ].filter((group) => group.entries.length > 0)
}

/** The one note a card or row carries where something needs attention: how
 * it ended, or how many statements are not supported well enough. */
export type ResearchAttention =
  | { kind: 'cancelled' }
  | { kind: 'failed' }
  | { kind: 'unreviewed' }
  | { count: number; kind: 'weak' }
  | null

export function researchAttention(entry: ResearchEntry): ResearchAttention {
  if (entry.end === 'running') return null
  if (entry.end === 'failed') return { kind: 'failed' }
  if (entry.end === 'cancelled') return { kind: 'cancelled' }
  // A report no review read is never passed off as reviewed.
  if (entry.review === 'unchecked') return { kind: 'unreviewed' }
  const weak = entry.figures.claimStates.unverified
  return weak > 0 ? { count: weak, kind: 'weak' } : null
}

// ---- Researches of the Agent Desk -------------------------------------------

/** The report of a research of the Agent Desk and the run that wrote it. */
export type AgentReport = { artifact: AgentArtifactRecord; run: AgentRunRecord }

/** The report of a research of the Agent Desk: the newest document its runs
 * wrote; where they wrote none, the newest answer. A text still being written
 * is no report yet. */
export function agentReportOf(runs: readonly AgentRunRecord[]): AgentReport | null {
  for (const kind of ['deliverable', 'answer'] as const) {
    for (const run of [...runs].reverse()) {
      const artifact = run.artifactOrder
        .map((id) => run.artifacts[id])
        .filter((item): item is AgentArtifactRecord => Boolean(item) && item.kind === kind && item.status !== 'writing')
        .at(-1)
      if (artifact) return { artifact, run }
    }
  }
  return null
}

/** Whether a review read the report a research delivered: "checked" where
 * one ran to its end, "unchecked" where it did not run, could not be reached
 * or was waived, null while no record of it has arrived. */
export function reviewState(outcome: Pick<AgentRunOutcome, 'review'> | null | undefined): 'checked' | 'unchecked' | null {
  if (!outcome) return null
  return outcome.review === 'completed' ? 'checked' : 'unchecked'
}

/** The prefix of the id of a research of the Agent Desk: its page is opened by
 * it, beside the run ids of the earlier reports. */
export const AGENT_RESEARCH_PREFIX = 'agent:'

export function agentResearchId(sessionId: string): string {
  return `${AGENT_RESEARCH_PREFIX}${sessionId}`
}

/** Whether the rail lists a session: a Deep Research stands under "Deep
 * Research", and a session built from a run before its own row arrived waits
 * for that row, which says whether it is one. */
export function isConversation(session: AgentSessionRecord): boolean {
  if (session.kind === 'deep-research') return false
  return !(session.updatedAt === DERIVED_AGENT_SESSION_UPDATED_AT && !session.metadataHydrated && session.persistable !== false)
}

/** The session the Agent Desk opens when it comes up with none chosen: the
 * remembered one, else the one talked in last. Never a Deep Research, whose
 * page stands under "Deep Research", and none while a research is about to
 * start, since its question belongs to a session of its own. */
export function conversationToRestore(
  researchStarting: boolean,
  remembered: string | null,
  order: readonly string[],
  sessions: Record<string, AgentSessionRecord>,
  runs: Record<string, AgentRunRecord>,
): string | null {
  if (researchStarting) return null
  const conversations = order.filter((id) => {
    const session = sessions[id]
    return session ? isConversation(session) : false
  })
  return restoredAgentSessionId(
    remembered && conversations.includes(remembered) ? remembered : null,
    conversations,
    sessions,
    runs,
  )
}

/** Whether the session the Agent Desk has chosen is a Deep Research: one it
 * lets go of when it comes up (a reload picks the first session there is). */
export function holdsResearch(selectedId: string | null, sessions: Readonly<Record<string, AgentSessionRecord>>): boolean {
  return selectedId ? sessions[selectedId]?.kind === 'deep-research' : false
}

/** The runs of a session, oldest first. */
export function sessionRunsOf(session: AgentSessionRecord, runs: Readonly<Record<string, AgentRunRecord>>): AgentRunRecord[] {
  return session.runIds
    .map((runId) => runs[runId])
    .filter((run): run is AgentRunRecord => Boolean(run))
    .sort((a, b) => a.createdAt.localeCompare(b.createdAt))
}

const RESEARCH_KEYS: ReadonlyArray<keyof ResearchRunSnapshot> = [
  'active_round', 'completed_rounds', 'confidence', 'max_rounds', 'progress_estimate', 'total_sources',
]

function isResearchChild(child: AgentChildProgressRecord): boolean {
  return !child.taskId.startsWith('role-')
    && (child.counts !== undefined || RESEARCH_KEYS.some((key) => child.snapshot?.[key] !== undefined))
}

/** What the phases of a session's researches counted together: each count
 * added up over every research that reported it; none where none did. */
export function researchCounts(children: readonly AgentChildProgressRecord[]): AgentChildCounts | undefined {
  const reported = children.flatMap((child) => (child.counts ? [child.counts] : []))
  if (reported.length === 0) return undefined
  const total = (key: keyof AgentChildCounts) => {
    const values = reported.map((counts) => counts[key]).filter((value): value is number => typeof value === 'number')
    return values.length > 0 ? values.reduce((sum, value) => sum + value, 0) : undefined
  }
  return { claims: total('claims'), queries: total('queries'), rounds: total('rounds'), sources: total('sources') }
}

/** The figures the counts of a session's researches name; each only where one of them counted it. */
function countedFigures(counts: AgentChildCounts | undefined): Partial<ResearchFigures> {
  if (!counts) return {}
  return {
    ...(counts.claims !== undefined ? { claims: counts.claims } : {}),
    ...(counts.queries !== undefined ? { searches: counts.queries } : {}),
    ...(counts.rounds !== undefined ? { rounds: counts.rounds } : {}),
    ...(counts.sources !== undefined ? { sources: counts.sources } : {}),
  }
}

/** The research a session delegated: of its runs' children, the one that
 * reports a research's state (rounds, sources, confidence) and was heard
 * from last; a review role is no research. */
export function researchChildOf(runs: readonly AgentRunRecord[]): AgentChildProgressRecord | null {
  let found: AgentChildProgressRecord | null = null
  for (const run of runs) {
    for (const child of Object.values(run.children ?? {})) {
      if (!isResearchChild(child)) continue
      if (!found || (child.updatedAt ?? 0) >= (found.updatedAt ?? 0)) found = child
    }
  }
  return found
}

/** Every research a session delegated, in the order they began. */
export function researchChildrenOf(runs: readonly AgentRunRecord[]): AgentChildProgressRecord[] {
  return runs
    .flatMap((run) => Object.values(run.children ?? {}).filter(isResearchChild))
    .sort((a, b) => (a.startedAt ?? 0) - (b.startedAt ?? 0))
}

/** What the researches of a session reported together: their counts added
 * up, each only where one of them reported it, and the lowest confidence
 * one judged after a round, since a report is no surer than its least sure
 * part. One research is its own report. */
export function researchesSnapshot(children: readonly AgentChildProgressRecord[]): ResearchRunSnapshot | undefined {
  const snapshots = children.flatMap((child) => (child.snapshot ? [child.snapshot] : []))
  if (snapshots.length <= 1) return snapshots[0]
  const total = (pick: (snapshot: ResearchRunSnapshot) => number | undefined) => {
    const values = snapshots.map(pick).filter((value): value is number => typeof value === 'number')
    return values.length > 0 ? values.reduce((sum, value) => sum + value, 0) : undefined
  }
  const totals = (pick: (snapshot: ResearchRunSnapshot) => Record<string, number> | undefined) => {
    const reported = snapshots.map(pick).filter((counts): counts is Record<string, number> => counts !== undefined)
    if (reported.length === 0) return undefined
    const sums: Record<string, number> = {}
    for (const counts of reported) {
      for (const [key, value] of Object.entries(counts)) sums[key] = (sums[key] ?? 0) + value
    }
    return sums
  }
  const judged = snapshots.flatMap((snapshot) => (
    snapshot.completed_rounds && typeof snapshot.confidence === 'number' ? [snapshot.confidence] : []
  ))
  return {
    claim_status_counts: totals((snapshot) => snapshot.claim_status_counts),
    completed_rounds: total((snapshot) => snapshot.completed_rounds),
    confidence: judged.length > 0 ? Math.min(...judged) : undefined,
    executed_queries: total((snapshot) => snapshot.executed_queries ?? snapshot.total_queries),
    source_tier_counts: totals((snapshot) => snapshot.source_tier_counts),
    total_sources: total((snapshot) => snapshot.total_sources),
  }
}

/** The figures of a research of the Agent Desk: what its research reported
 * last. */
export function snapshotFigures(snapshot: ResearchRunSnapshot | undefined, seconds: number | null): ResearchFigures {
  const claimStates = statesFrom(snapshot?.claim_status_counts) ?? { ...ZERO_STATES }
  // A confidence is judged at the end of a round; before the first it is none.
  const confidence = snapshot?.completed_rounds ? known(snapshot.confidence) : null
  return {
    cited: null,
    claimStates,
    claims: CLAIM_STATES.reduce((sum, state) => sum + claimStates[state], 0),
    confidence: confidence === null ? null : Math.min(10, Math.round(confidence)),
    minutes: seconds === null ? null : Math.max(1, Math.round(seconds / 60)),
    rounds: known(snapshot?.completed_rounds),
    searches: known(snapshot?.executed_queries) ?? known(snapshot?.total_queries),
    sources: known(snapshot?.total_sources),
    tiers: tiersFrom(snapshot?.source_tier_counts),
  }
}

function agentEnd(status: string | undefined): ResearchEnd {
  if (status === 'completed') return 'done'
  if (status === 'failed') return 'failed'
  if (status === 'cancelled') return 'cancelled'
  return 'running'
}

function runSeconds(run: AgentRunRecord | undefined, now: number): number | null {
  if (!run) return null
  if (typeof run.elapsedSeconds === 'number' && agentEnd(run.status) !== 'running') return run.elapsedSeconds
  const start = Date.parse(run.startedAt ?? run.createdAt)
  if (!Number.isFinite(start)) return null
  const end = run.finishedAt ? Date.parse(run.finishedAt) : now
  return Math.max(0, (end - start) / 1000)
}

/** The answer a research gave in a few words: its answer's first paragraph. */
function agentGist(runs: readonly AgentRunRecord[]): string {
  for (const run of [...runs].reverse()) {
    const answer = run.artifactOrder.map((id) => run.artifacts[id]).find((artifact) => artifact?.kind === 'answer')
    if (answer?.contentMarkdown) return reportGist(answer.contentMarkdown)
  }
  return ''
}

/** The researches the place "Deep Research" lists, newest first: those of
 * the Agent Desk and the reports of the earlier research surface. The search
 * finds the same ones. */
export function researchLibraryEntries(
  agent: {
    runs: Readonly<Record<string, AgentRunRecord>>
    sessionOrder: readonly string[]
    sessions: Readonly<Record<string, AgentSessionRecord>>
  },
  earlier: { order: readonly string[]; runs: Readonly<Record<string, ResearchRunRecord>> },
  now: number,
  /** The runs are listed; see `agentResearchEntries`. */
  runsKnown = true,
): ResearchEntry[] {
  return [
    ...agentResearchEntries(agent.sessions, agent.sessionOrder, agent.runs, now, runsKnown),
    ...earlierResearchEntries(earlier.runs, earlier.order),
  ].sort((a, b) => b.createdAt.localeCompare(a.createdAt))
}

/** The researches of the Agent Desk: the sessions marked as a Deep Research,
 * with what their research reported. */
export function agentResearchEntries(
  sessions: Readonly<Record<string, AgentSessionRecord>>,
  order: readonly string[],
  runs: Readonly<Record<string, AgentRunRecord>>,
  now: number,
  /** The runs are listed: a session's runs attach to it only from that list,
   * so before it a research without runs is not known to run. */
  runsKnown = true,
): ResearchEntry[] {
  return order.flatMap((sessionId) => {
    const session = sessions[sessionId]
    if (!session || session.kind !== 'deep-research' || session.deletion) return []
    const sessionRuns = sessionRunsOf(session, runs)
    const first = sessionRuns[0]
    const last = sessionRuns.at(-1)
    const tier = first?.agentTier
    const report = agentReportOf(sessionRuns)
    const researches = researchChildrenOf(sessionRuns)
    return [{
      createdAt: first?.createdAt ?? session.createdAt,
      depth: tier === 'tief' ? 'tief' as const : tier === 'gruendlich' ? 'gruendlich' as const : null,
      end: last ? agentEnd(last.status) : 'running' as const,
      figures: {
        ...snapshotFigures(researchesSnapshot(researches), runSeconds(last, now)),
        // What the researches' phases counted, added up over all of them, where they counted it.
        ...countedFigures(researchCounts(researches)),
        // The sources the report carries: its references.
        cited: report && report.artifact.refsCount > 0 ? report.artifact.refsCount : null,
      },
      gist: agentGist(sessionRuns),
      id: agentResearchId(session.id),
      offered: false,
      origin: 'agent' as const,
      pending: sessionRuns.length === 0 && (!runsKnown || session.runIds.length > 0),
      review: last && agentEnd(last.status) === 'done' ? reviewState(report?.run.outcome) : null,
      question: first?.question ?? session.title,
      sessionId: session.id,
      shared: session.persistable === false,
      title: session.title,
    }]
  })
}
