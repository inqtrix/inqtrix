import * as React from 'react'

import { Check, ChevronDown } from '@/components/icons'
import { cn } from '@/lib/utils'

/** Where a column shows: always, where the place has room, or only where it
 * is wide (data-list.css, .inqtrix-list). */
type From = 'roomy' | 'wide'

type DataListProps = Omit<React.ComponentPropsWithoutRef<'div'>, 'role'> & {
  /** The widths of the columns as a grid template, for a wide place, for one
   * with room and for a narrow one; each names the columns shown there. The
   * column of the checks is not part of it. */
  columns: { narrow: string; roomy: string; wide: string }
  /** Names the list for assistive technology. */
  label: string
  /** Rows can be checked: head and rows then begin with a `DataListCheck`,
   * shown under the pointer and on a row that is checked. */
  selectable?: boolean
  /** At least one row is checked: the checks show on all rows. */
  selecting?: boolean
}

/**
 * A list with a head row: one thing per row, the same facts in the same
 * columns (data-list.css, .inqtrix-list). A row opens its thing with its name,
 * whose button covers the whole row; a check at its start selects it without
 * opening it. The place decides which columns show: a wide place all of
 * them, one with room those not marked `from="wide"`, a narrow one only
 * those without `from`; a column marked `until="wide"` shows in a place with
 * room alone. Arrow keys go from row to row. Its parts are
 * `DataListHead` with `DataListColumn`s and `DataListBody` with
 * `DataListRow`s of `DataListCell`s, one of them a `DataListName`.
 *
 * A thing with content of its own (a file, a template) opens in a sheet
 * beside the list. A thing that is no more than a few facts and settings
 * opens in place instead: its row is `open`, and a `DataListDetail` right
 * under it holds them, so nobody leaves the list for two switches.
 */
export function DataList({ className, columns, label, selectable = false, selecting = false, style, ...props }: DataListProps) {
  const templates = {
    '--list-narrow': columns.narrow,
    '--list-roomy': columns.roomy,
    '--list-wide': columns.wide,
    ...style,
  } as React.CSSProperties
  return (
    <div
      aria-label={label}
      className={cn('inqtrix-list', className)}
      data-list
      data-selectable={selectable || undefined}
      data-selecting={selecting || undefined}
      role="table"
      style={templates}
      {...props}
    />
  )
}

/** The head row: the names of the columns. */
export function DataListHead({ children, className, ...props }: React.ComponentPropsWithoutRef<'div'>) {
  return (
    <div className="inqtrix-list-group" role="rowgroup">
      <div className={cn('inqtrix-list-head t-caption text-muted-foreground', className)} role="row" {...props}>
        {children}
      </div>
    </div>
  )
}

/** A column that gives way where the place is wide: it shows only in a place
 * with room, where one fact stands for several columns of the wide place. */
type Until = 'wide'

type DataListColumnProps = React.ComponentPropsWithoutRef<'div'> & { from?: From; until?: Until }

/** The name of a column. */
export function DataListColumn({ className, from, until, ...props }: DataListColumnProps) {
  return <div className={cn('inqtrix-list-cell', className)} data-from={from} data-until={until} role="columnheader" {...props} />
}

/** The rows. Arrow up and down, Home and End move the keyboard from the
 * name of one row to that of another. */
export function DataListBody({ className, onKeyDown, ...props }: React.ComponentPropsWithoutRef<'div'>) {
  return (
    <div
      className={cn('inqtrix-list-group', className)}
      onKeyDown={(event) => {
        onKeyDown?.(event)
        if (event.defaultPrevented) return
        const names = [...event.currentTarget.querySelectorAll<HTMLElement>('[data-list-name]')]
        const at = names.indexOf(event.target as HTMLElement)
        if (at < 0) return
        const to = event.key === 'ArrowDown'
          ? at + 1
          : event.key === 'ArrowUp'
            ? at - 1
            : event.key === 'Home'
              ? 0
              : event.key === 'End'
                ? names.length - 1
                : at
        if (to === at || to < 0 || to >= names.length) return
        event.preventDefault()
        names[to].focus()
      }}
      role="rowgroup"
      {...props}
    />
  )
}

type DataListRowProps = React.ComponentPropsWithoutRef<'div'> & {
  /** The row whose thing is open beside the list. */
  current?: boolean
  /** Quieter: the thing is on its way out. */
  muted?: boolean
  /** The row shows its `DataListDetail` under it. */
  open?: boolean
  /** How far a job on the thing has come, from 0 to 1, or `running` where
   * that is not known: a line along the row's lower edge. */
  progress?: number | 'running'
  selected?: boolean
}

/** A row: one thing and its facts. */
export function DataListRow({ className, current = false, muted = false, open = false, progress, selected = false, style, ...props }: DataListRowProps) {
  const share = typeof progress === 'number'
    ? ({ '--list-progress': String(Math.min(1, Math.max(0, progress))), ...style } as React.CSSProperties)
    : style
  return (
    <div
      aria-current={current ? 'true' : undefined}
      aria-selected={selected || undefined}
      className={cn('inqtrix-list-row', className)}
      data-list-row
      data-muted={muted || undefined}
      data-open={open || undefined}
      data-progress={progress === undefined ? undefined : progress === 'running' ? 'running' : 'known'}
      role="row"
      style={share}
      {...props}
    />
  )
}

type DataListCellProps = React.ComponentPropsWithoutRef<'div'> & { from?: From; until?: Until }

/** A fact of a row. What can be pressed in it lies above the row's own
 * button (`inqtrix-list-cell` raises buttons, links and fields). */
export function DataListCell({ className, from, until, ...props }: DataListCellProps) {
  return <div className={cn('inqtrix-list-cell', className)} data-from={from} data-until={until} role="cell" {...props} />
}

type DataListNameProps = Omit<React.ComponentPropsWithoutRef<'button'>, 'title'> & {
  /** A second line under the name, such as how the thing is called. */
  detail?: React.ReactNode
  /** What stands before the name: the tile of the thing's kind. */
  leading?: React.ReactNode
  title: React.ReactNode
  /** The row has no other fact: its name takes the row to its end, also
   * through the columns other rows of the list fill. */
  wide?: boolean
}

/**
 * The cell with a row's name. Its button opens the thing and covers the
 * whole row, so a press anywhere on the row opens it; the keyboard has one
 * stop per row.
 */
export const DataListName = React.forwardRef<HTMLButtonElement, DataListNameProps>(
  ({ className, detail, leading, title, type = 'button', wide = false, ...props }, ref) => (
    <div className="inqtrix-list-cell" data-wide={wide || undefined} role="cell">
      {leading}
      <button className={cn('inqtrix-list-name', className)} data-list-name ref={ref} type={type} {...props}>
        <span className="truncate t-list-regular text-foreground" data-list-title>{title}</span>
        {detail ? <span className="truncate t-mono text-muted-foreground" data-list-detail>{detail}</span> : null}
      </button>
    </div>
  ),
)
DataListName.displayName = 'DataListName'

type DataListCheckProps = {
  checked: boolean | 'some'
  /** Says what is checked: the row's thing, or all rows for the head's check. */
  label: string
  onChange: (event: React.MouseEvent<HTMLButtonElement>) => void
}

/** The check at the start of a row or of the head row. The event tells a
 * range (shift) from a single row. */
export function DataListCheck({ checked, label, onChange }: DataListCheckProps) {
  return (
    <div className="inqtrix-list-cell inqtrix-list-check-cell" role="cell">
      <button
        aria-checked={checked === 'some' ? 'mixed' : checked}
        aria-label={label}
        className="inqtrix-list-check"
        data-list-check
        onClick={(event) => {
          event.stopPropagation()
          onChange(event)
        }}
        role="checkbox"
        type="button"
      >
        {checked === 'some' ? <span aria-hidden className="inqtrix-list-check-some" /> : <Check aria-hidden />}
      </button>
    </div>
  )
}

/** The sign at the end of a row that opens in place: it points down and
 * turns when the row is open. */
export function DataListChevron() {
  return <ChevronDown aria-hidden className="inqtrix-list-chevron" data-list-chevron />
}

/**
 * What an open row shows right under it: the few things one reads and sets
 * about its thing. It spans the list, lies on the open row's ground and
 * starts where the row's name starts. The row's name names it
 * (`aria-controls` on the `DataListName`, `aria-expanded` beside it).
 *
 * `aligned`, it takes the list's columns instead: what it holds lays itself
 * out on them, so that the setting of a fact stands under the fact's column.
 */
export function DataListDetail({ aligned = false, className, ...props }: React.ComponentPropsWithoutRef<'div'> & { aligned?: boolean }) {
  return (
    <div className="inqtrix-list-detail-row" data-aligned={aligned || undefined} data-list-expansion role="row">
      <div className={cn('inqtrix-list-detail', className)} role="cell" {...props} />
    </div>
  )
}

type DataListFactProps = React.ComponentPropsWithoutRef<'span'> & {
  label: string
  /** The fact has a column of its own from this width of the place on, and
   * shows in the detail only below it (the counterpart of a cell's `from`). */
  until?: From
}

/** A fact in a row's detail: its name in the quiet ink, then its value. */
export function DataListFact({ children, className, label, until, ...props }: DataListFactProps) {
  return (
    <span className={cn('inqtrix-list-fact', className)} data-until={until} {...props}>
      <span className="t-meta text-muted-foreground">{label}</span>
      <span className="min-w-0 t-list-regular">{children}</span>
    </span>
  )
}
