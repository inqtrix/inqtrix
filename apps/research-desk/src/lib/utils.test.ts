import { describe, expect, it } from 'vitest'

import { stylesheet } from '@/styles/productSources'
import { cn } from './utils'

/** The names the stylesheet's theme blocks give a kind of class. */
function themeNames(kind: 'radius' | 'shadow' | 'spacing'): string[] {
  const blocks = [...stylesheet().matchAll(/@theme(?: inline)? \{([\s\S]*?)\n\}/g)].map((match) => match[1]).join('\n')
  return [...new Set([...blocks.matchAll(new RegExp(`--${kind}-([a-z][a-z-]*):`, 'g'))].map((match) => match[1]))]
}

describe('joining classes', () => {
  it('keeps the later of two heights, sizes or widths, the names of the theme included', () => {
    const names = themeNames('spacing')
    expect(names).toEqual(expect.arrayContaining(['control-sm', 'control', 'control-lg']))
    for (const name of names) {
      expect(cn(`h-${name}`, 'h-7')).toBe('h-7')
      expect(cn(`size-${name}`, 'size-6')).toBe('size-6')
      expect(cn('min-h-9', `min-h-${name}`)).toBe(`min-h-${name}`)
    }
  })

  it('keeps the later of two shadows and two radii, the names of the theme included', () => {
    for (const name of themeNames('shadow')) expect(cn(`shadow-${name}`, 'shadow-md'), name).toBe('shadow-md')
    for (const name of themeNames('radius')) expect(cn(`rounded-${name}`, 'rounded-full'), name).toBe('rounded-full')
  })
})
