import type { Locale } from '@/i18n/translations'
import type {
  AgentOverrides,
  ResearchRunAccess,
  ResearchRunStatus,
} from '@/features/researchRuns/types'
import { PLACES, type PlaceView } from './frame/places'

export type LocalizedText = Record<Locale, string>

export type JobStatus = ResearchRunStatus

export const phaseOrder = [
  'analysis',
  'planning',
  'search',
  'evaluation',
  'answer',
] as const

export type JobPhase = (typeof phaseOrder)[number]

export type ResearchJob = {
  access?: ResearchRunAccess
  activePhase: JobPhase
  cancelRequested?: boolean
  completedPhases: readonly JobPhase[]
  confidence?: string
  duration?: string
  error?: string
  /** Server failure code; the card names it in the reader's language. */
  errorCode?: string
  events: Array<{
    active?: boolean
    /** Carried from the record: present only for events that arrived on the
     * live side of their stream. History (replay, first poll page, imported
     * records) lacks it and renders in place — only live rows animate. */
    arrivedLive?: boolean
    /** Stable per-event identity (`<runId>-<sequence>`), carried straight
     * through from the stored record. React keys the live-status rows on it:
     * `time` has only MINUTE resolution, so keying on it let the sliding
     * window reuse a row for a different event within one minute and remount
     * every row at once across a minute boundary. */
    id: string
    kind: 'progress' | 'system'
    phase?: JobPhase
    severity: 'error' | 'info' | 'success' | 'warning'
    time: string
    title: LocalizedText
  }>
  id: string
  metrics: {
    claims: number
    queries: number
    rounds: string
    sources: number
  }
  queueNote?: LocalizedText
  /** The report profile the run was asked for, as its record stores it;
   * absent for a run started without one, which gets no label. */
  reportProfile?: NonNullable<AgentOverrides['reportProfile']>
  score?: string
  startedAtIso?: string
  startedAt?: string
  status: JobStatus
  submittedAt: string
  /** The event channel answered 404/401: calm lock, not an error. */
  unavailable?: boolean
  title: LocalizedText
}

export type JobFilter = Extract<JobStatus, 'cancelled' | 'completed' | 'failed' | 'queued' | 'running'> | 'all'

/** A view of the app: a place, or a view of Research Desk, Knowledge Desk or
 * Chat that a stored project may still name. */
export type AppView = PlaceView | 'research' | 'chat' | 'knowledge'

/** The views the app shows: its places (`frame/places.ts`). Research Desk,
 * Knowledge Desk and Chat are not among them; a stored or requested one opens
 * the Agent Desk. So does a stored view that is none any more: the settings,
 * which are a window over the app. */
export const FRAME_VIEWS: ReadonlySet<AppView> = new Set<AppView>(PLACES.map((place) => place.view))
