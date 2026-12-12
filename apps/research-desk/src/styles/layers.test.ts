import { describe, expect, it } from 'vitest'

import { productSources, productStylesheets, stylesheet } from './productSources'

const SCALE = ['--layer-raised', '--layer-corner', '--layer-view', '--layer-sidebar', '--layer-sidebar-corner', '--layer-overlay', '--layer-gate']

describe('layers over one another', () => {
  it('stand in one order', () => {
    const css = stylesheet()
    const values = SCALE.map((name) => Number(new RegExp(`${name}:\\s*(\\d+);`).exec(css)?.[1]))
    expect(values.every(Number.isFinite)).toBe(true)
    expect([...values].sort((a, b) => a - b)).toEqual(values)
    expect(new Set(values).size).toBe(values.length)
  })

  it('are named by the stylesheets wherever a layer of the app is meant', () => {
    const own = productStylesheets()
      .filter(({ file }) => file !== 'src/styles/tokens.css')
      .flatMap(({ file, text }) => [...text.matchAll(/z-index:\s*(\d+)/g)]
        .filter((match) => Number(match[1]) > 1)
        .map((match) => `${file}: ${match[1]}`))
    expect(own).toEqual([])
  })

  it('are named by the code from the view upwards', () => {
    const own = productSources()
      .filter(({ text }) => /\bz-(?:[3-9]\d|\d{3,}|\[\d+\])(?![\w-])/.test(text))
      .map(({ file }) => file)
    expect(own).toEqual([])
  })
})
