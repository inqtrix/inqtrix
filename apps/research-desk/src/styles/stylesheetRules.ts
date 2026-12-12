/** One rule of a stylesheet: its selectors and the declarations it holds itself. */
export type StyleRule = {
  selectors: string[]
  declarations: Array<{ property: string; value: string }>
}

type Part =
  | { kind: 'statement'; text: string }
  | { kind: 'block'; prelude: string; body: string }

const GROUPING_AT_RULES = /^@(?:media|layer|supports|container)\b/

/**
 * Every rule of a stylesheet at any depth, each with its own declarations.
 * Grouping at-rules (`@media`, `@layer`, …) are opened, `@keyframes` are left
 * out, and an `@theme` block counts as a rule named by its prelude.
 */
export function styleRules(css: string): StyleRule[] {
  return rulesOf(css.replace(/\/\*[\s\S]*?\*\//g, ''))
}

function rulesOf(text: string): StyleRule[] {
  return partsOf(text).flatMap((part) => {
    if (part.kind === 'statement' || /^@keyframes\b/.test(part.prelude)) return []
    if (GROUPING_AT_RULES.test(part.prelude)) return rulesOf(part.body)
    const own = partsOf(part.body)
    const declarations = own.flatMap((entry) => {
      const colon = entry.kind === 'statement' ? entry.text.indexOf(':') : -1
      if (entry.kind !== 'statement' || colon <= 0) return []
      return [{ property: entry.text.slice(0, colon).trim(), value: entry.text.slice(colon + 1).trim().replace(/\s+/g, ' ') }]
    })
    const nested = own.flatMap((entry) => (entry.kind === 'block' ? rulesOf(`${entry.prelude}{${entry.body}}`) : []))
    return [{ declarations, selectors: splitSelectors(part.prelude) }, ...nested]
  })
}

/** The statements and blocks of one level, in order; quotes and brackets hide
 * the characters that would otherwise end them. */
function partsOf(text: string): Part[] {
  const parts: Part[] = []
  let start = 0
  let index = 0
  while (index < text.length) {
    const char = text[index]
    if (char === '"' || char === "'") {
      index = endOfString(text, index)
    } else if (char === '(' || char === '[') {
      index = endOfGroup(text, index)
    } else if (char === ';') {
      const statement = text.slice(start, index).trim()
      if (statement) parts.push({ kind: 'statement', text: statement })
      start = index + 1
    } else if (char === '{') {
      const close = endOfGroup(text, index)
      parts.push({ kind: 'block', body: text.slice(index + 1, close), prelude: text.slice(start, index).trim() })
      index = close
      start = close + 1
    }
    index += 1
  }
  const rest = text.slice(start).trim()
  if (rest) parts.push({ kind: 'statement', text: rest })
  return parts
}

function splitSelectors(prelude: string): string[] {
  const selectors: string[] = []
  let start = 0
  for (let index = 0; index < prelude.length; index += 1) {
    const char = prelude[index]
    if (char === '"' || char === "'") index = endOfString(prelude, index)
    else if (char === '(' || char === '[') index = endOfGroup(prelude, index)
    else if (char === ',') {
      selectors.push(prelude.slice(start, index).trim())
      start = index + 1
    }
  }
  selectors.push(prelude.slice(start).trim())
  return selectors.filter(Boolean)
}

function endOfString(text: string, open: number): number {
  for (let index = open + 1; index < text.length; index += 1) {
    if (text[index] === '\\') index += 1
    else if (text[index] === text[open]) return index
  }
  throw new Error('The stylesheet has a string that never closes.')
}

const CLOSING = { '(': ')', '[': ']', '{': '}' } as const

function endOfGroup(text: string, open: number): number {
  const closing = CLOSING[text[open] as keyof typeof CLOSING]
  for (let index = open + 1; index < text.length; index += 1) {
    const char = text[index]
    if (char === '"' || char === "'") index = endOfString(text, index)
    else if (char === '(' || char === '[' || char === '{') index = endOfGroup(text, index)
    else if (char === closing) return index
  }
  throw new Error('The stylesheet has a bracket that never closes.')
}
