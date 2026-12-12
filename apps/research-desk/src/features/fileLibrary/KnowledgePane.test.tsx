import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { EmbeddingQuota } from '@/features/quota/useEmbeddingQuota'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { KnowledgePane, type KnowledgeIndexEntry, type KnowledgeSharedEntry } from './KnowledgePane'
import type { IndexCondition } from './resourcesModel'

// The question: does the card of an index say in one sentence what is in it,
// and its state as a dot and a word in the right tone, for every state an
// index can be in, also those the demo never shows? Do shared collections
// and the card that creates an index stand in the same gallery, and does the
// page say why no index can be created where it cannot?

const entry = (over: Partial<KnowledgeIndexEntry> = {}): KnowledgeIndexEntry => ({
  changedAt: '2026-01-01T10:00:00.000Z',
  condition: { kind: 'current' },
  files: 3,
  id: 'index-1',
  sources: ['Recht'],
  title: 'EU-Recht',
  ...over,
})

type Pane = {
  creating?: boolean
  embeddingQuota?: EmbeddingQuota | null
  indexes?: KnowledgeIndexEntry[]
  openIndexId?: string | null
  openSharedId?: string | null
  query?: string
  shared?: KnowledgeSharedEntry[]
  unavailable?: { label: string; says: string } | null
}

function pane({
  creating = false,
  embeddingQuota = null,
  indexes = [entry()],
  openIndexId = null,
  openSharedId = null,
  query = '',
  shared = [],
  unavailable = null,
}: Pane = {}): string {
  return renderToStaticMarkup(
    <LocaleProvider initialLocale="de">
      <KnowledgePane
        creating={creating}
        embeddingQuota={embeddingQuota}
        indexes={indexes}
        onNewIndex={() => undefined}
        onOpenIndex={() => undefined}
        onOpenShared={() => undefined}
        openIndexId={openIndexId}
        openSharedId={openSharedId}
        query={query}
        shared={shared}
        unavailable={unavailable}
      />
    </LocaleProvider>,
  )
}

const text = (markup: string) => markup.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
const part = (markup: string, attribute: string) => new RegExp(`<[^>]*${attribute}[^>]*>(.*?)</`).exec(markup)?.[1].replace(/<[^>]+>/g, '') ?? null

/** The state of the one card: its kind, its tone, its words, the note at the
 * foot's end, and which mark of a build it carries. */
function state(condition: IndexCondition) {
  const markup = pane({ indexes: [entry({ condition })] })
  const tag = /<span[^>]*data-index-state="[^"]*"[^>]*>/.exec(markup)![0]
  return {
    build: /data-build-stages="(\w+)"/.exec(markup)?.[1] ?? (markup.includes('data-build-share') ? 'share' : null),
    dot: tag.includes('inqtrix-state'),
    kind: /data-index-state="([\w-]+)"/.exec(tag)![1],
    note: part(markup, 'data-index-note'),
    tone: /data-state-tone="(\w+)"/.exec(tag)?.[1] ?? 'rest',
    words: part(markup, 'data-index-state'),
  }
}

describe('KnowledgePane', () => {
  it('says in one sentence how many files an index holds and where they come from', () => {
    const sentence = (over: Partial<KnowledgeIndexEntry>) => part(pane({ indexes: [entry(over)] }), 'data-index-files')
    expect(sentence({ files: 1, sources: ['Recht'] })).toBe('1 Datei aus „Recht“')
    expect(sentence({ files: 51, sources: ['Recht'] })).toBe('51 Dateien aus „Recht“')
    expect(sentence({ files: 3, sources: ['Recht', 'Markt'] })).toBe('3 Dateien aus „Recht“ und „Markt“')
    expect(sentence({ files: 9, sources: ['Recht', 'Markt', 'Eigenes'] })).toBe('9 Dateien aus 3 Sammlungen')
    expect(sentence({ files: 0, sources: [] })).toBe('Noch keine Dateien')
  })

  it('says the state as a dot and a word: green when current, yellow where a person has to act, quiet at rest', () => {
    expect(state({ kind: 'current' })).toEqual({ build: null, dot: true, kind: 'current', note: '1. Jan.', tone: 'done', words: 'Aktuell' })
    expect(state({ count: 1, kind: 'missing' })).toMatchObject({ tone: 'attention', words: '1 neue Datei fehlt' })
    expect(state({ count: 4, kind: 'missing' })).toMatchObject({ tone: 'attention', words: '4 neue Dateien fehlen' })
    expect(state({ kind: 'unbuilt' })).toMatchObject({ tone: 'attention', words: 'Noch nicht aufgebaut' })
    expect(state({ kind: 'stale' })).toMatchObject({ tone: 'attention', words: 'Nicht aktuell' })
    expect(state({ kind: 'paused' })).toMatchObject({ tone: 'attention', words: 'Angehalten' })
    expect(state({ kind: 'failed' })).toMatchObject({ tone: 'attention', words: 'Gescheitert' })
    expect(state({ kind: 'leave-failed' })).toMatchObject({ tone: 'attention', words: 'Löschen gescheitert' })
    expect(state({ kind: 'leaving' })).toMatchObject({ tone: 'rest', words: 'Wird gelöscht' })
    expect(state({ kind: 'empty' })).toMatchObject({ tone: 'rest', words: 'Leer' })
  })

  it('shows how far a build has come: its stage where the server names one, the share of the files otherwise', () => {
    expect(state({ done: 2, kind: 'building', stage: 'embed', total: 5, waiting: null }))
      .toEqual({ build: 'embed', dot: true, kind: 'building', note: 'Einbetten · 2 von 5', tone: 'running', words: 'Wird aufgebaut' })
    expect(state({ done: 2, kind: 'building', stage: null, total: 5, waiting: null }))
      .toMatchObject({ build: 'share', note: '2 von 5', tone: 'running', words: 'Wird aufgebaut' })
    // A build whose job is not known yet claims no numbers.
    expect(state({ done: 0, kind: 'building', stage: null, total: 0, waiting: null })).toMatchObject({ build: 'share', note: '' })
    // Waiting for a place is no build yet: quiet, with the place, without a line.
    expect(state({ done: 0, kind: 'building', stage: 'prepare', total: 5, waiting: 3 }))
      .toMatchObject({ build: null, note: 'Platz 3', tone: 'rest', words: 'In der Warteschlange' })
  })

  it('puts the share of the files on the line of a build', () => {
    const markup = pane({ indexes: [entry({ condition: { done: 1, kind: 'building', stage: null, total: 4, waiting: null } })] })
    expect(/--meter-share:\s*([\d.]+)/.exec(markup)?.[1]).toBe('0.25')
  })

  it('shows collections of the server as cards in the same gallery, with how they are shared', () => {
    const markup = pane({
      shared: [
        { access: { mode: 'shared', permission: 'view' }, documents: 12, id: 'c1', title: 'Marktstudien' },
        { access: { mode: 'shared', permission: 'edit' }, documents: 1, id: 'c2', title: 'Verträge' },
        { access: { mode: 'owner' }, documents: 4, id: 'c3', title: 'Altbestand' },
      ],
    })
    expect(markup.match(/data-knowledge-kind="(\w+)"/g)).toEqual([
      'data-knowledge-kind="index"',
      'data-knowledge-kind="shared"',
      'data-knowledge-kind="shared"',
      'data-knowledge-kind="shared"',
    ])
    // A collection holds documents, as its sheet lists them; whose it is
    // stands in its foot, in the words of the sheet's foot.
    expect(text(markup)).toContain('Marktstudien 12 Dokumente Mit mir geteilt, nur ansehen')
    expect(text(markup)).toContain('Verträge 1 Dokument Mit mir geteilt, darf bearbeiten')
    expect(text(markup)).toContain('Altbestand 4 Dokumente Eigene Sammlung')
    expect(markup.match(/data-collection-access="(\w+)"/g)).toEqual([
      'data-collection-access="shared"',
      'data-collection-access="shared"',
      'data-collection-access="owner"',
    ])
    for (const part of markup.split('data-knowledge-kind="shared"').slice(1)) {
      const card = part.split('data-knowledge-card=')[0]
      expect(card.indexOf('inqtrix-card-foot')).toBeGreaterThan(-1)
      expect(card.indexOf('data-collection-access')).toBeGreaterThan(card.indexOf('inqtrix-card-foot'))
    }
  })

  it('offers the card that creates an index, and says what the page is for', () => {
    const free = pane()
    expect(/<button[^>]*data-knowledge-new[^>]*>/.exec(free)![0]).not.toContain('disabled')
    expect(text(free)).toContain('Index erstellen')
    expect(part(free, 'data-knowledge-intro')).toBe('Was der Agent in deinen Dateien finden kann.')
    expect(free).not.toContain('data-knowledge-unavailable')
  })

  const off = { label: 'Wissensbasis abgeschaltet', says: 'Indizes bleiben lesbar.' }

  it('says above the cards why nothing is built where the knowledge does not work, and offers to create none', () => {
    const markup = pane({ unavailable: off })
    // The reason takes the place of what the page is for: a yellow dot and its name.
    const reason = /<span[^>]*data-knowledge-unavailable="above"[^>]*>/.exec(markup)![0]
    expect(reason).toContain('inqtrix-state')
    expect(reason).toContain('data-state-tone="attention"')
    expect(part(markup, 'data-knowledge-unavailable="above"')).toBe('Wissensbasis abgeschaltet')
    expect(text(markup)).not.toContain('Was der Agent in deinen Dateien finden kann.')
    expect(part(markup, 'data-knowledge-unavailable-says')).toBe('Indizes bleiben lesbar.')
    // The cards stay to be read; the one that creates an index is not among them.
    expect(markup).toContain('data-knowledge-card="index-1"')
    expect(markup).not.toContain('data-knowledge-new')
    expect(markup).not.toContain('data-knowledge-unavailable="alone"')
    // A shared collection alone is a card to read as well.
    const shared: KnowledgeSharedEntry[] = [{ access: { mode: 'owner' }, documents: 2, id: 'c1', title: 'Sammlung' }]
    expect(pane({ indexes: [], shared, unavailable: off })).toContain('data-knowledge-unavailable="above"')
  })

  it('says it in the place of the cards where there is none', () => {
    const markup = pane({ indexes: [], unavailable: off })
    expect(markup).toContain('data-knowledge-unavailable="alone"')
    expect(text(markup)).toContain('Wissensbasis abgeschaltet Indizes bleiben lesbar.')
    // Said once: not above as well, and no gallery without a card.
    expect(markup).not.toContain('data-knowledge-unavailable="above"')
    expect(markup).not.toContain('data-knowledge-unavailable-says')
    expect(markup).not.toContain('data-knowledge-cards')
    expect(markup).not.toContain('data-knowledge-new')
    expect(part(markup, 'data-knowledge-intro')).toBe('Was der Agent in deinen Dateien finden kann.')
    // Without the reason, a page without an index offers to create one.
    expect(pane({ indexes: [] })).toContain('data-knowledge-new')
  })

  it('marks the card of the index whose sheet is open, and no other', () => {
    const indexes = [entry(), entry({ id: 'index-2', title: 'Anbieter-Wissen' })]
    const shared: KnowledgeSharedEntry[] = [{ access: { mode: 'owner' }, documents: 2, id: 'index-2', title: 'Sammlung' }]
    const marked = (markup: string) => [...markup.matchAll(/<button[^>]*aria-current="true"[^>]*>/g)]
      .map((match) => `${/data-knowledge-kind="([a-z]+)"/.exec(match[0])?.[1]}:${/data-knowledge-card="([^"]+)"/.exec(match[0])?.[1]}`)
    expect(marked(pane({ indexes, shared }))).toEqual([])
    // A collection that carries the same id is not the index.
    expect(marked(pane({ indexes, openIndexId: 'index-2', shared }))).toEqual(['index:index-2'])
  })

  it('marks the card of the collection whose sheet is open, and no index that carries its id', () => {
    const indexes = [entry(), entry({ id: 'index-2', title: 'Anbieter-Wissen' })]
    const shared: KnowledgeSharedEntry[] = [{ access: { mode: 'owner' }, documents: 2, id: 'index-2', title: 'Sammlung' }]
    const marked = (markup: string) => [...markup.matchAll(/<button[^>]*aria-current="true"[^>]*>/g)]
      .map((match) => `${/data-knowledge-kind="([a-z]+)"/.exec(match[0])?.[1]}:${/data-knowledge-card="([^"]+)"/.exec(match[0])?.[1]}`)
    expect(marked(pane({ indexes, openSharedId: 'index-2', shared }))).toEqual(['shared:index-2'])
    expect(marked(pane({ indexes, openSharedId: 'elsewhere', shared }))).toEqual([])
  })

  it('marks the card that creates an index while its sheet is open', () => {
    const fresh = (markup: string) => /<button[^>]*data-knowledge-new[^>]*>/.exec(markup)![0]
    expect(fresh(pane())).not.toContain('aria-current')
    expect(fresh(pane({ creating: true }))).toContain('aria-current="true"')
    // No card of an index is marked with it.
    expect(pane({ creating: true }).match(/aria-current="true"/g)).toHaveLength(1)
  })

  it('narrows the cards by their names and says when none is left', () => {
    const indexes = [entry(), entry({ id: 'index-2', title: 'Anbieter-Wissen' })]
    const shared: KnowledgeSharedEntry[] = [{ access: { mode: 'shared', permission: 'view' }, documents: 2, id: 'c1', title: 'Anbieter-Studien' }]
    const found = pane({ indexes, query: ' anBIE ', shared })
    expect(found.match(/data-card-title="[^"]*">([^<]*)</g)?.map((title) => title.split('>')[1].slice(0, -1)))
      .toEqual(['Anbieter-Wissen', 'Anbieter-Studien'])
    // While a search narrows the cards, the card for a new index steps aside.
    expect(found).not.toContain('data-knowledge-new')
    const none = pane({ indexes, query: 'zzz', shared })
    expect(none).not.toContain('data-knowledge-card')
    expect(text(none)).toContain('Kein Index gefunden')
  })

  it('says how much of the quota for embeddings is used, and marks it once it is used up', () => {
    const quota = (over: Partial<EmbeddingQuota>): EmbeddingQuota => ({ exhausted: false, limit: 2_000_000, periodStart: 0, resetAt: 0, used: 900_000, ...over })
    /** The words after the quota's sign. */
    const words = (markup: string) => /data-knowledge-quota[^>]*>.*?<\/svg>([^<]*)</.exec(markup)?.[1] ?? null
    expect(pane()).not.toContain('data-knowledge-quota')
    const limited = pane({ embeddingQuota: quota({}) })
    expect(words(limited)).toBe('900k von 2M Token')
    expect(/<span[^>]*data-knowledge-quota[^>]*>/.exec(limited)![0]).not.toContain('data-exhausted')
    expect(words(pane({ embeddingQuota: quota({ limit: null }) }))).toBe('900k Token')
    expect(/<span[^>]*data-knowledge-quota[^>]*>/.exec(pane({ embeddingQuota: quota({ exhausted: true, used: 2_000_000 }) }))![0]).toContain('data-exhausted')
  })
})
