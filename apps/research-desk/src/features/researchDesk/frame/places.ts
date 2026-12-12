import { Binoculars, Database, FileText, Library, Waypoints, type LucideIcon } from '@/components/icons'
import type { TranslationDictionary } from '@/i18n/translations'

type PlaceEntry = {
  icon: LucideIcon
  /** Where the frame offers the place: a working surface stands in the switch
   * of the sidebar, a place of the library among the sidebar's rows and the
   * tiles of the account's menu. */
  kind: 'library' | 'surface'
  label: (t: TranslationDictionary) => string
  /** The kinds of shared resources an accepted share opens here. */
  opensShares?: readonly string[]
  /** The id of the search's line that opens the place. It stays as it was:
   * the search remembers recent picks by it. */
  searchId: string
  /** Whether the place takes requests to show something when it opens next
   * (`placeRequest.ts`). */
  takesRequests?: true
  /** The view of the frame that shows the place. */
  view: string
}

// In the order the search lists them.
const PLACE_LIST = [
  { icon: Waypoints, kind: 'surface', label: (t) => t.navigation.agent, searchId: 'place-agent', view: 'agent' },
  {
    icon: FileText,
    kind: 'surface',
    label: (t) => t.navigation.editor,
    opensShares: ['editor_document'],
    searchId: 'place-editor',
    view: 'editor',
  },
  {
    icon: Database,
    kind: 'library',
    label: (t) => t.navigation.database,
    opensShares: ['knowledge_collection'],
    searchId: 'place-database',
    takesRequests: true,
    view: 'database',
  },
  {
    icon: Binoculars,
    kind: 'library',
    label: (t) => t.navigation.deepResearch,
    opensShares: ['run'],
    searchId: 'place-research',
    view: 'deep-research',
  },
  {
    icon: Library,
    kind: 'library',
    label: (t) => t.navigation.promptLibrary,
    opensShares: ['prompt_template', 'skill_template'],
    searchId: 'place-templates',
    takesRequests: true,
    view: 'prompt-library',
  },
] as const satisfies readonly PlaceEntry[]

type PlaceListEntry = (typeof PLACE_LIST)[number]

/** A view of the frame that shows a place. */
export type PlaceView = PlaceListEntry['view']
/** A working surface: the switch of the sidebar chooses between them. */
export type FrameMode = Extract<PlaceListEntry, { kind: 'surface' }>['view']
/** A place that takes requests to show something when it opens next. */
export type RequestedPlace = Extract<PlaceListEntry, { takesRequests: true }>['view']

export type Place = PlaceEntry & { view: PlaceView }

/**
 * The places of the app. One entry gives a place its switch or its row and
 * tile, its line in the search, the requests it takes and the shares it
 * opens; everything else reads from here.
 */
export const PLACES: readonly Place[] = PLACE_LIST

export const PLACE_BY_VIEW = Object.fromEntries(PLACES.map((place) => [place.view, place])) as Record<PlaceView, Place>

/** The places of the library, in the order the sidebar and the account's menu show them. */
export const LIBRARY_PLACES: readonly Place[] = PLACES.filter((place) => place.kind === 'library')

/** The working surfaces, in the order of the switch. */
export const SURFACES: readonly FrameMode[] = PLACE_LIST
  .filter((place): place is Extract<PlaceListEntry, { kind: 'surface' }> => place.kind === 'surface')
  .map((place) => place.view)

/** Where an accepted share of a resource opens: at the place that keeps its
 * kind, and in the Agent Desk for any other kind. */
export function placeOfShare(resourceType: string): PlaceView {
  return PLACES.find((place) => place.opensShares?.includes(resourceType))?.view ?? 'agent'
}
