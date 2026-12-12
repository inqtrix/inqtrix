import * as React from 'react'
import { flushSync } from 'react-dom'

import { Search } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { SearchField } from '@/components/ui/search-field'
import { cn } from '@/lib/utils'

/**
 * The first row of a page of the library, as high as the frame's corner
 * (page-head.css, .inqtrix-page-head): at its start the page's name, at its end
 * the search and the page's one main action. While the sidebar is hidden the
 * row makes room for the corner. On a large screen the row keeps the page's
 * width and stands in the middle with what follows it (`inqtrix-page-column`).
 */
export function PageHead({ className, ...props }: React.ComponentPropsWithoutRef<'header'>) {
  return <header className={cn('inqtrix-page-head inqtrix-frame-lead', className)} data-page-head {...props} />
}

/** The name of a page. */
export function PageTitle({ className, ...props }: React.ComponentPropsWithoutRef<'h1'>) {
  return <h1 className={cn('min-w-0 truncate t-title text-foreground', className)} {...props} />
}

/** What stands at the end of a page's head: the search, then the main action. */
export function PageHeadActions({ className, ...props }: React.ComponentPropsWithoutRef<'div'>) {
  return <div className={cn('inqtrix-page-head-actions', className)} {...props} />
}

type PageSearchProps = Pick<
  React.ComponentProps<typeof SearchField>,
  'clearLabel' | 'label' | 'onChange' | 'placeholder' | 'value'
>

/**
 * The search of a page. Where the page has room it is a field in the head.
 * In a narrow place it waits behind a lens: the lens opens the field in the
 * head's row and hands it the keyboard, and the page's name steps aside.
 * The open field closes when it is empty and loses the keyboard, or on
 * Escape, which returns to the lens; a field with a query stays.
 */
export function PageSearch({ label, value, ...field }: PageSearchProps) {
  const rootRef = React.useRef<HTMLDivElement>(null)
  const lensRef = React.useRef<HTMLButtonElement>(null)
  const [opened, setOpened] = React.useState(false)
  const searching = opened || value !== ''
  return (
    <div
      className="inqtrix-page-search"
      data-page-search
      data-searching={searching ? '' : undefined}
      onBlur={(event) => {
        if (!event.currentTarget.contains(event.relatedTarget)) setOpened(false)
      }}
      onKeyDown={(event) => {
        // The field spends Escape on its query first. In the empty field the
        // key closes it where the lens stands; elsewhere it goes on.
        if (event.key !== 'Escape' || !opened || value !== '') return
        flushSync(() => setOpened(false))
        const lens = lensRef.current
        if (!lens || lens.offsetParent === null) return
        event.stopPropagation()
        lens.focus()
      }}
      ref={rootRef}
    >
      <Button
        aria-expanded={searching}
        aria-label={label}
        className={cn('inqtrix-page-search-lens hidden', !searching && 'narrow-place:inline-flex')}
        onClick={() => {
          flushSync(() => setOpened(true))
          rootRef.current?.querySelector('input')?.focus()
        }}
        ref={lensRef}
        size="icon"
        type="button"
        variant="ghost"
      >
        <Search />
      </Button>
      <SearchField className={searching ? undefined : 'narrow-place:hidden'} label={label} value={value} {...field} />
    </div>
  )
}
