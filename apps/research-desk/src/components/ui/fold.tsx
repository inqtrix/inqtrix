import type { ComponentPropsWithoutRef, ReactNode } from 'react'

import { ChevronRight } from '@/components/icons'
import { cn } from '@/lib/utils'

type FoldProps = Omit<ComponentPropsWithoutRef<'details'>, 'title'> & {
  /** What stands at the end of the fold's line, such as a count. */
  trailing?: ReactNode
  title: ReactNode
}

/**
 * A part of a long form that folds away under its name (fold.css,
 * .inqtrix-fold): the browser's own disclosure, so the name is a button for
 * pointer, keyboard and assistive technology alike. Folds stand one below
 * the other, parted by a hairline; pass `open` for those that start open.
 */
export function Fold({ children, className, title, trailing, ...props }: FoldProps) {
  return (
    <details className={cn('inqtrix-fold', className)} data-fold {...props}>
      <summary className="inqtrix-fold-head t-list text-foreground">
        <ChevronRight aria-hidden className="inqtrix-fold-mark icon-sm text-muted-foreground" />
        <span className="min-w-0 flex-1 truncate">{title}</span>
        {trailing}
      </summary>
      <div className="inqtrix-fold-body">{children}</div>
    </details>
  )
}
