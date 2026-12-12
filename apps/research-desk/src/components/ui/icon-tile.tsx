import type { ComponentPropsWithoutRef } from 'react'

import type { LucideIcon } from '@/components/icons'
import { cn } from '@/lib/utils'

type IconTileProps = ComponentPropsWithoutRef<'span'> & {
  icon: LucideIcon
  /** `sm` heads a row of a list, `md` a card, `lg` an empty page. */
  size?: 'lg' | 'md' | 'sm'
  /** `quiet` where many tiles stand in one list: the icon in the muted ink
   * on the quiet ground of a chosen row. */
  tone?: 'brand' | 'quiet'
}

/**
 * The tile that says what kind of thing a card, a row or an empty page is
 * about: its icon in the brand colour on the brand's pale ground
 * (icon-tile.css, .inqtrix-icon-tile). The name beside it says the same in
 * words, so the tile is hidden from assistive technology.
 */
export function IconTile({ className, icon: Icon, size = 'md', tone = 'brand', ...props }: IconTileProps) {
  return (
    <span aria-hidden className={cn('inqtrix-icon-tile', className)} data-icon-tile data-size={size} data-tone={tone} {...props}>
      <Icon />
    </span>
  )
}
