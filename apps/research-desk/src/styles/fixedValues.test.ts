import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import {
  FIXED_VALUE_KINDS,
  NAMED_INSTEAD,
  VALUE_OWNERS,
  countChanges,
  fixedCssValuesIn,
  fixedValuesIn,
  loweredBaseline,
  totalFixedValues,
  type FixedValueCounts,
  type FixedValueKind,
  type FixedValuesByFile,
} from './fixedValues'
import { productSources, productStylesheets } from './productSources'

// The question: does a file state a design value itself that the stylesheet
// or a shared building block owns? The count of such values per file may only
// fall. `fixedValues.baseline.json` holds the count of every file that has any.
//
//   INQTRIX_FIXED_VALUES=lower   npx vitest run src/styles/fixedValues.test.ts
//     lowers the baseline to what the files hold now; a count that rose stays red.
//   INQTRIX_FIXED_VALUES=accept  npx vitest run src/styles/fixedValues.test.ts
//     takes over the counts as they are, risen ones included: only for code
//     that came in from another branch, and the diff of the baseline says where.

type Baseline = { totals: FixedValueCounts; files: FixedValuesByFile }

const baselineFile = path.resolve(import.meta.dirname, 'fixedValues.baseline.json')

function measure(): FixedValuesByFile {
  return Object.fromEntries([
    ...productSources().map(({ file, text }) => [file, fixedValuesIn(text, file)] as const),
    ...productStylesheets()
      .filter(({ file }) => !VALUE_OWNERS.includes(file))
      .map(({ file, text }) => [file, fixedCssValuesIn(text)] as const),
  ].filter(([, counts]) => Object.keys(counts).length > 0))
}

/** One order for every write, so a diff of the baseline shows counts only. */
function ordered(counts: FixedValueCounts): FixedValueCounts {
  return Object.fromEntries(FIXED_VALUE_KINDS.filter((kind) => counts[kind]).map((kind) => [kind, counts[kind]]))
}

function readBaseline(): Baseline {
  return existsSync(baselineFile) ? JSON.parse(readFileSync(baselineFile, 'utf8')) as Baseline : { files: {}, totals: {} }
}

function writeBaseline(files: FixedValuesByFile) {
  const sorted = Object.fromEntries(Object.keys(files).sort().map((file) => [file, ordered(files[file])]))
  writeFileSync(baselineFile, `${JSON.stringify({ totals: ordered(totalFixedValues(sorted)), files: sorted }, null, 2)}\n`)
}

const current = measure()
if (process.env.INQTRIX_FIXED_VALUES === 'accept') writeBaseline(current)
if (process.env.INQTRIX_FIXED_VALUES === 'lower') writeBaseline(loweredBaseline(readBaseline().files, current))
const baseline = readBaseline()
const changes = countChanges(baseline.files, current)

const count = (source: string, fileName?: string) => fixedValuesIn(source, fileName)

describe('a fixed value', () => {
  it('is counted by its kind', () => {
    expect(count(`<p className="text-sm leading-6 h-9 rounded-[6px] shadow-[0_1px_2px_var(--shadow-hairline)] bg-red-500 duration-200" />`))
      .toEqual({ colour: 1, elementSize: 1, fontSize: 1, lineHeight: 1, motion: 1, radius: 1, shadow: 1 } satisfies Record<FixedValueKind, number>)
  })

  it('is a font size or a line height outside a text role', () => {
    expect(count(`cn('text-xs text-base text-2xl text-[13px] text-[0.8125rem]', 'leading-tight leading-[1.45] leading-5')`))
      .toEqual({ fontSize: 5, lineHeight: 3 })
  })

  it('is the height or the square size of an element in grid steps or in a length', () => {
    expect(count(`const row = 'h-8 min-h-9 size-7 h-0.5 h-[26px] min-h-[4.5rem] size-[1.125rem] h-[calc(100svh-4rem)]'`, 'row.ts'))
      .toEqual({ elementSize: 8 })
  })

  it('is a radius, a shadow or a motion written out', () => {
    expect(count(`'rounded-[4px] rounded-t-[0.22rem] shadow-[inset_2px_0_0_var(--brand)] drop-shadow-[0_1px_1px_var(--shadow-soft)] duration-150 delay-75 duration-[260ms] ease-[cubic-bezier(0.22,1,0.36,1)]'`, 'x.ts'))
      .toEqual({ motion: 4, radius: 2, shadow: 2 })
  })

  it('is a colour of the palette or a colour written out', () => {
    expect(count(`
      const classes = 'bg-white text-black/80 border-slate-200 bg-[#fff] text-[oklch(0.5_0.1_20)] shadow-[0_1px_1px_#000]'
      const style = { color: '#1b9e77', outline: '1px solid #0af', background: 'rgb(0 0 0 / 10%)' }
    `, 'x.ts')).toEqual({ colour: 9 })
  })

  it('is counted behind every variant, once per occurrence', () => {
    expect(count(`<i className={cn('md:hover:h-9 data-[state=open]:text-xs [&_svg]:size-4 !leading-tight h-9', open && 'h-9')} />`))
      .toEqual({ elementSize: 4, fontSize: 1, lineHeight: 1 })
  })

  it('is counted in every part of a template', () => {
    expect(count('const c = `h-9 ${tone} text-sm ${more} duration-200`', 'x.ts')).toEqual({ elementSize: 1, fontSize: 1, motion: 1 })
  })
})

describe('what is no fixed value', () => {
  it('is a value the stylesheet names', () => {
    expect(count(`'t-body icon-md h-[var(--size-control-sm)] size-[var(--size-control-sm)] rounded-md shadow-lg shadow-[var(--shadow-card)] bg-brand text-destructive-foreground bg-[color-mix(in_oklab,var(--brand)_24%,transparent)] duration-[var(--motion)] leading-[var(--leading)] text-[var(--size)] text-[color:var(--ink)]'`, 'x.ts'))
      .toEqual({})
    // A digit or a unit in the name of a value is no value written out.
    expect(count(`'h-[var(--row-2rem)] rounded-[var(--radius-4px)] leading-[var(--leading-2)] shadow-[var(--shadow-2)] duration-[var(--motion-150)] text-[var(--text-13px)]'`, 'x.ts'))
      .toEqual({})
  })

  it('is spacing on the grid, a width, a grid template or a layer', () => {
    expect(count(`'p-4 gap-2 -mt-1 w-64 max-w-4xl w-[78%] min-w-[560px] grid-cols-[minmax(0,1fr)_auto] z-[60] top-[calc(100%+4px)] h-[calc(100%-var(--header-h))]'`, 'x.ts'))
      .toEqual({})
  })

  it('is a size of nothing or of everything', () => {
    expect(count(`'h-0 size-0 min-h-0 h-full h-px h-auto h-screen size-full text-left text-center text-brand'`, 'x.ts'))
      .toEqual({})
  })

  it('is a class name that only stands in a comment, in code or in text', () => {
    expect(count(`
      // h-9 text-sm bg-red-500
      const h = match[1] /* size-7 */
      export const View = () => <p title="about #root and #heading">h-9 text-sm</p>
    `)).toEqual({})
  })
})

describe('a fixed value of a stylesheet', () => {
  const css = (text: string) => fixedCssValuesIn(text)

  it('is a time or a curve of a motion, a radius, a shadow or a colour written out', () => {
    expect(css(`
      .a { transition: opacity 140ms ease, color 0.12s cubic-bezier(0.22, 1, 0.36, 1); }
      .b { animation: spin 900ms linear infinite; border-radius: 0.25rem; }
      .c { box-shadow: 0 0 0 1px var(--border); color: #0af; background: oklch(0.5 0.1 20); }
      .d { filter: drop-shadow(0 1px 2px var(--shadow-soft)); }
    `)).toEqual({ colour: 2, motion: 4, radius: 1, shadow: 2 })
  })

  it('is the fallback written after a name', () => {
    expect(css('.a { transition: opacity var(--motion-fast, 120ms) ease; }')).toEqual({ motion: 1 })
  })

  it('is no value the stylesheet names, no zero and nothing in a comment', () => {
    expect(css(`
      /* transition: opacity 140ms ease; color: #fff; */
      .a { transition: opacity var(--motion-control); transition-duration: 0s; }
      .b { border-radius: var(--radius-md); box-shadow: var(--shadow-card); box-shadow: none; }
      .c { color: color-mix(in oklab, var(--brand) 35%, transparent); --local-gap: 0.75rem; }
      .d:hover { background: var(--muted); }
    `)).toEqual({})
  })
})

describe('the baseline', () => {
  const before: FixedValuesByFile = {
    'a.tsx': { fontSize: 3, shadow: 1 },
    'gone.tsx': { colour: 2 },
    'same.tsx': { motion: 1 },
  }
  const now: FixedValuesByFile = {
    'a.tsx': { elementSize: 2, fontSize: 1, shadow: 4 },
    'new.tsx': { fontSize: 1 },
    'same.tsx': { motion: 1 },
  }

  it('names every count that differs from the files', () => {
    expect(countChanges(before, now)).toEqual([
      { before: 3, file: 'a.tsx', kind: 'fontSize', now: 1 },
      { before: 0, file: 'a.tsx', kind: 'elementSize', now: 2 },
      { before: 1, file: 'a.tsx', kind: 'shadow', now: 4 },
      { before: 2, file: 'gone.tsx', kind: 'colour', now: 0 },
      { before: 0, file: 'new.tsx', kind: 'fontSize', now: 1 },
    ])
  })

  it('follows the files down and never up when it is lowered', () => {
    expect(loweredBaseline(before, now)).toEqual({
      'a.tsx': { fontSize: 1, shadow: 1 },
      'same.tsx': { motion: 1 },
    })
  })

  it('adds up every kind over all files', () => {
    expect(totalFixedValues(now)).toEqual({ elementSize: 2, fontSize: 2, motion: 1, shadow: 4 })
  })
})

describe('the files of the app', () => {
  it('gain no fixed value', () => {
    const risen = changes
      .filter((change) => change.now > change.before)
      .map((change) => `${change.file}: ${change.kind} ${change.before} -> ${change.now}. Use ${NAMED_INSTEAD[change.kind]}.`)
    expect(Object.keys(current).length).toBeGreaterThan(0)
    expect(risen).toEqual([])
  })

  it('have their baseline lowered with them', () => {
    // A baseline above the files would let a count rise again unnoticed.
    const fallen = changes
      .filter((change) => change.now < change.before)
      .map((change) => `${change.file}: ${change.kind} ${change.before} -> ${change.now}`)
    expect(fallen, 'run with INQTRIX_FIXED_VALUES=lower').toEqual([])
  })

  it('add up to the totals the baseline states', () => {
    expect(baseline.totals).toEqual(totalFixedValues(baseline.files))
  })
})
