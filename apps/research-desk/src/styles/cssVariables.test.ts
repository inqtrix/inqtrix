import { describe, expect, it } from 'vitest'

import { productSources, stylesheet } from './productSources'

/** Namespaces of the values Tailwind itself declares (its theme and the
 * variables its utilities compose); the build emits them where they are
 * used. */
const TAILWIND_NAMESPACES = [
  '--tw-',
  '--animate-',
  '--aspect-',
  '--blur-',
  '--breakpoint-',
  '--color-',
  '--container-',
  '--default-',
  '--drop-shadow-',
  '--ease-',
  '--font-',
  '--inset-shadow-',
  '--leading-',
  '--perspective-',
  '--radius-',
  '--shadow-',
  '--spacing',
  '--text-',
  '--tracking-',
]

/** Namespaces libraries set at run time: Radix on its popper content, Shiki
 * on each highlighted token. */
const LIBRARY_NAMESPACES = ['--radix-', '--shiki-']

function declaredInStylesheet(css: string): Set<string> {
  return new Set([...css.matchAll(/(--[\w-]+)\s*:/g)].map((match) => match[1]))
}

/** Custom properties the code sets: at run time (`style={{ '--x': … }}`,
 * `style.setProperty('--x', …)`) or as an arbitrary property of a class
 * (`[--x:1]`). */
function setByCode(): Set<string> {
  const names = new Set<string>()
  for (const { text } of productSources()) {
    for (const match of text.matchAll(/['"`](--[a-z][\w-]*)['"`]/g)) names.add(match[1])
    for (const match of text.matchAll(/\[(--[a-z][\w-]*):/g)) names.add(match[1])
  }
  return names
}

function usedInStylesheet(css: string): Map<string, number> {
  const used = new Map<string, number>()
  for (const match of css.matchAll(/var\(\s*(--[\w-]+)/g)) {
    used.set(match[1], (used.get(match[1]) ?? 0) + 1)
  }
  return used
}

describe('custom properties of the stylesheet', () => {
  it('names only values that something declares', () => {
    const css = stylesheet()
    const declared = declaredInStylesheet(css)
    const set = setByCode()
    const undeclared = [...usedInStylesheet(css).keys()]
      .filter((name) => !declared.has(name) && !set.has(name))
      .filter((name) => ![...TAILWIND_NAMESPACES, ...LIBRARY_NAMESPACES].some((prefix) => name.startsWith(prefix)))
      .sort()
    expect(undeclared).toEqual([])
  })
})
