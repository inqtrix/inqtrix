import { describe, expect, it } from 'vitest'

import { productSources, stylesheet } from '@/styles/productSources'

const POPOVER_GROUND = /\bbg-popover\b/

describe('the surface of a menu', () => {
  it('is drawn by the block and not copied', () => {
    const copies = productSources()
      .filter(({ text }) => POPOVER_GROUND.test(text))
      .map(({ file }) => file)
    expect(copies).toEqual([])
  })

  it('has one radius and the shadow of what floats', () => {
    const rule = /\.inqtrix-menu-surface\s*\{([^}]*)\}/.exec(stylesheet())?.[1] ?? ''
    expect(rule).toContain('border-radius: var(--radius-xl);')
    expect(rule).toContain('box-shadow: var(--shadow-float);')
    expect(rule).toContain('background: var(--popover);')
  })
})
