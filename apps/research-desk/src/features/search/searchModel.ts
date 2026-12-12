import type { LucideIcon } from '@/components/icons'

import { searchEntries, type Marked, type SearchEntry } from './searchCore'

/** What a row of the search shows and does. */
export type SearchItem = SearchEntry & {
  icon: LucideIcon
  /** At the end of the row: when, where, its handle. */
  hint?: string
  /** The hint tells things of one name apart (a research by when, how long
   * and how deep) and stands whole; every other hint gives way before the
   * name. */
  hintWhole?: boolean
  /** The key that does the same, shown at the end of the row as a key. */
  keys?: string
  /** What choosing it does with the keyboard: `follow` (the default) takes
   * it to the thing that opened; `own` leaves it to what the row does (an
   * action, a window that takes the focus itself, a chooser of files). */
  focus?: 'follow' | 'own'
  /** What choosing the row does: open the thing at its place, or run the action. */
  run: () => void
}

/**
 * A group of the search, one entry of the list of groups: its id, its name
 * and what it holds. A new kind of thing to find is a new group, not a change
 * to the window.
 */
export type SearchGroup = {
  id: SearchGroupId
  label: string
  items: readonly SearchItem[]
}

/** The groups of the search: what was worked on last, the actions, and one
 * group for each kind of thing to find. */
export const SEARCH_GROUP_IDS = [
  'recent',
  'actions',
  'sessions',
  'research',
  'documents',
  'files',
  'knowledge',
  'templates',
  'settings',
] as const
export type SearchGroupId = (typeof SEARCH_GROUP_IDS)[number]

/** A row of the window's list: a group's heading, one of its things, or the
 * way to the rest of a group. */
export type SearchRow =
  | { group: string; id: string; kind: 'heading'; label: string }
  | { detail: Marked | null; group: string; id: string; item: SearchItem; kind: 'item'; title: Marked }
  | { count: number; group: string; id: string; kind: 'more' }

/** What the list shows: its rows and how many things the query found. */
export type SearchView = { count: number; rows: SearchRow[] }

/** How many rows a group shows while other groups have matches too. */
export const GROUP_ROWS = 5

/** How many of the things worked on last the search shows before anything
 * is typed. */
export const RECENT_ROWS = 5

/** The groups whose things count as worked on: sessions by when they were
 * last spoken in, researches by when they were asked, documents by when they
 * last changed. */
export const RECENT_GROUPS: ReadonlySet<SearchGroupId> = new Set(['sessions', 'research', 'documents'])

const plain = (text: string): Marked => ({ marks: [], text })

function groupRows(group: SearchGroup, items: ReadonlyArray<{ detail: Marked | null; item: SearchItem; title: Marked }>, shown: number): SearchRow[] {
  const rows: SearchRow[] = [{ group: group.id, id: `${group.id}:heading`, kind: 'heading', label: group.label }]
  for (const { detail, item, title } of items.slice(0, shown)) {
    rows.push({ detail, group: group.id, id: `${group.id}:${item.id}`, item, kind: 'item', title })
  }
  if (items.length > shown) rows.push({ count: items.length, group: group.id, id: `${group.id}:more`, kind: 'more' })
  return rows
}

/**
 * The rows for a query. Groups without a match drop out; the others stand by
 * their best match, and a group whose best match equals another's keeps its
 * place in the list of groups. While several groups have matches each shows
 * five, then the way to the rest, unless the person opened it; a group alone
 * shows all of its matches.
 */
export function searchView(groups: readonly SearchGroup[], query: string, expanded: ReadonlySet<string>): SearchView {
  const found = groups
    .map((group, order) => ({ group, matches: searchEntries(group.items, query), order }))
    .filter(({ matches }) => matches.length > 0)
  found.sort((a, b) => b.matches[0].score - a.matches[0].score || a.order - b.order)
  const several = found.length > 1
  const rows = found.flatMap(({ group, matches }) => groupRows(
    group,
    matches.map((match) => ({ detail: match.detail, item: match.entry, title: match.title })),
    several && !expanded.has(group.id) ? GROUP_ROWS : matches.length,
  ))
  return { count: found.reduce((total, { matches }) => total + matches.length, 0), rows }
}

/** The rows before anything is typed: each group as it is given, whole. */
export function restingView(groups: readonly SearchGroup[]): SearchView {
  const rows = groups
    .filter((group) => group.items.length > 0)
    .flatMap((group) => groupRows(group, group.items.map((item) => ({ detail: null, item, title: plain(item.title) })), group.items.length))
  return { count: rows.filter((row) => row.kind === 'item').length, rows }
}

/** The rows the keyboard and the pointer can choose: everything but the headings. */
export function choosableRows(view: SearchView): Array<Exclude<SearchRow, { kind: 'heading' }>> {
  return view.rows.filter((row): row is Exclude<SearchRow, { kind: 'heading' }> => row.kind !== 'heading')
}

/** The most recent things of the given groups, newest first, for the search
 * before anything is typed. */
export function recentItems(groups: readonly SearchGroup[], limit: number): SearchItem[] {
  return groups
    .flatMap((group) => group.items)
    .slice()
    .sort((a, b) => b.recency - a.recency)
    .slice(0, limit)
}
