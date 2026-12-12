import * as React from 'react'
import { createPortal } from 'react-dom'

import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'

/** A point of the window, in its coordinates. */
export type MenuPlace = { x: number; y: number }

/** Where a menu opens for an element reached by the keyboard or by a button:
 * under its lower left corner. */
export function menuPlaceBelow(element: Element): MenuPlace {
  const box = element.getBoundingClientRect()
  return { x: box.left, y: box.bottom }
}

/**
 * The menu's anchor: a point of the window, out of the way of pointer and
 * keyboard. It stands in the body, because a panel that contains its own
 * layout would place a fixed element by the panel, not by the window.
 */
const PointAnchor = React.forwardRef<HTMLSpanElement, React.HTMLAttributes<HTMLSpanElement> & { at: MenuPlace }>(
  ({ at, ...props }, ref) => createPortal(
    <span
      {...props}
      aria-hidden="true"
      className="pointer-events-none fixed size-0"
      ref={ref}
      style={{ left: at.x, top: at.y }}
    />,
    document.body,
  ),
)
PointAnchor.displayName = 'PointAnchor'

/**
 * A menu that opens at a point instead of at a trigger: at the pointer after
 * a right click, at the row from the keyboard or from the row's own button.
 * The menu and its entries are the app's dropdown menu; only the place
 * differs. It draws nothing while `at` is null.
 */
export function PointerMenu({
  at,
  children,
  className,
  label,
  onClose,
  returnFocus,
}: {
  at: MenuPlace | null
  children: React.ReactNode
  className?: string
  /** The menu's name: what its entries act on. */
  label: string
  onClose: () => void
  /** Where the focus goes when the menu closes; the menu has no trigger of
   * its own to return to. */
  returnFocus?: () => HTMLElement | null
}) {
  if (!at) return null
  return (
    <DropdownMenu
      onOpenChange={(open) => {
        if (!open) onClose()
      }}
      open
    >
      <DropdownMenuTrigger asChild>
        <PointAnchor at={at} />
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        aria-label={label}
        className={className}
        data-pointer-menu
        onCloseAutoFocus={(event) => {
          event.preventDefault()
          returnFocus?.()?.focus()
        }}
        side="bottom"
        sideOffset={2}
      >
        {children}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
