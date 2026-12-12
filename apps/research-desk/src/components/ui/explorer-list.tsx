import * as React from 'react'
import { ChevronRight, LoaderCircle } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { cn } from '@/lib/utils'

/** How many items a FOLDER section shows before "show more".
 *
 * Only folders cap their list: a folder can hold hundreds of entries and
 * would push the rest of the rail out of view. An ungrouped section is the
 * rail's own list — it already has a scrollbar, and capping it there hid
 * entries the user could simply have scrolled to.
 */
export const EXPLORER_SECTION_REVEAL_STEP = 8
export const EXPLORER_DRAG_THRESHOLD_PX = 4

export function isExplorerActionTarget(target: EventTarget | null) {
  return target instanceof HTMLElement && Boolean(target.closest('[data-explorer-action]'))
}

export function isPastExplorerDragThreshold(
  startX: number,
  startY: number,
  event: PointerEvent,
) {
  return Math.hypot(event.clientX - startX, event.clientY - startY) >= EXPLORER_DRAG_THRESHOLD_PX
}

/** The icon buttons beside a list's title (sorting, a new folder): the quiet
 * icon button as the button draws it, which must not shrink beside a long title. */
export const EXPLORER_LIST_ACTION_CLASS_NAME = 'shrink-0'

/** The head of a list in the sidebar: what the list holds, and at its end
 * what one does to all of it (sorting, a new folder). Every list starts
 * with it; the list's search field follows it, then the rows. */
export function ExplorerListHead({
  actions,
  children,
  ...rest
}: Omit<React.ComponentProps<'div'>, 'className'> & {
  actions?: React.ReactNode
  children: React.ReactNode
}) {
  return (
    <div className="flex h-control-sm shrink-0 items-center px-2" data-explorer-head {...rest}>
      <p className="min-w-0 flex-1 truncate px-1 t-caption text-muted-foreground">{children}</p>
      {actions}
    </div>
  )
}

/** A group's small title within a list ("Pinned", "My documents"), with the
 * group's own actions at its end. */
export function ExplorerSectionLabel({
  actions,
  children,
  className,
}: {
  actions?: React.ReactNode
  children: React.ReactNode
  className?: string
}) {
  return (
    <div className={cn('flex min-h-6 items-center gap-1 px-1 pt-3 first:pt-0', className)}>
      <p className="min-w-0 flex-1 truncate t-caption text-muted-foreground">{children}</p>
      {actions ? (
        <div className="flex shrink-0 items-center gap-0.5" data-explorer-action>
          {actions}
        </div>
      ) : null}
    </div>
  )
}

export function ExplorerRunningIndicator({
  label,
  className,
}: {
  label: string
  className?: string
}) {
  return (
    <LoaderCircle
      aria-label={label}
      className={cn('icon-sm animate-spin text-brand', className)}
    />
  )
}

export function ExplorerRevealControls({
  onShowLess,
  onShowMore,
  showLessLabel,
  showMoreLabel,
  step = EXPLORER_SECTION_REVEAL_STEP,
  total,
  visibleCount,
}: {
  onShowLess: () => void
  onShowMore: () => void
  showLessLabel: string
  showMoreLabel: string
  step?: number
  total: number
  visibleCount: number
}) {
  if (total <= step) return null
  const canShowMore = visibleCount < total
  const canShowLess = visibleCount > step

  return (
    <div className="inqtrix-explorer-reveal flex min-h-7 items-center gap-4 px-1.5 pl-11">
      {canShowMore && (
        <button
          className="text-xs text-muted-foreground transition-colors hover:text-foreground inqtrix-focus-inset"
          onMouseDown={(event) => event.preventDefault()}
          onClick={onShowMore}
          type="button"
        >
          {showMoreLabel}
        </button>
      )}
      {canShowLess && (
        <button
          className="text-xs text-muted-foreground transition-colors hover:text-foreground inqtrix-focus-inset"
          onMouseDown={(event) => event.preventDefault()}
          onClick={onShowLess}
          type="button"
        >
          {showLessLabel}
        </button>
      )}
    </div>
  )
}

/**
 * A list's rows stand on columns of 16 px that begin on the axis of the
 * sidebar's icons: a folder's arrow in the first column of its level, its
 * icon in the second, its name 8 px after that. Each level moves everything
 * one column on. A row starts 4 px inside the list, as the sidebar's rows do.
 */
function levelStart(level: number): React.CSSProperties {
  return { paddingInlineStart: `${0.25 + (level - 1)}rem` }
}

export function ExplorerFolderRow({
  actions,
  children,
  className,
  dragHandle,
  level = 1,
  onContextMenu,
  onPointerDown,
}: {
  actions?: React.ReactNode
  children: React.ReactNode
  className?: string
  dragHandle?: React.ReactNode
  /** How deep the folder stands: 1 at the top of the list. */
  level?: number
  /** A right click on the folder's row, for a menu at the pointer. */
  onContextMenu?: React.MouseEventHandler<HTMLDivElement>
  onPointerDown?: React.PointerEventHandler<HTMLDivElement>
}) {
  return (
    <div
      className={cn(
        'group/explorer-folder flex min-h-control-sm items-center gap-1 rounded-md pr-1 transition-colors',
        'hover:bg-accent focus-within:bg-accent',
        onPointerDown && 'cursor-grab active:cursor-grabbing',
        className,
      )}
      onContextMenu={onContextMenu}
      onPointerDown={onPointerDown}
      style={levelStart(level)}
    >
      {dragHandle}
      <div className="min-w-0 flex-1">{children}</div>
      {actions ? (
        <div
          className="flex items-center gap-0.5 opacity-0 transition-opacity group-hover/explorer-folder:opacity-100 group-focus-within/explorer-folder:opacity-100"
          data-explorer-action
        >
          {actions}
        </div>
      ) : null}
    </div>
  )
}

export function ExplorerFolderToggle({
  count,
  expanded,
  icon,
  label,
  onDoubleClick,
  onToggle,
  title,
}: {
  count?: React.ReactNode
  expanded: boolean
  icon: React.ReactNode
  label: string
  onDoubleClick?: React.MouseEventHandler<HTMLButtonElement>
  onToggle: () => void
  title: React.ReactNode
}) {
  return (
    <button
      aria-expanded={expanded}
      data-explorer-folder-toggle
      aria-label={label}
      className="flex min-h-control-sm w-full min-w-0 items-center rounded-md text-left inqtrix-focus-inset"
      onDoubleClick={onDoubleClick}
      onClick={onToggle}
      type="button"
    >
      {/* The arrow always shows and turns as the folder opens: it is what
          tells a folder from a document at a glance. */}
      <span className="grid icon-md shrink-0 place-items-center text-muted-foreground" data-explorer-arrow>
        <ChevronRight
          aria-hidden="true"
          className={cn('icon-xs [transition:rotate_var(--motion-control)]', expanded && 'rotate-90')}
        />
      </span>
      <span className="grid icon-md shrink-0 place-items-center text-muted-foreground" data-explorer-icon>{icon}</span>
      <span className="ml-2 min-w-0 truncate t-list-regular text-foreground" data-explorer-name>{title}</span>
      {count !== undefined ? (
        <span className="ml-auto shrink-0 t-hint tabular-nums text-muted-foreground">
          {count}
        </span>
      ) : null}
    </button>
  )
}

/** The leading columns of a row without an arrow: the arrow's column stays
 * empty, so the icon stands under the icons of the folders of its level and
 * the names line up. */
export function ExplorerRowIcon({ children }: { children: React.ReactNode }) {
  return (
    <span className="flex shrink-0 items-center text-muted-foreground" data-explorer-leading>
      <span aria-hidden="true" className="icon-md" />
      <span className="grid icon-md place-items-center" data-explorer-icon>{children}</span>
    </span>
  )
}

/** What stands in an open folder: its rows, along a hairline that runs
 * beneath the folder's arrow and shows how far the folder reaches. */
export function ExplorerBranch({
  children,
  className,
  level = 1,
}: {
  children: React.ReactNode
  className?: string
  /** The level of the folder whose rows these are. */
  level?: number
}) {
  return (
    <div
      className={cn('relative space-y-0.5 before:absolute before:inset-y-0 before:left-[var(--branch-line)] before:w-px before:bg-border', className)}
      data-explorer-branch
      style={{ '--branch-line': `calc(${0.25 + (level - 1) + 0.5}rem - 1px)` } as React.CSSProperties}
    >
      {children}
    </div>
  )
}

/** Rolls the nearest list that scrolls until the row stands within it.
 * Only that list moves: the page and what stands beside the list (an open
 * document, say) keep their place, as they would not with `scrollIntoView`. */
function rollIntoList(row: HTMLElement) {
  let list = row.parentElement
  while (list && !(list.scrollHeight > list.clientHeight && /auto|scroll/.test(getComputedStyle(list).overflowY))) {
    list = list.parentElement
  }
  if (!list) return
  const rowBox = row.getBoundingClientRect()
  const listBox = list.getBoundingClientRect()
  if (rowBox.top < listBox.top) list.scrollTop -= listBox.top - rowBox.top
  else if (rowBox.bottom > listBox.bottom) list.scrollTop += rowBox.bottom - listBox.bottom
}

export function ExplorerItemRow({
  active = false,
  children,
  className,
  dragging = false,
  level,
  nested = false,
  style,
  ...props
}: React.HTMLAttributes<HTMLDivElement> & {
  active?: boolean
  dragging?: boolean
  /** How deep the row stands on the list's columns; a row that states its
   * level draws its own leading columns (arrow, icon). */
  level?: number
  /** A row without an icon inside a folder: it starts under the folder's name. */
  nested?: boolean
}) {
  const rowRef = React.useRef<HTMLDivElement>(null)
  // The chosen row comes into sight, also when it was opened from elsewhere,
  // such as the search; a row in sight stays put.
  React.useEffect(() => {
    if (active && rowRef.current) rollIntoList(rowRef.current)
  }, [active])
  return (
    <div
      ref={rowRef}
      className={cn(
        'group/explorer-item relative flex min-h-control-sm min-w-0 items-center rounded-md',
        'px-1 transition-colors',
        nested && level === undefined && 'pl-11',
        props.onPointerDown && 'cursor-grab active:cursor-grabbing',
        active
          ? 'bg-accent font-medium text-foreground'
          : 'text-foreground hover:bg-accent focus-within:bg-accent',
        dragging && 'bg-accent opacity-70',
        className,
      )}
      style={level === undefined ? style : { ...levelStart(level), ...style }}
      {...props}
    >
      {children}
    </div>
  )
}

export type ExplorerHistoryAction = {
  /** Overrides `label` as the accessible name, e.g. `"Löschen: <title>"`. */
  ariaLabel?: string
  destructive?: boolean
  disabled?: boolean
  icon: React.ReactNode
  /** Tooltip text and default accessible name. */
  label: string
  onSelect: () => void
}

/** Trailing hover actions, laid out from the right edge inward: the last
 * action sits at `right-1` and each earlier one steps one icon button
 * (`--size-control-sm`) further left. A row may carry at most as many
 * actions as there are offsets — an action beyond them would lose its offset
 * and fall to the row's leading edge. */
const EXPLORER_HISTORY_ACTION_OFFSETS = [
  'right-1',
  'right-[calc(0.25rem_+_var(--size-control-sm))]',
  'right-[calc(0.25rem_+_2_*_var(--size-control-sm))]',
]

/** Where a title fades out beneath the revealed actions, by action count:
 * gone under the icons, back at full strength a short runway before them. */
const EXPLORER_HISTORY_TITLE_FADES = [1, 2, 3].map((count) => (
  `linear-gradient(to left, transparent calc(${count} * var(--size-control-sm)), black calc(${count} * var(--size-control-sm) + 1.5rem))`
))

/** The second press of a double click: `detail` counts the presses at one spot.
 * A list closes up under the pointer once its first press removed the row, so
 * that press would land on the next row. A keyboard activation reports 0. */
export function isRepeatPress(event: { detail: number }): boolean {
  return event.detail > 1
}

function ExplorerHistoryActionButton({
  action,
  offset,
}: {
  action: ExplorerHistoryAction
  offset: string | undefined
}) {
  const [tooltipEnabled, setTooltipEnabled] = React.useState(true)

  return (
    <Tooltip>
      <TooltipTrigger asChild>
        {/* pointer-events follow the visibility: while hidden, the
            actions sit UNDER the time label, and an invisible destructive
            button must not catch a touch tap aimed at the timestamp. */}
        <Button
          aria-label={action.ariaLabel ?? action.label}
          className={cn(
            'pointer-events-none absolute top-1/2 size-control-sm -translate-y-1/2 text-foreground/55 opacity-0 transition',
            'focus-visible:pointer-events-auto focus-visible:opacity-100',
            'group-hover/explorer-item:pointer-events-auto group-hover/explorer-item:opacity-100',
            offset,
            action.destructive ? 'hover:text-destructive' : 'hover:text-foreground',
          )}
          data-explorer-action
          disabled={action.disabled}
          onClick={(event) => {
            event.stopPropagation()
            if (action.destructive && isRepeatPress(event)) return
            event.currentTarget.focus({ preventScroll: true })
            // The selected action may hand interaction to a portalled modal.
            // Removing the content in the same render prevents its exit
            // animation or a pending provider delay from crossing that
            // ownership boundary. A later, deliberate interaction restores
            // the normal tooltip contract.
            setTooltipEnabled(false)
            action.onSelect()
          }}
          onFocus={() => setTooltipEnabled(true)}
          onPointerEnter={() => setTooltipEnabled(true)}
          size="icon"
          type="button"
          variant="ghost"
        >
          {action.icon}
        </Button>
      </TooltipTrigger>
      {tooltipEnabled ? <TooltipContent>{action.label}</TooltipContent> : null}
    </Tooltip>
  )
}

/**
 * History/session explorer row: two-column grid whose right-aligned relative
 * age yields to the hover actions. The actions are absolutely positioned so
 * the title never shifts when they reveal.
 */
export function ExplorerHistoryRow({
  actions = [],
  active = false,
  dragging = false,
  disabled = false,
  indicator,
  leading,
  level,
  nested = false,
  onPointerDown,
  onSelect,
  onStartRename,
  renameEditor,
  renameLabel,
  timeLabel,
  title,
}: {
  actions?: readonly ExplorerHistoryAction[]
  active?: boolean
  dragging?: boolean
  disabled?: boolean
  /** Status slot between title and age — running spinner / gate dot. */
  indicator?: React.ReactNode
  /** The row's leading columns (`ExplorerRowIcon`); they stay while the
   * title is renamed. */
  leading?: React.ReactNode
  /** How deep the row stands on the list's columns. */
  level?: number
  nested?: boolean
  onPointerDown?: React.PointerEventHandler<HTMLDivElement>
  onSelect: () => void
  onStartRename?: () => void
  /** When set, the row is in rename mode and renders this in place of the title. */
  renameEditor?: React.ReactNode
  renameLabel?: string
  timeLabel: string
  title: React.ReactNode
}) {
  const cells = (
    <>
      <span className="flex min-w-0 items-center gap-2">
        {leading}
        {renameEditor ?? (
          <span className="block min-w-0 flex-1 truncate t-list-regular text-foreground" data-explorer-name>
            {title}
          </span>
        )}
        {indicator}
      </span>
      <span className="shrink-0 t-hint tabular-nums text-muted-foreground group-hover/explorer-item:opacity-0 group-focus-within/explorer-item:opacity-0">
        {timeLabel}
      </span>
    </>
  )

  return (
    <ExplorerItemRow
      active={active}
      dragging={dragging}
      level={level}
      nested={nested}
      onPointerDown={onPointerDown}
      className={disabled ? 'opacity-70' : undefined}
    >
      {renameEditor ? (
        <div
          className="grid w-full min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 text-left"
          data-explorer-action
        >
          {cells}
        </div>
      ) : (
        <button
          aria-pressed={active}
          disabled={disabled}
          className={cn(
            'grid w-full min-w-0 grid-cols-[minmax(0,1fr)_auto] items-center gap-2 text-left inqtrix-focus-inset',
            // The revealed actions lie over the end of the title. The title
            // fades out beneath them instead of hiding behind a strip in the
            // row's colour: the row's surface is a veil, so a strip would
            // neither cover the text nor match the ground. It fades when
            // the actions show: under the pointer, and while the keyboard
            // is on one of them.
            actions.length > 0 && 'group-hover/explorer-item:[mask-image:var(--explorer-title-fade)] group-has-[[data-explorer-action]:focus-visible]/explorer-item:[mask-image:var(--explorer-title-fade)]',
          )}
          data-explorer-cells
          onClick={onSelect}
          onDoubleClick={onStartRename}
          style={actions.length > 0
            ? { '--explorer-title-fade': EXPLORER_HISTORY_TITLE_FADES[actions.length - 1] } as React.CSSProperties
            : undefined}
          title={renameLabel}
          type="button"
        >
          {cells}
        </button>
      )}
      {actions.map((action, index) => (
        <ExplorerHistoryActionButton
          action={action}
          key={index}
          offset={EXPLORER_HISTORY_ACTION_OFFSETS[actions.length - 1 - index]}
        />
      ))}
    </ExplorerItemRow>
  )
}

/** Inline rename control for `ExplorerHistoryRow`: commit on Enter/blur, cancel on Escape. */
export function ExplorerHistoryTitleInput({
  autoFocus = false,
  inputRef,
  label,
  onCancel,
  onChange,
  onCommit,
  value,
}: {
  autoFocus?: boolean
  inputRef?: React.Ref<HTMLInputElement>
  label: string
  onCancel: () => void
  onChange: (value: string) => void
  onCommit: () => void
  value: string
}) {
  return (
    <input
      aria-label={label}
      autoFocus={autoFocus}
      className="min-w-0 flex-1 rounded-sm border-0 bg-background/85 px-1.5 py-0.5 t-list-regular text-foreground inqtrix-focus-inset"
      onBlur={onCommit}
      onChange={(event) => onChange(event.target.value)}
      onKeyDown={(event) => {
        if (event.key === 'Enter') {
          event.preventDefault()
          onCommit()
        }
        if (event.key === 'Escape') {
          event.preventDefault()
          onCancel()
        }
      }}
      ref={inputRef}
      value={value}
    />
  )
}
