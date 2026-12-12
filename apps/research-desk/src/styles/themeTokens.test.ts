import { describe, expect, it } from 'vitest'

import { productSources, productStylesheets, stylesheet } from './productSources'
import { styleRules, type StyleRule } from './stylesheetRules'

const rules = styleRules(stylesheet())

/** A selector that stands for a whole theme: the root, alone or narrowed by
 * the dark class and the attributes for preset, contrast and tone. */
const THEME_SELECTOR = /^(?::root|html|\.dark)(?:\[[^\]]+\])*$/

const customProperties = (rule: StyleRule) => rule.declarations.filter(({ property }) => property.startsWith('--'))
const isThemeRule = (rule: StyleRule) => rule.selectors.length > 0 && rule.selectors.every((selector) => THEME_SELECTOR.test(selector))

/** What the light theme defines: every custom property of a rule that names
 * the bare root. */
const baseValues = new Map(
  rules
    .filter((rule) => rule.selectors.includes(':root'))
    .flatMap((rule) => customProperties(rule).map(({ property, value }) => [property, value] as const)),
)

/** The colour names Tailwind turns into utilities (`bg-brand`, `text-file`). */
const mappedColours = new Map(
  rules
    .filter((rule) => rule.selectors.some((selector) => selector.startsWith('@theme')))
    .flatMap((rule) => rule.declarations)
    .filter(({ property }) => property.startsWith('--color-'))
    .map(({ property, value }) => [property.slice('--color-'.length), value] as const),
)

const COLOUR_UTILITY = /(?<![\w-])(?:text|bg|border|ring|fill|stroke|outline|from|via|to|divide|decoration|placeholder|caret|accent|shadow)-([a-z]+(?:-(?:foreground|subtle))?)(?![\w-])/g
const IS_COLOUR = /^(?:oklch|oklab|rgb|hsl|color-mix)\(|^#[0-9a-f]{3,8}$/i

describe('the stylesheet reader', () => {
  it('opens grouping rules, keeps nested rules apart and leaves keyframes out', () => {
    const read = styleRules(`
      @import "x"; /* a { b: c } */
      :root, .dark[data-a="b;{"] { --one: 1px; --two: calc(1px + var(--one)); }
      @media (min-width: 1px) { @layer components { .card { color: red; &:hover { color: blue } } } }
      @keyframes spin { from { rotate: 0deg } to { rotate: 1turn } }
      @theme inline { --color-brand: var(--brand); }
    `)
    expect(read).toEqual([
      {
        selectors: [':root', '.dark[data-a="b;{"]'],
        declarations: [{ property: '--one', value: '1px' }, { property: '--two', value: 'calc(1px + var(--one))' }],
      },
      { selectors: ['.card'], declarations: [{ property: 'color', value: 'red' }] },
      { selectors: ['&:hover'], declarations: [{ property: 'color', value: 'blue' }] },
      { selectors: ['@theme inline'], declarations: [{ property: '--color-brand', value: 'var(--brand)' }] },
    ])
  })
})

describe('the named colours', () => {
  it('have a value for every name a class uses', () => {
    // `bg-destructive-subtle` draws nothing unless the theme maps the name:
    // Tailwind builds a colour utility only for a mapped colour.
    const unmapped = new Map<string, string[]>()
    for (const { file, text } of productSources()) {
      for (const [, name] of text.matchAll(COLOUR_UTILITY)) {
        const root = name.replace(/-(?:foreground|subtle)$/, '')
        if (!mappedColours.has(root) || mappedColours.has(name)) continue
        unmapped.set(name, [...new Set([...(unmapped.get(name) ?? []), file])])
      }
    }
    expect(Object.fromEntries(unmapped)).toEqual({})
  })

  it('point to a value the light theme defines', () => {
    const dangling = [...mappedColours]
      .map(([name, value]) => [name, value.match(/^var\((--[a-z0-9-]+)\)$/)?.[1]] as const)
      .filter(([, variable]) => variable === undefined || !baseValues.has(variable))
      .map(([name]) => name)
    expect(mappedColours.size).toBeGreaterThan(0)
    expect(dangling).toEqual([])
  })
})

describe('the named shadows', () => {
  it('have a value for every name a class uses', () => {
    const themeShadows = new Set(
      rules
        .filter((rule) => rule.selectors.some((selector) => selector.startsWith('@theme')))
        .flatMap((rule) => rule.declarations)
        .filter(({ property }) => property.startsWith('--shadow-'))
        .map(({ property }) => property.slice('--shadow-'.length)),
    )
    // Tailwind's own steps, and a colour for a shadow (`shadow-brand/20`).
    const builtIn = /^(?:2xs|xs|sm|md|lg|xl|2xl|none|inner|white|black|transparent|current|inherit)$/
    const unnamed = new Map<string, string[]>()
    for (const { file, text } of productSources()) {
      for (const [, name] of text.matchAll(/(?<![\w-])shadow-([a-z][a-z0-9-]*)(?![\w-])/g)) {
        if (builtIn.test(name) || mappedColours.has(name) || themeShadows.has(name)) continue
        unnamed.set(name, [...new Set([...(unnamed.get(name) ?? []), file])])
      }
    }
    expect(themeShadows.size).toBeGreaterThan(0)
    expect(Object.fromEntries(unnamed)).toEqual({})
  })
})

describe('the themes', () => {
  it('only change values the light theme defines', () => {
    // A value that exists in one theme alone is unset in every other one, and
    // whatever reads it there draws nothing.
    const onlyInAVariant = rules
      .filter((rule) => isThemeRule(rule) && !rule.selectors.includes(':root'))
      .flatMap((rule) => customProperties(rule).map(({ property }) => `${property} in ${rule.selectors.join(', ')}`))
      .filter((entry) => !baseValues.has(entry.split(' in ')[0]))
    expect(baseValues.size).toBeGreaterThan(0)
    expect(onlyInAVariant).toEqual([])
  })

  it('give every colour of the light theme a dark one', () => {
    const dark = new Set(
      rules.filter((rule) => rule.selectors.includes('.dark')).flatMap((rule) => customProperties(rule).map(({ property }) => property)),
    )
    // The chart series is one print palette for every theme, the colours of
    // the brand are the mark's in every theme, and the brand colour of each
    // preset is the one its swatch shows in every look (see the stylesheet).
    const sameInEveryTheme = /^--(?:chart-\d+|brand-(?:ink|petrol|paper|petrol-light|standard|slate|graphite|sage))$/
    const lightOnly = [...baseValues]
      .filter(([property, value]) => IS_COLOUR.test(value) && !sameInEveryTheme.test(property) && !dark.has(property))
      .map(([property]) => property)
    expect(dark.size).toBeGreaterThan(0)
    expect(lightOnly).toEqual([])
  })

  it('set in the dark whatever a light color theme sets', () => {
    // The rule of a light color theme outranks the bare `.dark` rule, so a
    // value it sets and its dark rule does not stays light in the dark.
    const setBy = (selector: string) => new Set(
      rules.filter((rule) => rule.selectors.includes(selector)).flatMap((rule) => customProperties(rule).map(({ property }) => property)),
    )
    const presets = [...new Set(rules
      .flatMap((rule) => rule.selectors)
      .map((selector) => /^:root\[data-theme-preset="([a-z]+)"\]$/.exec(selector)?.[1])
      .filter((preset): preset is string => preset !== undefined))]
    const lightInTheDark = presets.flatMap((preset) => {
      const dark = setBy(`.dark[data-theme-preset="${preset}"]`)
      return [...setBy(`:root[data-theme-preset="${preset}"]`)]
        .filter((property) => !dark.has(property))
        .map((property) => `${preset}: ${property}`)
    })
    expect(presets.length).toBeGreaterThan(0)
    expect(lightInTheDark).toEqual([])
  })

  it('show a preset in its swatch by the colour the preset itself takes, named once', () => {
    const presets = ['petrol', 'standard', 'slate', 'graphite', 'sage']
    const declared = (selector: string, property: string) => rules
      .filter((rule) => rule.selectors.includes(selector))
      .flatMap((rule) => rule.declarations)
      .filter((declaration) => declaration.property === property)
      .map(({ value }) => value)
    const seen = presets.map((preset) => ({
      preset,
      // Standard is the bare root's look; every other preset has its own rule.
      takes: declared(preset === 'standard' ? ':root' : `:root[data-theme-preset="${preset}"]`, '--brand'),
      swatch: declared(`.inqtrix-theme-swatch[data-theme-preset="${preset}"]`, 'background'),
    }))
    expect(seen).toEqual(presets.map((preset) => ({
      preset,
      swatch: [`var(--brand-${preset})`],
      takes: [`var(--brand-${preset})`],
    })))
  })

  it('write the colours of the brand once, beside the tokens', () => {
    const brand = /#(?:132536|08686d|f4f1ea|71c8cd)\b/i
    const elsewhere = [...productStylesheets(), ...productSources()]
      .filter(({ file }) => file !== 'src/styles/tokens.css')
      .filter(({ text }) => brand.test(text))
      .map(({ file }) => file)
    expect(elsewhere).toEqual([])
  })
})
