import { describe, expect, it } from 'vitest'

import { BREAKPOINT_REM, fromWidth } from './breakpoints'
import { productSources, stylesheet } from './productSources'

const LISTED = new Set<number>(Object.values(BREAKPOINT_REM))

/** A width of the window written as a media query in a string of the code. */
const WIDTH_QUERY = /['"`]\(\s*(?:min-width|max-width|width)\s*[:<>=]/

describe('widths of the window', () => {
  it('mean the same for the prefixes of Tailwind', () => {
    const declared = Object.fromEntries(
      [...stylesheet().matchAll(/--breakpoint-(\w+):\s*([\d.]+)rem;/g)].map((match) => [match[1], Number(match[2])]),
    )
    expect(declared).toEqual({
      lg: BREAKPOINT_REM.lg,
      md: BREAKPOINT_REM.md,
      sm: BREAKPOINT_REM.sm,
      xl: BREAKPOINT_REM.xl,
    })
  })

  it('are written in every media query of the stylesheet as a listed width', () => {
    const queries = [...stylesheet().matchAll(/@media ([^{]*width[^{]*)\{/g)].map((match) => match[1].trim())
    expect(queries.length).toBeGreaterThan(0)
    const strays = queries.filter((query) => {
      const range = /^\(width (?:<|>=) ([\d.]+)rem\)$/.exec(query)
      return !range || !LISTED.has(Number(range[1]))
    })
    expect(strays).toEqual([])
  })

  it('are asked for in the code only through the list', () => {
    const own = productSources()
      .filter(({ file }) => file !== 'src/styles/breakpoints.ts')
      .filter(({ text }) => WIDTH_QUERY.test(text))
      .map(({ file }) => file)
    expect(own).toEqual([])
  })

  it('hold from the listed width on', () => {
    expect(fromWidth('lg')).toBe('(width >= 64rem)')
    expect(fromWidth('beside')).toBe('(width >= 75rem)')
  })
})
