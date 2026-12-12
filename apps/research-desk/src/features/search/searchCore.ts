// What the search counts as a match and in what order it lists the matches,
// as plain functions. The window (SearchWindow.tsx) only draws what these
// return. Upper and lower case never count, nor do accents or ß ("cafe
// strasse" finds "Café … Straße"); every word of the query must occur.

/** A text with the parts to mark, as [start, end) offsets into it. */
export type Marked = { text: string; marks: Array<[number, number]> }

/** One thing the search may find. */
export type SearchEntry = {
  id: string
  /** The name its row shows: a word found here weighs most. */
  title: string
  /** Further texts it is found by, such as the questions of a session; a
   * word found only here shows its excerpt under the name. */
  details?: readonly string[]
  /** Words it is found by that it does not show ("Theme" for the appearance). */
  keywords?: readonly string[]
  /** Newer before older among equal matches (a time in ms, or a rank). */
  recency: number
}

export type SearchMatch<E extends SearchEntry = SearchEntry> = {
  entry: E
  title: Marked
  /** Where the name lacks a word: the excerpt of the detail that holds the
   * most of the words it lacks, around the first of them. Null where the
   * name holds every word or no detail holds one it lacks. */
  detail: Marked | null
  score: number
}

/** How long an excerpt runs before it is cut to the part around its first mark. */
export const EXCERPT_LENGTH = 120
const EXCERPT_LEAD = 36

type Folded = { text: string; source: number[] }

// Every key the person types compares all names and questions again; the
// folded form of a text is kept, so typing stays quick. The store forgets
// everything once it is full; what it held is folded again when asked.
const foldStore = new Map<string, Folded>()
const FOLD_STORE_CAP = 20000

/** The text the search compares: accents dropped, ß as ss, lower case.
 * `source[i]` is the index in the original of the folded character i, so a
 * match maps back to the original for its marks. */
export function fold(original: string): Folded {
  const stored = foldStore.get(original)
  if (stored) return stored
  if (foldStore.size >= FOLD_STORE_CAP) foldStore.clear()
  let text = ''
  const source: number[] = []
  for (let index = 0; index < original.length; index += 1) {
    let folded = original[index].normalize('NFD').replace(/\p{M}/gu, '').toLowerCase()
    if (folded === 'ß') folded = 'ss'
    for (let part = 0; part < folded.length; part += 1) {
      text += folded[part]
      source.push(index)
    }
  }
  const result = { source, text }
  foldStore.set(original, result)
  return result
}

/** The words of a query, folded; an empty query has none. */
export function queryTerms(query: string): string[] {
  return query
    .split(/\s+/)
    .map((term) => fold(term).text)
    .filter(Boolean)
}

/** A combining mark: an accent written as a character of its own after its
 * letter (file names from macOS often come so). */
const COMBINING = /\p{M}/u

/** Where the terms occur in a text, as ranges of the original text, merged
 * where they touch or overlap. A range takes the accents written after its
 * last letter along, so that a mark never parts a letter from its accent. */
export function findMarks(original: string, terms: readonly string[]): Array<[number, number]> {
  const { source, text } = fold(original)
  const ranges: Array<[number, number]> = []
  for (const term of terms) {
    let from = text.indexOf(term)
    while (from !== -1) {
      const end = from + term.length
      let stop = source[end - 1] + 1
      while (stop < original.length && COMBINING.test(original[stop])) stop += 1
      ranges.push([source[from], stop])
      from = text.indexOf(term, end)
    }
  }
  ranges.sort((a, b) => a[0] - b[0] || a[1] - b[1])
  const merged: Array<[number, number]> = []
  for (const range of ranges) {
    const last = merged.at(-1)
    if (last && range[0] <= last[1]) last[1] = Math.max(last[1], range[1])
    else merged.push([range[0], range[1]])
  }
  return merged
}

/** A long text cut to the part around a mark, by default its first, at word
 * boundaries, with an ellipsis where text was left out; the marks move with
 * it. The mark it is cut around always stays whole, even in a word longer
 * than the excerpt. */
export function excerpt(
  text: string,
  marks: Array<[number, number]>,
  length = EXCERPT_LENGTH,
  around: [number, number] = marks[0] ?? [0, 0],
): Marked {
  if (text.length <= length) return { marks, text }
  const [from, to] = around
  let start = Math.max(0, from - EXCERPT_LEAD)
  if (start > 0) {
    const space = text.indexOf(' ', start)
    if (space !== -1 && space < from) start = space + 1
  }
  let end = Math.min(text.length, Math.max(start + length, to))
  if (end < text.length) {
    const space = text.lastIndexOf(' ', end)
    if (space >= to && space > start) end = space
  }
  const prefix = start > 0 ? '…' : ''
  const suffix = end < text.length ? '…' : ''
  const shift = prefix.length - start
  const moved = marks
    .filter(([from, to]) => to > start && from < end)
    .map(([from, to]): [number, number] => [Math.max(from, start) + shift, Math.min(to, end) + shift])
  return { marks: moved, text: prefix + text.slice(start, end) + suffix }
}

/** How a term stands in a folded text: at its very start, at the start of
 * one of its words, anywhere, or not at all. */
function placeOf(folded: string, term: string): 'start' | 'word' | 'inside' | null {
  let from = folded.indexOf(term)
  if (from === -1) return null
  if (from === 0) return 'start'
  while (from !== -1) {
    if (!/[\p{L}\p{N}]/u.test(folded[from - 1])) return 'word'
    from = folded.indexOf(term, from + 1)
  }
  return 'inside'
}

/** What a term found in the name, in the hidden words and in the details
 * weighs: a name that begins with it before a name with a word that begins
 * with it, before a name that holds it somewhere; the name before the
 * hidden words, those before the details. */
const WEIGHT = {
  details: 1,
  keywords: { inside: 3, start: 6, word: 6 },
  title: { inside: 10, start: 30, word: 20 },
} as const

/** A name that is exactly the query, or begins with all of it, stands first. */
const WHOLE_TITLE = 100
const TITLE_BEGINS = 40
/** A name that holds every word stands before one that lacks a word, however
 * the words stand in either: more than any sum of the weights above reaches. */
const EVERY_WORD_IN_TITLE = 1000

/** How well an entry answers the terms, or null where a term is missing. */
function scoreOf(entry: SearchEntry, terms: readonly string[], query: string): number | null {
  const title = fold(entry.title).text
  const keywords = (entry.keywords ?? []).map((keyword) => fold(keyword).text)
  const details = (entry.details ?? []).map((detail) => fold(detail).text)
  let score = 0
  let everyInTitle = true
  for (const term of terms) {
    const inTitle = placeOf(title, term)
    if (inTitle) {
      score += WEIGHT.title[inTitle]
      continue
    }
    everyInTitle = false
    const inKeyword = keywords.map((keyword) => placeOf(keyword, term)).find((place) => place !== null)
    if (inKeyword) {
      score += WEIGHT.keywords[inKeyword]
      continue
    }
    if (details.some((detail) => detail.includes(term))) {
      score += WEIGHT.details
      continue
    }
    return null
  }
  if (everyInTitle) score += EVERY_WORD_IN_TITLE
  if (title === query) score += WHOLE_TITLE
  else if (title.startsWith(query)) score += TITLE_BEGINS
  return score
}

/** The excerpt that shows why an entry was found where its name lacks a
 * word: of the detail that holds the most of the words the name lacks (the
 * first of equals), cut around the first of them, with every word marked. */
function detailOf(details: readonly string[], terms: readonly string[], missing: readonly string[]): Marked | null {
  let best: { held: number; text: string } | null = null
  for (const text of details) {
    const folded = fold(text).text
    const held = missing.filter((term) => folded.includes(term)).length
    if (held > (best?.held ?? 0)) best = { held, text }
  }
  if (!best) return null
  const around = findMarks(best.text, missing)[0]
  return excerpt(best.text, findMarks(best.text, terms), EXCERPT_LENGTH, around)
}

/**
 * The entries that hold every word of the query, best first; among equal
 * matches the newer first, then in the order they came. An empty query
 * finds nothing.
 */
export function searchEntries<E extends SearchEntry>(entries: readonly E[], query: string): Array<SearchMatch<E>> {
  const terms = queryTerms(query)
  if (terms.length === 0) return []
  const whole = terms.join(' ')
  const matches: Array<SearchMatch<E> & { order: number }> = []
  entries.forEach((entry, order) => {
    const score = scoreOf(entry, terms, whole)
    if (score === null) return
    const titleMarks = findMarks(entry.title, terms)
    const titleText = fold(entry.title).text
    const missing = terms.filter((term) => !titleText.includes(term))
    const detail = missing.length > 0 ? detailOf(entry.details ?? [], terms, missing) : null
    matches.push({ detail, entry, order, score, title: { marks: titleMarks, text: entry.title } })
  })
  matches.sort((a, b) => b.score - a.score || b.entry.recency - a.entry.recency || a.order - b.order)
  return matches.map(({ detail, entry, score, title }) => ({ detail, entry, score, title }))
}
