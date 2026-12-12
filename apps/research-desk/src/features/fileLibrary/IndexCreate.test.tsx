import { renderToStaticMarkup } from 'react-dom/server'
import type { ReactElement } from 'react'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import type { FileAssetRecord } from '@/features/project/types'
import type { EmbeddingQuota } from '@/features/quota/useEmbeddingQuota'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { CreateMethod, CreateReview, IndexCreate } from './IndexCreate'

// The question: does the sheet in which an index is created begin with its
// content, say what stands against going on, and lead on only then? Does the
// method name the model and say what holds for it on a server? Does the last
// step say what the index will be, and that it is not built where the quota
// for embeddings is used up?

const models = [
  { dims: 3072, id: 'text-embedding-3-large', label: 'Embedding 3 large', provider: 'OpenAI' },
  { dims: 1536, id: 'text-embedding-3-small', label: 'Embedding 3 small', provider: 'OpenAI' },
] as const

const render = (element: ReactElement) => renderToStaticMarkup(
  <LocaleProvider initialLocale="de">
    <TooltipProvider>{element}</TooltipProvider>
  </LocaleProvider>,
)
const tag = (markup: string, attribute: string): string => (
  markup.match(new RegExp(`<[a-z0-9]+[^>]*\\s${attribute}(=|\\s|>)[^>]*>`))?.[0] ?? ''
)
const textOf = (markup: string, attribute: string): string => {
  const start = markup.search(new RegExp(`<[a-z0-9]+[^>]*\\s${attribute}(=|\\s|>)`))
  if (start < 0) return ''
  const rest = markup.slice(start)
  const name = rest.match(/^<([a-z0-9]+)/)?.[1] ?? ''
  return rest.slice(0, rest.indexOf(`</${name}>`)).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
}

describe('the sheet in which an index is created', () => {
  const file = (id: string): FileAssetRecord => ({ fileName: `${id}.pdf`, groupId: null, id, label: id, sectionId: 's1' } as FileAssetRecord)
  const sheet = (files: FileAssetRecord[] = [file('a'), file('b')], presetFileIds?: string[]) => render(
    <IndexCreate
      choice={{ files, groups: [], sections: [{ id: 's1', title: 'Recht' }] }}
      embedModels={models}
      embeddingQuota={null}
      onClose={() => undefined}
      onCreate={() => undefined}
      presetFileIds={presetFileIds}
      serverBacked
      serverFeatureLabels={null}
      titleId="title"
    />,
  )

  it('begins with the content: a name to replace and the files of the library', () => {
    const markup = sheet()
    expect(markup).toContain('>Index erstellen</h2>')
    expect(tag(markup, 'data-index-create')).toContain('data-index-create="content"')
    expect(tag(markup, 'id="[^"]*"[^>]*value')).toContain('value="Neuer Index"')
    expect([...markup.matchAll(/data-choice-file="([a-z]+)"/g)].map((match) => match[1])).toEqual(['a', 'b'])
    // The steps stand as a path; the first is where a person is.
    expect(textOf(markup, 'data-create-steps')).toBe('Inhalt Verfahren Prüfen')
    expect(markup).toMatch(/aria-current="step"[^>]*>Inhalt</)
    // No step lies behind, so none leads back.
    expect(markup).not.toContain('inqtrix-path-step')
    expect(markup).not.toContain('data-create-back')
  })

  it('says what the content lacks and does not lead on without a file', () => {
    const markup = sheet()
    expect(textOf(markup, 'data-create-says-foot')).toBe('Wähle mindestens eine Datei.')
    expect(textOf(markup, 'data-create-next')).toBe('Weiter')
    expect(tag(markup, 'data-create-next')).toMatch(/\sdisabled=""/)
  })

  it('begins with the files a person brings along chosen, and leads on with them', () => {
    const markup = sheet([file('a'), file('b'), file('c')], ['b', 'c'])
    const checks = markup.split('data-list-row').slice(1)
      .filter((row) => row.includes('data-choice-file='))
      .map((row) => `${/data-choice-file="([a-z]+)"/.exec(row)![1]} ${/aria-checked="([a-z]+)"/.exec(row)![1]}`)
    expect(checks).toEqual(['a false', 'b true', 'c true'])
    expect(textOf(markup, 'data-create-says-foot')).toBe('2 Dateien gewählt')
    expect(tag(markup, 'data-create-next')).not.toMatch(/\sdisabled=""/)
    // A file that is not in the library is not chosen with them.
    expect(textOf(sheet([file('a')], ['a', 'gone']), 'data-create-says-foot')).toBe('1 Datei gewählt')
  })

  it('says that there are no files where the library is empty', () => {
    expect(sheet([])).toContain('Du hast noch keine Dateien. Lade welche hoch.')
  })
})

describe('the method of an index that is created', () => {
  const method = (over: { model?: string | null; serverBacked?: boolean; serverFeatureLabels?: string[] | null } = {}) => render(
    <CreateMethod
      embedModels={models}
      model={over.model === undefined ? 'text-embedding-3-large' : over.model}
      onModel={() => undefined}
      serverBacked={over.serverBacked ?? true}
      serverFeatureLabels={over.serverFeatureLabels ?? null}
    />,
  )

  it('names the model, its dimensions and where the index is built', () => {
    const markup = method({ serverFeatureLabels: ['Hybrid-Suche', 'Reranking'] })
    expect(textOf(markup, 'data-create-model')).toContain('Embedding 3 large')
    expect(tag(markup, 'data-create-model')).not.toMatch(/\sdisabled=""/)
    expect(textOf(markup, 'data-fact="dimensions"')).toBe('3.072')
    expect(textOf(markup, 'data-fact="built"')).toBe('Auf dem Server Der Server nutzt dazu: Hybrid-Suche, Reranking')
    expect(textOf(method({ model: 'text-embedding-3-small' }), 'data-fact="dimensions"')).toBe('1.536')
  })

  it('says on a server that the model stays, and not in a demonstration', () => {
    expect(textOf(method(), 'data-create-model-note'))
      .toBe('Nach dem ersten Aufbau auf dem Server lässt sich das Modell nicht mehr wechseln.')
    const demo = method({ serverBacked: false, serverFeatureLabels: ['Hybrid-Suche'] })
    expect(demo).not.toContain('data-create-model-note')
    expect(textOf(demo, 'data-fact="built"')).toBe('Vorführung ohne Server')
  })

  it('names no dimensions while no model is chosen', () => {
    expect(method({ model: null })).not.toContain('data-fact="dimensions"')
  })
})

describe('the review of an index that is created', () => {
  const quota = (over: Partial<EmbeddingQuota> = {}): EmbeddingQuota => ({
    exhausted: false,
    limit: 2_000_000,
    periodStart: 0,
    resetAt: 1_798_761_600,
    used: 900_000,
    ...over,
  })
  const review = (over: { embeddingQuota?: EmbeddingQuota | null; files?: number; serverBacked?: boolean; sources?: string[] } = {}) => render(
    <CreateReview
      embeddingQuota={over.embeddingQuota === undefined ? null : over.embeddingQuota}
      files={over.files ?? 12}
      modelLabel="Embedding 3 large"
      name="EU-Recht"
      sections={1234}
      serverBacked={over.serverBacked ?? true}
      sources={over.sources ?? ['Recht', 'Markt']}
    />,
  )

  it('says what the index will be: its name, its files, its sections and its model', () => {
    const markup = review()
    expect(textOf(markup, 'data-create-says')).toBe('„Index erstellen“ legt den Index an und baut ihn auf.')
    expect(textOf(markup, 'data-fact="name"')).toBe('EU-Recht')
    expect(textOf(markup, 'data-fact="files"')).toBe('12 Dateien aus „Recht“ und „Markt“')
    expect(textOf(markup, 'data-fact="sections"')).toMatch(/^etwa 1\.234 Geschätzt/)
    expect(textOf(markup, 'data-fact="model"')).toBe('Embedding 3 large')
    // Without a quota there is nothing to say about one.
    expect(markup).not.toContain('data-fact="quota"')
    expect(textOf(review({ files: 1, sources: ['Recht'] }), 'data-fact="files"')).toBe('1 Datei aus „Recht“')
  })

  it('says how much of the quota for embeddings is free, on a server', () => {
    expect(textOf(review({ embeddingQuota: quota() }), 'data-fact="quota"')).toBe('1.1M Token frei')
    expect(textOf(review({ embeddingQuota: quota({ limit: null }) }), 'data-fact="quota"')).toBe('Ohne Grenze')
    // More used than the limit leaves nothing, not less than nothing.
    expect(textOf(review({ embeddingQuota: quota({ used: 3_000_000 }) }), 'data-fact="quota"')).toBe('0 Token frei')
    // A demonstration draws on no quota.
    expect(review({ embeddingQuota: quota(), serverBacked: false })).not.toContain('data-fact="quota"')
  })

  it('says that the index is not built where the quota is used up, and when it comes back', () => {
    const markup = review({ embeddingQuota: quota({ exhausted: true, used: 2_000_000 }) })
    expect(textOf(markup, 'data-create-says'))
      .toBe('Der Index wird angelegt, aber nicht aufgebaut: Das Kontingent für Einbettungen ist erschöpft.')
    expect(textOf(markup, 'data-create-notice="quota"')).toMatch(/^Das Kontingent für Einbettungen ist erschöpft\. Am \d+\. \S+ beginnt es neu\./)
    // In a demonstration a used-up quota stands against nothing.
    const demo = review({ embeddingQuota: quota({ exhausted: true }), serverBacked: false })
    expect(textOf(demo, 'data-create-says')).toBe('„Index erstellen“ legt den Index an und baut ihn auf.')
    expect(demo).not.toContain('data-create-notice')
  })
})
