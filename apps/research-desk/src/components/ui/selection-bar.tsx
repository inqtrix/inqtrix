import * as React from 'react'

import { X } from '@/components/icons'
import { usePresence } from '@/components/ui/use-presence'
import { cn } from '@/lib/utils'

type SelectionBarProps = {
  /** What can be done with the selection: `SelectionBarAction`s. */
  children: React.ReactNode
  className?: string
  /** Names the button that gives the selection up. */
  clearLabel: string
  /** How much is selected, in words: "2 selected". */
  label: string
  onClear: () => void
  /** Shown while something is selected. */
  open: boolean
}

/**
 * What can be done with the rows a person has checked: a bar that rises at
 * the foot of the page it belongs to, in the middle, and leaves when nothing
 * is checked any more (`selection-bar.css`, .inqtrix-selection-bar). It says how
 * much is selected, offers the actions and, at its end, gives the selection
 * up. The page it stands in is its place: an element with
 * `inqtrix-selection-place` around the list.
 */
export function SelectionBar({ children, className, clearLabel, label, onClear, open }: SelectionBarProps) {
  const { left, present } = usePresence(open)
  // A bar on its way out says what it said last.
  const [kept, setKept] = React.useState({ children, label })
  if (open && (kept.children !== children || kept.label !== label)) setKept({ children, label })
  if (!present) return null
  const shown = open ? { children, label } : kept
  return (
    <div
      aria-label={shown.label}
      className={cn('inqtrix-selection-bar', className)}
      data-selection-bar
      data-state={open ? 'open' : 'closed'}
      inert={!open || undefined}
      onAnimationEnd={(event) => {
        if (event.target === event.currentTarget) left()
      }}
      role="toolbar"
    >
      <span className="t-list" data-selection-count>{shown.label}</span>
      {shown.children}
      <button aria-label={clearLabel} className="inqtrix-selection-action" data-selection-clear onClick={onClear} type="button">
        <X aria-hidden className="icon-sm" />
      </button>
    </div>
  )
}

/**
 * One thing to do with the selection: a sign and a word. Where the place is
 * too narrow for the words of all actions, each stands as its sign alone
 * (`features/fileLibrary/resources.css`); the word stays its name.
 */
export function SelectionBarAction({ children, className, type = 'button', ...props }: React.ComponentPropsWithoutRef<'button'>) {
  return (
    <button className={cn('inqtrix-selection-action t-list-regular', className)} type={type} {...props}>
      {React.Children.map(children, (child) => (
        typeof child === 'string' ? <span data-selection-word>{child}</span> : child
      ))}
    </button>
  )
}
