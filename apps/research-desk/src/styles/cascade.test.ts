import { describe, expect, it } from 'vitest'

import { productStylesheets } from './productSources'

/**
 * One precedence: every rule of the app stands in a layer below Tailwind's
 * classes, so a class on an element beats any building block, surface or
 * content rule. Outside a layer stand only the values, rules that set
 * nothing but custom properties, in the two files of values.
 */

/** The files of values: what they set outside a layer is a value. */
const VALUES = ['src/styles/tokens.css', 'src/styles/themes.css']
/** The layers the app's own rules take; `utilities` is Tailwind's. */
const LAYERS = ['base', 'components']

type Statement = { body: string; prelude: string }

/** The top-level statements of a stylesheet, comments and strings read past. */
function statements(text: string): Statement[] {
  const css = text.replace(/\/\*[\s\S]*?\*\//g, '')
  const out: Statement[] = []
  let start = 0
  let depth = 0
  let open = -1
  for (let at = 0; at < css.length; at += 1) {
    const char = css[at]
    if (char === '"' || char === "'") {
      at += 1
      while (at < css.length && css[at] !== char) at += css[at] === '\\' ? 2 : 1
      continue
    }
    if (char === '{') {
      if (depth === 0) open = at
      depth += 1
    } else if (char === '}') {
      depth -= 1
      if (depth === 0) {
        out.push({ body: css.slice(open + 1, at), prelude: css.slice(start, open).trim() })
        start = at + 1
      }
    } else if (char === ';' && depth === 0) {
      out.push({ body: '', prelude: css.slice(start, at).trim() })
      start = at + 1
    }
  }
  return out
}

/** Whether a block sets nothing but custom properties (and holds no rule). */
const onlyValues = (body: string) => !body.includes('{') && body.split(';')
  .map((declaration) => declaration.trim())
  .filter(Boolean)
  .every((declaration) => declaration.startsWith('--'))

/** What a stylesheet states outside any layer that is not a value. */
function outsideLayers(file: string, text: string): string[] {
  const found: string[] = []
  for (const { body, prelude } of statements(text)) {
    const name = prelude.split(/\s+/)[0]
    if (name === '@layer') {
      const layer = prelude.slice('@layer'.length).trim()
      if (!LAYERS.includes(layer)) found.push(`${file}: @layer ${layer}`)
      continue
    }
    if (name === '@keyframes' || name === '@import') continue
    if (VALUES.includes(file)) {
      if (name === '@custom-variant' || name === '@theme') continue
      if (!prelude.startsWith('@') && onlyValues(body)) continue
      if ((name === '@media' || name === '@supports') && statements(body).every((inner) => !inner.prelude.startsWith('@') && onlyValues(inner.body))) continue
    }
    found.push(`${file}: ${prelude.replace(/\s+/g, ' ').slice(0, 80)}`)
  }
  return found
}

describe('one precedence', () => {
  it('puts every rule of the app in a layer below the classes', () => {
    const found = productStylesheets()
      .filter(({ file }) => file !== 'src/styles/globals.css')
      .flatMap(({ file, text }) => outsideLayers(file, text))
    expect(found).toEqual([])
  })

  it('lets the entry file only bind the stylesheets in their order', () => {
    const globals = productStylesheets().find(({ file }) => file === 'src/styles/globals.css')
    expect(globals).toBeDefined()
    expect(statements(globals?.text ?? '').map(({ prelude }) => prelude.split(/\s+/)[0])).toEqual(
      expect.arrayContaining(['@import']),
    )
    expect(statements(globals?.text ?? '').filter(({ prelude }) => !prelude.startsWith('@import '))).toEqual([])
  })

  it('reads what stands outside a layer', () => {
    expect(outsideLayers('src/x.css', '.a { color: red; }\n@layer components { .b { color: red; } }')).toEqual(['src/x.css: .a'])
    expect(outsideLayers('src/x.css', '@media (width < 40rem) { .a { color: red; } }')).toEqual(['src/x.css: @media (width < 40rem)'])
    expect(outsideLayers('src/x.css', '@layer utilities { .a { color: red; } }')).toEqual(['src/x.css: @layer utilities'])
    expect(outsideLayers('src/x.css', '/* { */ @keyframes k { 0% { opacity: 0; } }')).toEqual([])
    expect(outsideLayers('src/styles/themes.css', '.dark { --a: 1px; }\n.dark .b { color: red; }')).toEqual(['src/styles/themes.css: .dark .b'])
    expect(outsideLayers('src/styles/tokens.css', '@media (prefers-reduced-motion: reduce) { :root { --a: 0s; } }')).toEqual([])
    expect(outsideLayers('src/x.css', '.a { content: "}"; }')).toEqual(['src/x.css: .a'])
  })
})
