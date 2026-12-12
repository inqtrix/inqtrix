import { useEffect, useMemo, useSyncExternalStore } from 'react'

import type { AgentRunRecord, AgentSessionRecord } from '@/features/agent/model'
import { agentResearchEntries, sessionRunsOf, type ResearchEntry } from './researchLibrary'
import { researchNow, type ResearchNow } from './researchProgress'

/**
 * What the sidebar says about the researches of the Agent Desk: those that
 * run, and those that finished while this browser watched them, until their
 * report was opened once. So nothing finishes unnoticed, and no message is
 * needed. A research this browser never saw running is no news.
 */

export type ResearchActivityItem =
  | { id: string; now: ResearchNow; state: 'running'; title: string }
  | { id: string; state: 'finished'; title: string }

const UNSEEN_KEY = 'inqtrix.deepResearch.unseen'
const listeners = new Set<() => void>()
/** Researches this tab saw running: a finish it sees then is news. */
const seenRunning = new Set<string>()

function readUnseen(): string[] {
  try {
    const parsed = JSON.parse(window.localStorage.getItem(UNSEEN_KEY) ?? '[]') as unknown
    return Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === 'string') : []
  } catch {
    return []
  }
}

let unseen: readonly string[] = typeof window === 'undefined' ? [] : readUnseen()

function storeUnseen(next: readonly string[]) {
  unseen = next
  try {
    window.localStorage.setItem(UNSEEN_KEY, JSON.stringify(next))
  } catch {
    // A private window may refuse storage; the news then lasts for the tab.
  }
  for (const listener of listeners) listener()
}

/** Notes which researches run, and which of them this browser saw finish;
 * one whose page is on the screen as it finishes is seen there. */
export function noteResearchStates(entries: readonly Pick<ResearchEntry, 'end' | 'id' | 'pending'>[], onScreen: string | null = null): void {
  let next = unseen
  for (const entry of entries) {
    // Its runs have not arrived: it is not seen running, nor seen to end.
    if (entry.pending) continue
    if (entry.end === 'running') {
      seenRunning.add(entry.id)
    } else if (seenRunning.has(entry.id)) {
      seenRunning.delete(entry.id)
      if (entry.end === 'done' && entry.id !== onScreen && !next.includes(entry.id)) next = [...next, entry.id]
    }
  }
  if (next !== unseen) storeUnseen(next)
}

/** The report of a research was opened: it is no news any more. */
export function markResearchSeen(id: string): void {
  if (unseen.includes(id)) storeUnseen(unseen.filter((item) => item !== id))
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** The researches the sidebar names, running ones first, newest first. */
export function researchActivityItems(
  entries: readonly ResearchEntry[],
  sessions: Readonly<Record<string, AgentSessionRecord>>,
  runs: Readonly<Record<string, AgentRunRecord>>,
  unseenIds: readonly string[],
): ResearchActivityItem[] {
  const running = entries.flatMap((entry): ResearchActivityItem[] => {
    const session = entry.sessionId ? sessions[entry.sessionId] : undefined
    if (entry.end !== 'running' || entry.pending || !session) return []
    return [{ id: entry.id, now: researchNow(sessionRunsOf(session, runs)), state: 'running', title: entry.title }]
  })
  const finished = entries
    .filter((entry) => entry.end === 'done' && unseenIds.includes(entry.id))
    .map((entry): ResearchActivityItem => ({ id: entry.id, state: 'finished', title: entry.title }))
  return [...running, ...finished]
}

/** What the sidebar says, kept up to date with the sessions and runs. */
export function useResearchActivity(
  sessions: Readonly<Record<string, AgentSessionRecord>>,
  order: readonly string[],
  runs: Readonly<Record<string, AgentRunRecord>>,
  /** The research whose page is on the screen, if one is. */
  onScreen: string | null = null,
  /** The runs are listed: a research without runs has just begun. */
  runsKnown = true,
): ResearchActivityItem[] {
  const entries = useMemo(() => agentResearchEntries(sessions, order, runs, 0, runsKnown), [order, runs, runsKnown, sessions])
  useEffect(() => {
    noteResearchStates(entries, onScreen)
  }, [entries, onScreen])
  const unseenIds = useSyncExternalStore(subscribe, () => unseen, () => unseen)
  return useMemo(() => researchActivityItems(entries, sessions, runs, unseenIds), [entries, runs, sessions, unseenIds])
}
