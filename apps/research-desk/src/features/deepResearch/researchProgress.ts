import type { AgentChildProgressRecord, AgentRunRecord } from '@/features/agent/model'
import type { ResearchRunSnapshot } from '@/features/researchRuns/types'
import { CLAIM_STATES } from './researchLibrary'
import { researchChildOf, researchChildrenOf } from './researchLibrary'

/**
 * Where a running research of the Agent Desk stands, from what its run
 * reported: what it does right now, and the steps it has reached. The page
 * keeps no progress, plan or count of its own; what a round brought is the
 * difference of two reported states (the run reports only its latest).
 */

export type ResearchActivity = 'begins' | 'classifies' | 'judges' | 'plans' | 'reviews' | 'searches' | 'waits' | 'writes'

export type ResearchNow = {
  activity: ResearchActivity
  /** The run's own estimate, 0 to 1; null where it gave none. */
  progress: number | null
  round: number | null
  maxRounds: number | null
  /** The section the writer is on, of how many. */
  section: number | null
  sections: number | null
  /** The run's last message, as it said it. */
  message: string | null
  /** When the run started (ms), for the clock. */
  startedAt: number | null
}

const ACTIVITY_BY_NODE: Record<string, ResearchActivity> = {
  analyze: 'classifies',
  answer: 'writes',
  classify: 'classifies',
  evaluate: 'judges',
  plan: 'plans',
  search: 'searches',
}

const WAITING = new Set(['waiting_for_approval', 'waiting_for_input'])

function reviewChildOf(runs: readonly AgentRunRecord[]) {
  for (const run of [...runs].reverse()) {
    const review = Object.values(run.children ?? {}).find((child) => child.taskId === 'role-review')
    if (review) return review
  }
  return null
}

export function researchNow(runs: readonly AgentRunRecord[]): ResearchNow {
  const last = runs.at(-1)
  const found = researchChildOf(runs)
  const snapshot = found?.snapshot
  const review = reviewChildOf(runs)
  const researchDone = found?.runStatus === 'completed' || snapshot?.done === true
  const node = found?.currentNode ?? snapshot?.current_node ?? ''
  const activity: ResearchActivity = last && WAITING.has(last.status)
    ? 'waits'
    : review && review.runStatus !== 'completed'
      ? 'reviews'
      : !found
        ? 'begins'
        : researchDone ? 'writes' : ACTIVITY_BY_NODE[node] ?? 'searches'
  const startedAt = last ? Date.parse(last.startedAt ?? last.createdAt) : NaN
  const progress = typeof snapshot?.progress_estimate === 'number' ? Math.min(1, Math.max(0, snapshot.progress_estimate)) : null
  const section = snapshot?.writing_section ?? null
  return {
    activity,
    maxRounds: snapshot?.max_rounds ?? null,
    // The research's own words, while they say what it does: a finished
    // research's last word is its state, and a section names itself.
    message: researchDone || section !== null
      ? null
      : snapshot?.last_message?.trim() || found?.message?.trim() || null,
    progress,
    // A round counts from the first: while the question is classified there is none.
    round: snapshot?.active_round || snapshot?.completed_rounds || null,
    section,
    sections: snapshot?.sections_total ?? null,
    startedAt: Number.isFinite(startedAt) ? startedAt : null,
  }
}

/** What a finished round brought: its searches, sources and statements. */
export type RoundYield = { claims: number; queries: number; sources: number }

export type CourseStep =
  /** Heads the steps of one of several researches: its number, in the order they began. */
  | { kind: 'subtask'; number: number; state: 'done' | 'running' }
  | { kind: 'classified'; state: 'done' | 'running' }
  | { kind: 'round'; round: number; state: 'done' | 'running'; yield: RoundYield | null; confidence: number | null }
  | { kind: 'report'; state: 'done' | 'running'; section: number | null; sections: number | null }
  | { kind: 'review'; state: 'done' | 'running' }

/** The states the page saw at the end of each round, by session and
 * research: what a round brought is the difference to the round before.
 * Lost with a reload, as a run reports only its latest state. */
const roundStates = new Map<string, Map<number, ResearchRunSnapshot>>()

function roundKey(sessionId: string, child: Pick<AgentChildProgressRecord, 'childRunId'>): string {
  return `${sessionId}:${child.childRunId}`
}

/** Keeps the state a research's round ended with: its last one before the
 * next round begins, since the run still judges its finds after it counted
 * the round. Once the next round searches, what it finds is that round's. */
export function rememberRound(
  sessionId: string,
  child: Pick<AgentChildProgressRecord, 'childRunId' | 'snapshot'>,
): void {
  const snapshot = child.snapshot
  const round = snapshot?.completed_rounds
  if (!snapshot || !round) return
  const key = roundKey(sessionId, child)
  const rounds = roundStates.get(key) ?? new Map<number, ResearchRunSnapshot>()
  const nextBegun = (snapshot.active_round ?? round) > round
  if (!nextBegun || !rounds.has(round)) rounds.set(round, snapshot)
  roundStates.set(key, rounds)
}

function claimsOf(snapshot: ResearchRunSnapshot | undefined): number {
  return CLAIM_STATES.reduce((sum, state) => sum + (snapshot?.claim_status_counts?.[state] ?? 0), 0)
}

function yieldOf(key: string, round: number): RoundYield | null {
  const rounds = roundStates.get(key)
  const end = rounds?.get(round)
  if (!end) return null
  const before = round > 1 ? rounds?.get(round - 1) : undefined
  if (round > 1 && !before) return null
  return {
    claims: claimsOf(end) - claimsOf(before),
    queries: (end.executed_queries ?? end.total_queries ?? 0) - (before?.executed_queries ?? before?.total_queries ?? 0),
    sources: (end.total_sources ?? 0) - (before?.total_sources ?? 0),
  }
}

function researchDoneOf(child: AgentChildProgressRecord): boolean {
  return child.runStatus === 'completed' || child.snapshot?.done === true
}

/** The steps one research has reached, in their order. */
function childCourse(key: string, child: AgentChildProgressRecord): CourseStep[] {
  const snapshot = child.snapshot
  const node = child.currentNode ?? snapshot?.current_node ?? ''
  const completed = snapshot?.completed_rounds ?? 0
  const active = snapshot?.active_round ?? 0
  const researchDone = researchDoneOf(child)
  const writing = node === 'answer' || snapshot?.writing_section !== undefined
  const steps: CourseStep[] = [{ kind: 'classified', state: node === 'analyze' && completed === 0 && active === 0 ? 'running' : 'done' }]
  const rounds = Math.max(completed, active)
  for (let round = 1; round <= rounds; round += 1) {
    const done = round <= completed
    steps.push({
      confidence: done ? roundStates.get(key)?.get(round)?.confidence ?? null : null,
      kind: 'round',
      round,
      state: done ? 'done' : 'running',
      yield: done ? yieldOf(key, round) : null,
    })
  }
  if (writing || researchDone) {
    steps.push({
      kind: 'report',
      section: snapshot?.writing_section ?? null,
      sections: snapshot?.sections_total ?? null,
      state: researchDone ? 'done' : 'running',
    })
  }
  return steps
}

/** The steps the run has reached, in their order; none is announced. Of
 * several researches, each shows its own steps under its number, in the
 * order they began. */
export function researchCourse(sessionId: string, runs: readonly AgentRunRecord[]): CourseStep[] {
  const children = researchChildrenOf(runs)
  if (children.length === 0) return []
  const steps = children.flatMap((child, index): CourseStep[] => {
    const course = childCourse(roundKey(sessionId, child), child)
    if (children.length === 1) return course
    return [{ kind: 'subtask', number: index + 1, state: researchDoneOf(child) ? 'done' : 'running' }, ...course]
  })
  const review = reviewChildOf(runs)
  if (review) steps.push({ kind: 'review', state: review.runStatus === 'completed' ? 'done' : 'running' })
  return steps
}
