import ts from 'typescript'

/**
 * The kinds of design value a file can state itself instead of naming a value
 * of the stylesheet or using a shared building block. Spacing on the 4 px
 * grid, widths and grid templates are layout and are not among them.
 */
export const FIXED_VALUE_KINDS = [
  'fontSize',
  'lineHeight',
  'elementSize',
  'radius',
  'shadow',
  'colour',
  'motion',
] as const

export type FixedValueKind = (typeof FIXED_VALUE_KINDS)[number]
export type FixedValueCounts = Partial<Record<FixedValueKind, number>>
/** The counts of every file that has any, by its path below the app. */
export type FixedValuesByFile = Record<string, FixedValueCounts>

/** What a file uses instead of stating the value itself. */
export const NAMED_INSTEAD: Record<FixedValueKind, string> = {
  colour: 'a colour of the theme (text-brand, bg-destructive-subtle, var(--chart-1))',
  elementSize: 'a size of the stylesheet (h-control-sm, an icon-* role) or a building block that owns the size',
  fontSize: 'a t-* text role, or a building block that owns the label',
  lineHeight: 'a t-* text role, which carries its line height',
  motion: 'a motion of the stylesheet or of the motion vocabulary (var(--motion-panel), appMotion)',
  radius: 'a radius of the theme (rounded-md, rounded-lg, rounded-xl)',
  shadow: 'a shadow the stylesheet names (shadow-card), or a new name there for a tier it lacks',
}

const LENGTH = /\d(?:px|rem|em)(?![a-z])/
const PALETTE = '(?:red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose|slate|gray|zinc|neutral|stone)'
const COLOUR_UTILITY = '(?:text|bg|border|ring|fill|stroke|from|to|via|outline|decoration|divide|placeholder|caret|accent|shadow)'
const PALETTE_COLOUR = new RegExp(`^${COLOUR_UTILITY}-(?:${PALETTE}-\\d{2,3}|white|black)(?:/\\d+)?$`)
const HEX = '#(?:[0-9a-f]{3,4}|[0-9a-f]{6}|[0-9a-f]{8})'
/** A colour written out on its own, as a style value holds it. */
const COLOUR_VALUE = new RegExp(`^(?:${HEX}$|(?:rgba?|hsla?|oklch|oklab)\\()`, 'i')
/** A colour written out inside the brackets of a utility. */
const COLOUR_IN_BRACKETS = new RegExp(`${HEX}(?![0-9a-z])|(?:rgba?|hsla?|oklch|oklab)\\(`, 'i')

/** The value in the brackets of an arbitrary utility, without the names it refers to. */
const ownValue = (utility: string) => utility.slice(utility.indexOf('[')).replace(/var\(--[a-z0-9-]+\)/g, '')

const RULES: Array<[FixedValueKind, (utility: string) => boolean]> = [
  ['colour', (utility) => PALETTE_COLOUR.test(utility) || COLOUR_VALUE.test(utility)
    || (/^[a-z-]+-\[/.test(utility) && COLOUR_IN_BRACKETS.test(ownValue(utility)))],
  ['fontSize', (utility) => /^text-(?:xs|sm|base|lg|xl|[2-9]xl)$/.test(utility) || (/^text-\[/.test(utility) && LENGTH.test(ownValue(utility)))],
  ['lineHeight', (utility) => /^leading-(?:none|tight|snug|normal|relaxed|loose|\d+(?:\.\d+)?)$/.test(utility) || (/^leading-\[/.test(utility) && /\d/.test(ownValue(utility)))],
  ['elementSize', (utility) => /^(?:h|size|min-h)-(?!0$)\d+(?:\.\d+)?$/.test(utility) || (/^(?:h|size|min-h)-\[/.test(utility) && LENGTH.test(ownValue(utility)))],
  ['radius', (utility) => /^rounded(?:-[a-z]{1,2})?-\[/.test(utility) && LENGTH.test(ownValue(utility))],
  ['shadow', (utility) => /^(?:drop-)?shadow-\[/.test(utility) && /\d/.test(ownValue(utility))],
  ['motion', (utility) => /^(?:duration|delay)-\d+$/.test(utility) || (/^(?:duration|delay|ease)-\[/.test(utility) && /\d/.test(ownValue(utility)))],
]

/**
 * Counts the fixed design values in the strings of one source file. A class
 * counts once per occurrence, whatever variants stand before it
 * (`hover:`, `md:`, `data-[state=open]:`); comments and code are not read.
 */
export function fixedValuesIn(source: string, fileName = 'file.tsx'): FixedValueCounts {
  const counts: FixedValueCounts = {}
  for (const text of stringsOf(source, fileName)) {
    for (const token of text.split(/\s+/)) {
      if (!token) continue
      const utility = withoutVariants(token)
      const kind = RULES.find(([, matches]) => matches(utility))?.[0]
      if (kind) counts[kind] = (counts[kind] ?? 0) + 1
    }
  }
  return counts
}

/** The text of every string and template part of a source file. */
function stringsOf(source: string, fileName: string): string[] {
  const file = ts.createSourceFile(
    fileName,
    source,
    ts.ScriptTarget.Latest,
    false,
    fileName.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  )
  const strings: string[] = []
  const visit = (node: ts.Node) => {
    if (ts.isStringLiteralLike(node) || ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) {
      strings.push(node.text)
    }
    ts.forEachChild(node, visit)
  }
  visit(file)
  return strings
}

/** `md:hover:!h-9` is the utility `h-9`: variants end at a colon outside brackets. */
function withoutVariants(token: string): string {
  let depth = 0
  let start = 0
  for (let index = 0; index < token.length; index += 1) {
    const char = token[index]
    if (char === '[' || char === '(') depth += 1
    else if (char === ']' || char === ')') depth -= 1
    else if (char === ':' && depth === 0) start = index + 1
  }
  return token.slice(start).replace(/^!|!$/g, '')
}

const CSS_TIME = /(?<![\w.-])(?:\d*\.)?\d+m?s(?![\w-])/g
const CSS_ZERO_TIME = /^0*\.?0+m?s$/
const CSS_COLOUR = new RegExp(`${HEX}(?![0-9a-z])|(?:rgba?|hsla?|oklch|oklab)\\(`, 'gi')

/** The value of a declaration without the names it refers to; a fallback
 * written after a name stays, since it is a value written out. */
const ownCssValue = (value: string) => value.replace(/var\(--[\w-]+\)/g, '')

/** The declarations of a stylesheet, without its comments and without the
 * custom properties it declares. */
function declarationsOf(css: string): Array<[property: string, value: string]> {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, '')
  return [...text.matchAll(/(?:^|[;{\s])([a-z][a-z-]*)\s*:\s*([^;{}]+);/g)]
    .map((match) => [match[1], ownCssValue(match[2])])
}

/** The stylesheets that own the values: they write them out, every other
 * file names them. */
export const VALUE_OWNERS = ['src/styles/tokens.css', 'src/styles/themes.css']

/**
 * Counts the fixed design values a stylesheet states itself: times and
 * curves of a motion, a radius, a shadow and every colour written out. The
 * stylesheets that own the values (`tokens.css`, `themes.css`) are not read
 * with it. Sizes and type stay with the text roles and are not counted here.
 */
export function fixedCssValuesIn(css: string): FixedValueCounts {
  const counts: FixedValueCounts = {}
  const add = (kind: FixedValueKind, amount = 1) => {
    if (amount > 0) counts[kind] = (counts[kind] ?? 0) + amount
  }
  for (const [property, value] of declarationsOf(css)) {
    add('colour', value.match(CSS_COLOUR)?.length ?? 0)
    if (/^(?:transition|animation)(?:-duration|-delay|-timing-function)?$/.test(property)) {
      const times = (value.match(CSS_TIME) ?? []).filter((time) => !CSS_ZERO_TIME.test(time))
      add('motion', times.length + (value.match(/cubic-bezier\(/g)?.length ?? 0))
    }
    if (/radius$/.test(property) && LENGTH.test(value)) add('radius')
    if ((/^(?:box|text)-shadow$/.test(property) || /drop-shadow\(/.test(value)) && /\d/.test(value)) add('shadow')
  }
  return counts
}

/** The sum of every kind over all files. */
export function totalFixedValues(files: FixedValuesByFile): FixedValueCounts {
  const totals: FixedValueCounts = {}
  for (const counts of Object.values(files)) {
    for (const kind of FIXED_VALUE_KINDS) {
      if (counts[kind]) totals[kind] = (totals[kind] ?? 0) + counts[kind]
    }
  }
  return totals
}

/** Where the files and a baseline differ, by file and kind. */
export function countChanges(
  baseline: FixedValuesByFile,
  now: FixedValuesByFile,
): Array<{ before: number; file: string; kind: FixedValueKind; now: number }> {
  return [...new Set([...Object.keys(baseline), ...Object.keys(now)])].sort().flatMap((file) => (
    FIXED_VALUE_KINDS
      .map((kind) => ({ before: baseline[file]?.[kind] ?? 0, file, kind, now: now[file]?.[kind] ?? 0 }))
      .filter((change) => change.before !== change.now)
  ))
}

/**
 * A baseline that follows the files down and never up: a count that fell is
 * taken over, a count that rose and a file the baseline does not know stay
 * as they were, and a file without fixed values leaves the baseline.
 */
export function loweredBaseline(baseline: FixedValuesByFile, now: FixedValuesByFile): FixedValuesByFile {
  const lowered: FixedValuesByFile = {}
  for (const file of Object.keys(baseline).sort()) {
    const counts: FixedValueCounts = {}
    for (const kind of FIXED_VALUE_KINDS) {
      const kept = Math.min(baseline[file][kind] ?? 0, now[file]?.[kind] ?? 0)
      if (kept > 0) counts[kind] = kept
    }
    if (Object.keys(counts).length > 0) lowered[file] = counts
  }
  return lowered
}
