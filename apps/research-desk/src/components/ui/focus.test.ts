import { describe, expect, it } from 'vitest'

import { productSources, productStylesheets, stylesheet } from '@/styles/productSources'

/** Fields show their focus on their own edge; the Agent Desk and the
 * editor's own surfaces keep their rings until the work on them now under
 * way is merged. */
const FIELDS = [
  'src/components/ui/input.tsx',
  'src/components/ui/textarea.tsx',
  'src/features/researchDesk/components/AuthLockScreen.tsx',
]
const AGENT_DESK = /^src\/features\/(?:agent|canvas|composer)\//
const STILL_OWN_RING = [
  'src/features/editor/EditorWorkspace.tsx',
  'src/features/editor/core/MarkdownEditorSurface.tsx',
  'src/features/editor/inspector/EditorInspector.tsx',
]

const RING = /\bfocus-visible:ring-(?!0\b|offset)/

describe('keyboard focus', () => {
  it('is drawn by the one image, not by a ring of its own', () => {
    const own = productSources()
      .filter(({ file }) => !AGENT_DESK.test(file) && !FIELDS.includes(file) && !STILL_OWN_RING.includes(file))
      .filter(({ text }) => RING.test(text))
      .map(({ file }) => file)
    expect(own).toEqual([])
  })

  it('waits only where a ring still stands', () => {
    const sources = new Map(productSources().map(({ file, text }) => [file, text]))
    for (const file of STILL_OWN_RING) expect(RING.test(sources.get(file) ?? ''), file).toBe(true)
  })

  it('names the focus values in every rule of the stylesheets', () => {
    const own = productStylesheets()
      .filter(({ file }) => !AGENT_DESK.test(file) && !/styles\/(?:tokens|accessibility)\.css$/.test(file))
      .flatMap(({ file, text }) => [...text.matchAll(/([^{}]*:focus-visible[^{}]*)\{([^{}]*)\}/g)]
        .filter((match) => !/Highlight/.test(match[2]))
        .filter((match) => /outline(?:-offset)?:\s*-?\d/.test(match[2]))
        .map((match) => `${file}: ${match[1].trim().split('\n').pop()}`))
    expect(own).toEqual([])
  })

  it('is one outline in the colour of the ring', () => {
    const css = stylesheet()
    expect(css).toMatch(/--focus-outline:\s*var\(--focus-width\) solid var\(--ring\);/)
    expect(/\.inqtrix-focus:focus-visible\s*\{([^}]*)\}/.exec(css)?.[1]).toContain('outline: var(--focus-outline);')
  })
})
