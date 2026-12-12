import type { ComponentPropsWithoutRef, ReactNode } from 'react'

import type { LucideIcon } from '@/components/icons'
import { cn } from '@/lib/utils'

type NavRowProps = Omit<ComponentPropsWithoutRef<'button'>, 'children'> & {
  busy?: boolean
  /** The place that is open: it carries the surface of a chosen row and its
   * icon filled. */
  current?: boolean
  icon: LucideIcon
  label: string
  /** What stands at the end of the row, such as a count. */
  trailing?: ReactNode
  /** What the row stands for is on its way: its icon turns, and the row
   * stays in use (`busy` is for a row that is itself at work and waits). */
  working?: boolean
}

/**
 * A place to go to, as a row: the sidebar's entries and the sections of a
 * window. Its icon stands on the sidebar's icon axis, its name in the text
 * column; the open place shows as a surface, not as a colour.
 */
export function NavRow({
  busy = false,
  className,
  current = false,
  icon: Icon,
  label,
  trailing,
  working = false,
  ...props
}: NavRowProps) {
  return (
    <button
      aria-busy={busy || undefined}
      aria-current={current ? 'page' : undefined}
      className={cn(
        'flex h-control-sm w-full items-center gap-2 rounded-md px-1 text-left t-list-regular text-foreground',
        'hover:bg-accent inqtrix-focus-inset',
        current && 'bg-accent font-medium',
        className,
      )}
      disabled={busy}
      type="button"
      {...props}
    >
      <Icon
        aria-hidden
        className={cn('icon-md shrink-0 text-muted-foreground', (busy || working) && 'animate-spin')}
        weight={current ? 'fill' : undefined}
      />
      <span className="truncate">{label}</span>
      {trailing}
    </button>
  )
}
