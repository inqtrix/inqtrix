import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'

import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { Search } from '@/components/icons'

import { EmptyState } from './empty-state'

// The question: does one block draw every page with nothing to show, its
// parts in one order with the action as its last child (where the style
// gives it its room), and is it the only one?

describe('an empty page', () => {
  it('shows a tile, a title, a sentence and its one action, in that order', () => {
    const markup = renderToStaticMarkup(
      <EmptyState action={<button type="button">Filter zurücksetzen</button>} body="Kein Eintrag passt." data-x icon={Search} title="Nichts gefunden" />,
    )
    expect(markup).toMatch(/^<div class="inqtrix-empty" data-x="true">/)
    const tile = markup.indexOf('<span')
    const title = markup.indexOf('<p class="t-section text-foreground">Nichts gefunden</p>')
    const body = markup.indexOf('<p class="t-meta text-muted-foreground">Kein Eintrag passt.</p>')
    const action = markup.indexOf('<button type="button">Filter zurücksetzen</button>')
    expect([tile, title, body, action].every((at) => at > 0)).toBe(true)
    expect(tile).toBeLessThan(title)
    expect(title).toBeLessThan(body)
    expect(body).toBeLessThan(action)
    expect(markup.endsWith('<button type="button">Filter zurücksetzen</button></div>')).toBe(true)
  })

  it('says it is loading with the sentence alone', () => {
    expect(renderToStaticMarkup(<EmptyState body="Wird geladen …" />))
      .toBe('<div class="inqtrix-empty"><p class="t-meta text-muted-foreground">Wird geladen …</p></div>')
  })
})

describe('the desk draws an empty page one way', () => {
  it('leaves no copy of the empty page outside its block and the Agent Desk', () => {
    // Nine pages once wrote the same tile, title, sentence and action by hand.
    const srcRoot = path.resolve(import.meta.dirname, '../..')
    const offenders = (readdirSync(srcRoot, { recursive: true }) as string[])
      .map((file) => file.split(path.sep).join('/'))
      .filter((file) => /\.(tsx?|css)$/.test(file) && !/\.test\.tsx?$/.test(file) && !file.includes('browser-tests/'))
      .filter((file) => !/^components\/ui\/(empty-state\.tsx|empty\.css)$/.test(file) && !/^features\/(agent|canvas|composer)\//.test(file))
      .filter((file) => readFileSync(path.join(srcRoot, file), 'utf8').includes('inqtrix-empty'))
    expect(offenders).toEqual([])
  })
})
