import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { productSources, stylesheet } from '@/styles/productSources'
import { Meter } from './meter'

describe('a meter', () => {
  it('shows how far a job has come by default, its share kept between none and all', () => {
    const markup = (share: number) => renderToStaticMarkup(<Meter share={share} />)
    expect(markup(0.4)).toBe('<span aria-hidden="true" class="inqtrix-meter" data-tone="progress" style="--meter-share:0.4"></span>')
    expect(markup(1.7)).toContain('--meter-share:1')
    expect(markup(-0.2)).toContain('--meter-share:0')
  })

  it('takes the band of a share of a limit and marks of its place', () => {
    expect(renderToStaticMarkup(<Meter data-build-share="" share={0.95} tone="critical" />))
      .toContain('data-tone="critical"')
    expect(renderToStaticMarkup(<Meter data-build-share="" share={0.2} />)).toContain('data-build-share=""')
  })

  it('is the one meter: no surface draws its own track and share', () => {
    const own = productSources()
      .filter(({ file }) => file !== 'src/components/ui/meter.tsx')
      .filter(({ text }) => text.includes('--meter-share') || /inqtrix-(?:share|build-line)\b/.test(text))
      .map(({ file }) => file)
    expect(own).toEqual([])
    expect(stylesheet()).not.toMatch(/\.inqtrix-(?:share|build-line)\b/)
  })

  it('is as high as its value', () => {
    const rule = /\.inqtrix-meter\s*\{([^}]*)\}/.exec(stylesheet())?.[1] ?? ''
    expect(rule).toContain('height: var(--size-meter);')
  })
})
