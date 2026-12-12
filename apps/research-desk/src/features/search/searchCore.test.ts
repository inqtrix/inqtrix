import { describe, expect, it } from 'vitest'

import { excerpt, fold, searchEntries, type SearchEntry } from './searchCore'

const marked = (text: string, marks: Array<[number, number]>) => marks.map(([from, to]) => text.slice(from, to))
const ids = (entries: readonly SearchEntry[], query: string) => searchEntries(entries, query).map((match) => match.entry.id)

// The question each test answers: does the search find what a person means
// by a few letters, mark it, and list the best match first?
describe('fold', () => {
  it('drops accents, writes ß as ss and lowers case, keeping the way back to the original', () => {
    const folded = fold('Café Straße')
    expect(folded.text).toBe('cafe strasse')
    // Both s of the folded ß point back to the one ß at index 9.
    expect(folded.source.slice(9, 11)).toEqual([9, 9])
  })
})

describe('searchEntries', () => {
  const entries: SearchEntry[] = [
    { details: ['Was verlangt die Konformitätsbewertung?'], id: 'ai-act', recency: 3, title: 'Hochrisiko nach dem AI Act' },
    { id: 'vienna', recency: 1, title: 'Wiener Cafés an der Gumpendorfer Straße' },
    { details: ['Welche Speicher lohnen sich?'], id: 'battery', recency: 2, title: 'Digitaler Zwilling eines Batteriespeichers' },
  ]

  it('finds accented and ß spellings from plain input, in any case, and marks the original letters', () => {
    const [match] = searchEntries(entries, 'CAFE strasse')
    expect(match.entry.id).toBe('vienna')
    expect(marked(match.title.text, match.title.marks)).toEqual(['Café', 'Straße'])
    expect(ids(entries, 'STRAẞE')).toEqual(['vienna'])
  })

  it('keeps an accent written after its letter within the mark', () => {
    // As macOS writes file names: the umlaut as a mark of its own after the a.
    const name = 'Präsentation.pdf'
    const [match] = searchEntries([{ id: 'file', recency: 0, title: name }], 'pra')
    expect(marked(match.title.text, match.title.marks)).toEqual(['Prä'])
  })

  it('needs every word somewhere in the entry', () => {
    expect(ids(entries, 'cafe wien')).toEqual(['vienna'])
    expect(ids(entries, 'cafe batterie')).toEqual([])
  })

  it('finds an entry by a question and shows the excerpt of that question with its mark', () => {
    const [match] = searchEntries(entries, 'konformitat')
    expect(match.entry.id).toBe('ai-act')
    expect(match.detail && marked(match.detail.text, match.detail.marks)).toEqual(['Konformität'])
  })

  it('shows no excerpt where the name holds every word', () => {
    expect(searchEntries(entries, 'speicher').find((match) => match.entry.id === 'battery')?.detail).toBeNull()
  })

  it('shows the question that holds the word the name lacks, not the first question with any word', () => {
    const session: SearchEntry = {
      details: ['Welche Speicher lohnen sich?', 'Und im Winter?'],
      id: 'battery',
      recency: 0,
      title: 'Batteriespeicher',
    }
    const [match] = searchEntries([session], 'speicher winter')
    expect(match.detail?.text).toBe('Und im Winter?')
    expect(match.detail && marked(match.detail.text, match.detail.marks)).toEqual(['Winter'])
  })

  it('cuts a long question around the word the name lacks, even where a word of the name comes first', () => {
    const question = `Speicher ${'und noch mehr Text '.repeat(12)}im Winter, wenn es kalt ist`
    const [match] = searchEntries([{ details: [question], id: 'battery', recency: 0, title: 'Batteriespeicher' }], 'speicher winter')
    expect(match.detail && marked(match.detail.text, match.detail.marks)).toContain('Winter')
  })

  it('lists a name with every word before a name that lacks one, however well that one begins', () => {
    const both: SearchEntry[] = [
      { details: ['Prüfe die Konformität'], id: 'name-and-question', recency: 9, title: 'Bericht' },
      { id: 'name-alone', recency: 0, title: 'Jahresbericht zur Konformität' },
    ]
    expect(ids(both, 'bericht konformität')).toEqual(['name-alone', 'name-and-question'])
  })

  it('lists a name that begins with the word before one with a word that begins with it, before one that holds it', () => {
    const names: SearchEntry[] = [
      { id: 'inside', recency: 9, title: 'Vorbereitung' },
      { id: 'word', recency: 9, title: 'Neue Bereiche' },
      { id: 'start', recency: 0, title: 'Bereit zum Start' },
    ]
    expect(ids(names, 'berei')).toEqual(['start', 'word', 'inside'])
  })

  it('lists a match in the name before a match in a hidden word, before one in a question', () => {
    const kinds: SearchEntry[] = [
      { details: ['Dunkel oder hell?'], id: 'question', recency: 9, title: 'Eine Frage' },
      { id: 'keyword', keywords: ['dunkel'], recency: 9, title: 'Darstellung' },
      { id: 'title', recency: 0, title: 'Dunkelmodus' },
    ]
    expect(ids(kinds, 'dunkel')).toEqual(['title', 'keyword', 'question'])
  })

  it('lists the newer of two equal matches first and keeps the given order where nothing tells them apart', () => {
    const equal: SearchEntry[] = [
      { id: 'old', recency: 1, title: 'Bericht' },
      { id: 'new', recency: 5, title: 'Bericht' },
      { id: 'first', recency: 0, title: 'Berichte' },
      { id: 'second', recency: 0, title: 'Berichte' },
    ]
    expect(ids(equal, 'bericht')).toEqual(['new', 'old', 'first', 'second'])
  })

  it('finds nothing for an empty query', () => {
    expect(searchEntries(entries, '   ')).toEqual([])
  })
})

describe('excerpt', () => {
  it('cuts a long text around its first mark at word boundaries and moves the marks with it', () => {
    const text = `${'Vorlauf '.repeat(20)}Treffer im Text ${'Nachlauf '.repeat(30)}`
    const from = text.indexOf('Treffer')
    const cut = excerpt(text, [[from, from + 7]])
    expect(cut.text.startsWith('…')).toBe(true)
    expect(cut.text.endsWith('…')).toBe(true)
    expect(marked(cut.text, cut.marks)).toEqual(['Treffer'])
    expect(cut.text.length).toBeLessThanOrEqual(122)
    // Whole words on both sides: what stands between the ellipses begins
    // after a space of the text and ends before one.
    const kept = cut.text.slice(1, -1)
    const at = text.indexOf(kept)
    expect(at).toBeGreaterThan(0)
    expect(text[at - 1]).toBe(' ')
    expect(text[at + kept.length]).toBe(' ')
  })

  it('keeps the mark inside a word that runs past the end of the excerpt', () => {
    // The last space before the cut lies before the mark: cutting there
    // would leave the mark out.
    const text = `Bitte prüfe siehe auf https://ki.eu/konformitaet/${'anhang/'.repeat(20)}details.html und fasse zusammen`
    const from = text.indexOf('konformitaet')
    const cut = excerpt(text, [[from, from + 12]])
    expect(marked(cut.text, cut.marks)).toEqual(['konformitaet'])
  })

  it('leaves a short text whole', () => {
    expect(excerpt('Kurz und gut', [[0, 4]])).toEqual({ marks: [[0, 4]], text: 'Kurz und gut' })
  })
})
