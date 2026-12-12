import * as React from 'react'

import type { LucideIcon } from '@/components/icons'
import { gridKeyHandler } from '@/components/ui/grid-keys'
import { IconTile } from '@/components/ui/icon-tile'
import { cn } from '@/lib/utils'

/**
 * Cards in a grid as wide as its place allows (card.css, .inqtrix-gallery):
 * the arrow keys walk them, and Tab stops at one of them. A gallery of wide
 * cards gives each more room. A gallery that is a group of its own names it
 * with `aria-label` and `role="group"`.
 */
export function Gallery({ className, wide = false, ...props }: React.ComponentPropsWithoutRef<'div'> & { wide?: boolean }) {
  return (
    <div
      className={cn('inqtrix-gallery', className)}
      data-gallery={wide ? 'wide' : undefined}
      onKeyDown={gridKeyHandler('[data-card]')}
      {...props}
    />
  )
}

type CardProps = React.ComponentPropsWithoutRef<'button'> & {
  /** The card whose thing is open beside the gallery. */
  selected?: boolean
}

/**
 * A card for one of a few different things (a template, a collection, a
 * report): a tile and a title, a sentence or two, a foot (card.css,
 * .inqtrix-card). The whole card is one button that opens its thing; the
 * open one carries the brand colour on its border. Its parts are `CardHead`,
 * `CardText` and `CardFoot`.
 */
export const Card = React.forwardRef<HTMLButtonElement, CardProps>(
  ({ className, selected = false, type = 'button', ...props }, ref) => (
    <button
      aria-current={selected ? 'true' : undefined}
      className={cn('inqtrix-card', className)}
      data-card
      ref={ref}
      type={type}
      {...props}
    />
  ),
)
Card.displayName = 'Card'

type CardHeadProps = {
  /** A second line under the title, such as how the thing is called. */
  detail?: React.ReactNode
  /** How the second line reads: as the name one calls the thing by (the
   * default), or as facts about it, such as when it was made. */
  detailKind?: 'facts' | 'name'
  icon: LucideIcon
  title: React.ReactNode
  /** What stands at the end of the head, such as a mark that it is shared. */
  trailing?: React.ReactNode
}

/** The head of a card: the tile of its kind, its title and what it is called by. */
export function CardHead({ detail, detailKind = 'name', icon, title, trailing }: CardHeadProps) {
  return (
    <span className="inqtrix-card-head">
      <IconTile icon={icon} />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate t-list text-foreground" data-card-title>{title}</span>
        {detail ? (
          <span className={cn('truncate text-muted-foreground', detailKind === 'facts' ? 't-meta' : 't-mono')} data-card-detail>{detail}</span>
        ) : null}
      </span>
      {trailing}
    </span>
  )
}

/** What a card says about its thing, in at most two lines. */
export function CardText({ className, ...props }: React.ComponentPropsWithoutRef<'span'>) {
  return <span className={cn('inqtrix-card-text t-meta text-muted-foreground', className)} {...props} />
}

/** The last line of a card: its kind and where it counts, and at the end its date. */
export function CardFoot({ className, ...props }: React.ComponentPropsWithoutRef<'span'>) {
  return <span className={cn('inqtrix-card-foot t-meta text-muted-foreground', className)} {...props} />
}
