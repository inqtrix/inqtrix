import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'

import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { Gallery } from './card'

// The question: does one block lay out every gallery of cards, wide where
// its cards say more, a named group where its page asks for one, and is it
// the only one? (The arrow keys that walk it are a browser flow:
// buildingBlocks.spec.ts, "the arrow keys walk a gallery".)

describe('a gallery', () => {
  it('is a grid of cards, wide only where asked', () => {
    expect(renderToStaticMarkup(<Gallery data-x />)).toBe('<div class="inqtrix-gallery" data-x="true"></div>')
    expect(renderToStaticMarkup(<Gallery wide />)).toBe('<div class="inqtrix-gallery" data-gallery="wide"></div>')
  })

  it('carries the name of a group where its page gives one', () => {
    const markup = renderToStaticMarkup(<Gallery aria-label="Wissen" role="group" />)
    expect(markup).toContain('aria-label="Wissen"')
    expect(markup).toContain('role="group"')
  })
})

describe('the desk lays out a gallery one way', () => {
  it('leaves no copy of the gallery outside its block and the Agent Desk', () => {
    // Five pages once wrote the grid and its keys by hand. The sheet's layout
    // may still narrow a gallery beside an open sheet: that is a rule about a
    // gallery, not a copy of one.
    const srcRoot = path.resolve(import.meta.dirname, '../..')
    const offenders = (readdirSync(srcRoot, { recursive: true }) as string[])
      .map((file) => file.split(path.sep).join('/'))
      .filter((file) => /\.(tsx?|css)$/.test(file) && !/\.test\.tsx?$/.test(file) && !file.includes('browser-tests/'))
      .filter((file) => !/^components\/ui\/(card\.tsx|card\.css|sheet\.css)$/.test(file) && !/^features\/(agent|canvas|composer)\//.test(file))
      .filter((file) => readFileSync(path.join(srcRoot, file), 'utf8').includes('inqtrix-gallery'))
    expect(offenders).toEqual([])
  })
})
