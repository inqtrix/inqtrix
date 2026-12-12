import { CheckIcon } from '@phosphor-icons/react/dist/csr/Check'
import { DotsThreeIcon } from '@phosphor-icons/react/dist/csr/DotsThree'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import * as icons from './index'
import { Check, MoreHorizontal, PanelLeftClose, PanelRightClose, type IconWeight } from './index'

/** The path data an icon draws; it differs between the weights of a glyph. */
const drawn = (html: string) => [...html.matchAll(/ d="([^"]+)"/g)].map((match) => match[1])
const glyph = (weight: IconWeight) => drawn(renderToStaticMarkup(<CheckIcon weight={weight} />))

describe('the icons of the app', () => {
  it('draw under their own name, at 24 px, and stay out of the accessibility tree', () => {
    const entries = Object.entries(icons)
    expect(entries.length).toBeGreaterThan(0)
    for (const [name, Icon] of entries) {
      const html = renderToStaticMarkup(<Icon />)
      expect(html, name).toContain(`data-icon="${name}"`)
      expect(html, name).toContain('aria-hidden="true"')
      expect(html, name).toContain('width="24" height="24"')
      expect(drawn(html), name).not.toEqual([])
    }
  })

  it('leave an icon that carries a name to assistive technology', () => {
    const html = renderToStaticMarkup(<Check aria-label="Fertig" />)
    expect(html).toContain('aria-label="Fertig"')
    expect(html).not.toContain('aria-hidden')
  })

  it('draw at the size the caller gives', () => {
    expect(renderToStaticMarkup(<Check size={16} />)).toContain('width="16" height="16"')
  })
})

describe('the weight of an icon', () => {
  it.each([
    'icon-xs',
    'icon-sm',
    'icon-md',
    'size-3',
    'size-3.5',
    'size-4',
    'mt-0.5 size-2.5 shrink-0',
    'h-3.5 w-3.5',
    'h-2 w-2',
    'size-4.5',
    'text-success/80',
  ])('is bold in the three tiers up to 16 px (%s)', (className) => {
    expect(drawn(renderToStaticMarkup(<Check className={className} />))).toEqual(glyph('bold'))
  })

  it.each([
    'size-5',
    'h-5 w-5',
    'mx-auto size-6 text-muted-foreground',
    'size-10',
    'size-5.5',
  ])('is regular once the class states 20 px or more (%s)', (className) => {
    expect(drawn(renderToStaticMarkup(<Check className={className} />))).toEqual(glyph('regular'))
  })

  it('is bold for an icon that states no size, which a button or a menu entry draws at 16 px', () => {
    expect(drawn(renderToStaticMarkup(<Check />))).toEqual(glyph('bold'))
  })

  it('follows a size given in px: bold below 20 px, regular from there', () => {
    expect(drawn(renderToStaticMarkup(<Check size={12} />))).toEqual(glyph('bold'))
    expect(drawn(renderToStaticMarkup(<Check size={16} />))).toEqual(glyph('bold'))
    expect(drawn(renderToStaticMarkup(<Check size={19} />))).toEqual(glyph('bold'))
    expect(drawn(renderToStaticMarkup(<Check size={20} />))).toEqual(glyph('regular'))
    expect(drawn(renderToStaticMarkup(<Check className="icon-md" size={24} />))).toEqual(glyph('regular'))
  })

  it('is bold at every size for the dots, which regular leaves too faint', () => {
    const dots = (weight: IconWeight) => drawn(renderToStaticMarkup(<DotsThreeIcon weight={weight} />))
    expect(drawn(renderToStaticMarkup(<MoreHorizontal className="size-6" />))).toEqual(dots('bold'))
    expect(drawn(renderToStaticMarkup(<MoreHorizontal className="size-6" weight="regular" />))).toEqual(dots('regular'))
    expect(dots('bold')).not.toEqual(dots('regular'))
  })

  it('is the one the caller names, whatever the size', () => {
    expect(drawn(renderToStaticMarkup(<Check className="icon-xs" weight="fill" />))).toEqual(glyph('fill'))
    expect(drawn(renderToStaticMarkup(<Check className="icon-xs" weight="regular" />))).toEqual(glyph('regular'))
    expect(glyph('fill')).not.toEqual(glyph('regular'))
    expect(glyph('bold')).not.toEqual(glyph('regular'))
  })
})

describe('the panel icons', () => {
  it('face the side their panel is on', () => {
    // The flip is a class: the browser test proves it in each engine.
    const classOf = (html: string) => html.match(/ class="([^"]*)"/)?.[1] ?? ''
    expect(classOf(renderToStaticMarkup(<PanelRightClose className="icon-md" />))).toBe('-scale-x-100 icon-md')
    expect(classOf(renderToStaticMarkup(<PanelRightClose />))).toBe('-scale-x-100')
    expect(classOf(renderToStaticMarkup(<PanelLeftClose className="icon-md" />))).toBe('icon-md')
  })
})
