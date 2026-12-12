import { openResearch } from '@/features/deepResearch/openResearch'
import { setStartMode, type StartMode } from '@/features/deepResearch/startMode'
import { requestPlace, type PlaceRequest } from '../placeRequest'
import type { PlaceView, RequestedPlace } from './places'

/** What to open, and where: a place as it is, a session of the Agent Desk (or
 * none, to begin one, of a kind), a research under Deep Research, or a thing
 * a place of the library shows in its sheet. */
export type OpenTarget =
  | { place: PlaceView }
  | { place: 'agent'; session: string | null; start?: StartMode }
  | { place: 'deep-research'; research: string | null }
  | { place: RequestedPlace; request: PlaceRequest }

/** How the shell shows a place and chooses a session in it. */
export type PlaceShell = {
  selectSession: (sessionId: string | null) => void
  showView: (view: PlaceView) => void
}

/**
 * The one way to say "open this there", for the search, the sidebar, the
 * shares and the places themselves: what is asked for goes to the keeper the
 * place reads it from, then the place shows. Each keeper lives as long as its
 * thing does: a request until the place takes it, the open research for the
 * tab, the kind of a new session until one starts.
 */
export function openAt(target: OpenTarget, shell: PlaceShell): void {
  if ('request' in target) {
    requestPlace(target.place, target.request)
  } else if ('research' in target) {
    openResearch(target.research)
  } else if ('session' in target) {
    if (target.start) setStartMode(target.start)
    shell.selectSession(target.session)
  }
  shell.showView(target.place)
}
