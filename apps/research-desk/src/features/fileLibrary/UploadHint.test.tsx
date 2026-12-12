import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { LocaleProvider } from '@/i18n/LocaleProvider'
import type { KnowledgeTarget } from './resourcesModel'
import { UploadHint } from './UploadHint'

// The question: does the page say how many uploaded files are ready and ask
// whether they should go into the knowledge, name the index where there is
// one alone, and offer the right way for one index, several and none?

const law: KnowledgeTarget = { id: 'law', missing: 2, title: 'EU-Recht' }
const vendors: KnowledgeTarget = { id: 'vendors', missing: 2, title: 'Anbieter-Wissen' }

const hint = (count: number, targets: KnowledgeTarget[]) => renderToStaticMarkup(
  <LocaleProvider initialLocale="de">
    <UploadHint count={count} onAdd={() => undefined} onLater={() => undefined} onNew={() => undefined} targets={targets} />
  </LocaleProvider>,
)
const part = (markup: string, attribute: string) => new RegExp(`<[^>]*${attribute}[^>]*>([^<]*)<`).exec(markup)?.[1] ?? null

describe('the offer after an upload', () => {
  it('says how many files are ready, and asks about one file as about one', () => {
    expect(part(hint(4, [law, vendors]), 'data-upload-hint-ready')).toBe('4 Dateien sind bereit.')
    expect(part(hint(4, [law, vendors]), 'data-upload-hint-ask')).toBe('Sollen sie ins Wissen, damit der Agent sie findet?')
    expect(part(hint(1, [law, vendors]), 'data-upload-hint-ready')).toBe('1 Datei ist bereit.')
    expect(part(hint(1, [law, vendors]), 'data-upload-hint-ask')).toBe('Soll sie ins Wissen, damit der Agent sie findet?')
  })

  it('names the index where there is one alone, and adds to it at a press', () => {
    const markup = hint(2, [law])
    expect(part(markup, 'data-upload-hint-ask')).toBe('Sollen sie ins Wissen „EU-Recht“, damit der Agent sie findet?')
    expect(part(hint(1, [law]), 'data-upload-hint-ask')).toBe('Soll sie ins Wissen „EU-Recht“, damit der Agent sie findet?')
    expect(part(markup, 'data-upload-hint-add')).toBe('Hinzufügen')
    // The button adds; it opens no menu.
    expect(/<button[^>]*data-upload-hint-add[^>]*>/.exec(markup)![0]).not.toContain('aria-haspopup')
  })

  it('asks which index where there are several: the button opens a menu', () => {
    const markup = hint(2, [law, vendors])
    expect(part(markup, 'data-upload-hint-ask')).not.toContain('EU-Recht')
    expect(part(markup, 'data-upload-hint-add')).toBe('Hinzufügen')
    expect(/<button[^>]*data-upload-hint-add[^>]*>/.exec(markup)![0]).toContain('aria-haspopup="menu"')
  })

  it('leads to an index created with the files where there is none', () => {
    const markup = hint(2, [])
    expect(part(markup, 'data-upload-hint-ask')).toBe('Sollen sie ins Wissen, damit der Agent sie findet?')
    expect(part(markup, 'data-upload-hint-add')).toBe('Index erstellen')
    expect(/<button[^>]*data-upload-hint-add[^>]*>/.exec(markup)![0]).not.toContain('aria-haspopup')
  })

  it('offers to put the offer away, before the way into the knowledge', () => {
    const markup = hint(2, [law])
    expect(part(markup, 'data-upload-hint-later')).toBe('Später')
    expect(markup.indexOf('data-upload-hint-later')).toBeLessThan(markup.indexOf('data-upload-hint-add'))
    expect(/<div[^>]*data-upload-hint="true"[^>]*>/.exec(markup)![0]).toContain('role="status"')
  })
})
