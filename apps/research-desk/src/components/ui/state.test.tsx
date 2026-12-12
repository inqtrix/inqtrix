import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'

import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { State } from './state'

// The question: does one block draw every state of the desk, with the word in
// the colour of the text where the state says something and grey at rest, in
// the size of a list or of a line of facts, and is it the only one?

const tag = (markup: string) => /^<span[^>]*>/.exec(markup)![0]

describe('a state', () => {
  it('says something in the colour of the text, with its tone for the dot', () => {
    const markup = renderToStaticMarkup(<State tone="attention">Braucht Aufmerksamkeit</State>)
    expect(tag(markup)).toContain('data-state-tone="attention"')
    expect(tag(markup)).toMatch(/class="inqtrix-state t-list-regular text-foreground"/)
    expect(markup).toContain('>Braucht Aufmerksamkeit</span>')
  })

  it('rests in grey, without a tone', () => {
    const markup = renderToStaticMarkup(<State>Aus</State>)
    expect(tag(markup)).not.toContain('data-state-tone')
    expect(tag(markup)).toMatch(/class="inqtrix-state t-list-regular text-muted-foreground"/)
  })

  it('takes the smaller size in a line of facts', () => {
    const markup = renderToStaticMarkup(<State size="meta" tone="done">Gespeichert</State>)
    expect(tag(markup)).toMatch(/class="inqtrix-state t-meta text-foreground"/)
    expect(tag(markup)).not.toContain('t-list-regular')
  })

  it('carries what its place gives it', () => {
    const markup = renderToStaticMarkup(
      <State className="min-w-0" data-file-state="ready" tone="running">
        <span className="truncate">Wird gelesen</span>
      </State>,
    )
    expect(tag(markup)).toContain('min-w-0')
    expect(tag(markup)).toContain('data-file-state="ready"')
    expect(tag(markup)).toContain('data-state-tone="running"')
    expect(markup).toContain('<span class="truncate">Wird gelesen</span>')
  })
})

describe('the desk draws a state one way', () => {
  it('leaves no copy of the state outside its block and the Agent Desk', () => {
    // Three copies with three looks and raw spans in four more files once drew
    // the same dot and word. The Agent Desk moves its own with its cut.
    const srcRoot = path.resolve(import.meta.dirname, '../..')
    const offenders = (readdirSync(srcRoot, { recursive: true }) as string[])
      .map((file) => file.split(path.sep).join('/'))
      .filter((file) => /\.(tsx?|css)$/.test(file) && !/\.test\.tsx?$/.test(file) && !file.includes('browser-tests/'))
      .filter((file) => !/^components\/ui\/state\.(tsx|css)$/.test(file) && !/^features\/(agent|canvas|composer)\//.test(file))
      .filter((file) => readFileSync(path.join(srcRoot, file), 'utf8').includes('inqtrix-state'))
    expect(offenders).toEqual([])
  })
})
