import type { ComponentPropsWithoutRef } from 'react'

import { cn } from '@/lib/utils'

/**
 * What waits at an entry, as a count (from ten on "9+"); the name of the
 * entry says the number in words (count-badge.css, .inqtrix-count).
 */
export function CountBadge({ className, count, ...props }: ComponentPropsWithoutRef<'span'> & { count: number }) {
  return (
    <span aria-hidden className={cn('inqtrix-count', className)} {...props}>
      {count > 9 ? '9+' : count}
    </span>
  )
}
