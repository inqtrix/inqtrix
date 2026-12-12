import { describe, expect, it } from 'vitest'

import { stylesheet } from '@/styles/productSources'
import { styleRules } from '@/styles/stylesheetRules'
import { EASE_SETTLE, appMotion } from './transitions'

describe('appMotion vocabulary', () => {
  it('uses the fastest shared curve for a settled-region reveal', () => {
    expect(appMotion.reveal.duration).toBe(0.15)
    expect(appMotion.reveal.duration).toBeLessThan(appMotion.panel.duration)
    expect(appMotion.reveal.ease).toEqual(appMotion.panel.ease)
  })

  it('moves a panel as the stylesheet does', () => {
    // The sidebar slides by the stylesheet, the workspaces' panels by this
    // vocabulary: one motion, stated in both places.
    const root = styleRules(stylesheet())
      .filter((rule) => rule.selectors.includes(':root'))
      .flatMap((rule) => rule.declarations)
    const value = (name: string) => root.find(({ property }) => property === name)?.value
    const [, milliseconds] = value('--duration-panel')?.match(/^(\d+)ms$/) ?? []
    expect(Number(milliseconds)).toBe(appMotion.panel.duration * 1000)
    expect(value('--motion-panel')).toBe('var(--duration-panel) var(--ease-settle)')
    expect(appMotion.panel.ease).toBe(EASE_SETTLE)
  })

  it('has one curve, the same in the stylesheet and here', () => {
    const settle = styleRules(stylesheet())
      .filter((rule) => rule.selectors.includes(':root'))
      .flatMap((rule) => rule.declarations)
      .find(({ property }) => property === '--ease-settle')?.value
    const [, curve] = settle?.match(/^cubic-bezier\(([^)]+)\)$/) ?? []
    expect(curve?.split(',').map(Number)).toEqual([...EASE_SETTLE])
    for (const motion of Object.values(appMotion)) expect(motion.ease).toBe(EASE_SETTLE)
  })
})
