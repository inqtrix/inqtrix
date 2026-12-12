import type { ComponentPropsWithoutRef, ReactNode } from 'react'

import type { LucideIcon } from '@/components/icons'
import { IconTile } from '@/components/ui/icon-tile'
import { cn } from '@/lib/utils'

/**
 * A page with nothing to show (`empty.css`): a large tile, a title, a
 * sentence and at most one action, in the middle. A page that is still
 * loading says so with the sentence alone.
 */
export function EmptyState({
  action,
  body,
  className,
  icon,
  title,
  ...props
}: Omit<ComponentPropsWithoutRef<'div'>, 'children' | 'title'> & {
  /** The one button that leads on; it stands as the block's last child. */
  action?: ReactNode
  body?: ReactNode
  icon?: LucideIcon
  title?: ReactNode
}) {
  return (
    <div className={cn('inqtrix-empty', className)} {...props}>
      {icon ? <IconTile icon={icon} size="lg" /> : null}
      {title ? <p className="t-section text-foreground">{title}</p> : null}
      {body ? <p className="t-meta text-muted-foreground">{body}</p> : null}
      {action}
    </div>
  )
}
