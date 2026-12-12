import {
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
  type PointerEvent,
  type ReactNode,
} from 'react'

import { Search } from '@/components/icons'
import { Kbd } from '@/components/ui/kbd'
import { inClosedPanel, modalOpen } from '@/components/ui/use-modal-focus-trap'
import { Window, WindowDismiss } from '@/components/ui/window'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'

import type { Marked } from './searchCore'
import { choosableRows, restingView, searchView, type SearchGroup, type SearchItem, type SearchRow } from './searchModel'
import { fill } from '@/i18n/fill'

/** How far Page Up and Page Down move the candidate until a row is drawn to
 * measure the page by. */
const PAGE_ROWS = 8

/**
 * After a row opened its thing, the keyboard goes there and not back to the
 * lens: what the frame shows takes the focus (`[data-frame-content]`,
 * AppFrame.tsx; the corner's row above it on narrow screens is not part of
 * it), unless what opened took the focus there already, or something that
 * holds the keyboard is open: a window, a dialog, or a panel of the work that
 * stays open over it (the keyboard came back into it, as after Escape). A
 * panel the choice closed, still fading out, keeps nothing. The view can be
 * focused only until the focus leaves it for anything but a window over the
 * app, so a click on its empty ground keeps focusing nothing, and a window
 * opened over it can give the focus back to it. Two frames, so that what
 * opened is drawn.
 */
export function focusWhatOpened(): void {
  window.requestAnimationFrame(() => window.requestAnimationFrame(() => {
    const content = document.querySelector<HTMLElement>('[data-frame-content]')
    const active = document.activeElement
    if (!content || modalOpen()) return
    if (active instanceof Element && content.contains(active) && !inClosedPanel(active)) return
    const letGo = (event: FocusEvent) => {
      if (event.relatedTarget instanceof Element && event.relatedTarget.closest('[data-window-layer]')) return
      content.removeAttribute('tabindex')
      content.removeEventListener('blur', letGo)
    }
    content.tabIndex = -1
    content.addEventListener('blur', letGo)
    content.focus({ preventScroll: true })
  }))
}

/** A text with its marks: what the query found stands out. */
function MarkedText({ value }: { value: Marked }) {
  const parts: ReactNode[] = []
  let at = 0
  for (const [from, to] of value.marks) {
    if (from > at) parts.push(value.text.slice(at, from))
    parts.push(<mark key={from}>{value.text.slice(from, to)}</mark>)
    at = to
  }
  if (at < value.text.length) parts.push(value.text.slice(at))
  return <>{parts}</>
}

type Choosable = Exclude<SearchRow, { kind: 'heading' }>

/**
 * The search: a window of the window family, over the app, for everything
 * one looks for or does. The field keeps the keyboard; the arrow keys move
 * the candidate, Enter opens it, Escape closes the window. Before anything is
 * typed it shows what was worked on last; a query shows the groups that hold
 * every word of it, the best first.
 */
export function SearchWindow({
  groups,
  onChoose,
  onClose,
  open,
  resting,
  returnFocusTarget,
}: {
  /** What the search finds, a group per kind of thing. */
  groups: readonly SearchGroup[]
  /** A row was chosen: the window closes and the row does what it offers. */
  onChoose: (item: SearchItem) => void
  onClose: () => void
  open: boolean
  /** What the window shows before anything is typed. */
  resting: readonly SearchGroup[]
  /** Where the focus goes when the window closes, by default where it was
   * when the window opened; a row that opens a thing moves it on from there. */
  returnFocusTarget?: HTMLElement | null
}) {
  const { t } = useLocale()
  const s = t.search
  const id = useId()
  const titleId = `${id}-title`
  const listId = `${id}-list`
  const inputRef = useRef<HTMLInputElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const pointerRef = useRef<{ x: number; y: number } | null>(null)
  const [query, setQuery] = useState('')
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(() => new Set())
  const [active, setActive] = useState(0)
  // Each opening starts afresh: an empty field and the first row.
  const [wasOpen, setWasOpen] = useState(open)
  if (open !== wasOpen) {
    setWasOpen(open)
    if (open) {
      setQuery('')
      setExpanded(new Set())
      setActive(0)
    }
  }

  // While it fades out, the window keeps what it showed: the app gathers what
  // the search finds only while it is open.
  const [held, setHeld] = useState({ groups, resting })
  if (open && (held.groups !== groups || held.resting !== resting)) setHeld({ groups, resting })
  const shownGroups = open ? groups : held.groups
  const shownResting = open ? resting : held.resting

  const typed = query.trim().length > 0
  const view = useMemo(
    () => (typed ? searchView(shownGroups, query, expanded) : restingView(shownResting)),
    [expanded, query, shownGroups, shownResting, typed],
  )
  const choosable = useMemo(() => choosableRows(view), [view])
  const current = Math.min(active, Math.max(0, choosable.length - 1))
  const optionId = (index: number) => `${listId}-${index}`

  // The candidate stays in sight when it moves or the query changes; on the
  // first row the list shows its group's heading too. What else changes in
  // the app while the window is open leaves the list where the person
  // scrolled it.
  useLayoutEffect(() => {
    const list = listRef.current
    if (!open || !list) return
    if (current === 0) {
      list.scrollTop = 0
      return
    }
    list.querySelector<HTMLElement>(`[id="${listId}-${current}"]`)?.scrollIntoView({ block: 'nearest' })
  }, [current, expanded, listId, open, query])

  const choose = (row: Choosable | undefined) => {
    if (!row) return
    if (row.kind === 'more') {
      // The rest of the group takes the place of the way to it; the
      // candidate stays where it was, on the first row that came.
      setExpanded((now) => new Set(now).add(row.group))
      return
    }
    onChoose(row.item)
  }

  // A page: as many rows as the height of the list holds, less one, so that
  // the row the candidate leaves stays in sight.
  const pageRows = () => {
    const list = listRef.current
    const row = list?.querySelector<HTMLElement>('[role="option"]')
    if (!list || !row || row.offsetHeight === 0) return PAGE_ROWS
    return Math.max(1, Math.floor(list.clientHeight / row.offsetHeight) - 1)
  }

  const onKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing) return
    const last = choosable.length - 1
    let next: number | null = null
    if (event.key === 'ArrowDown') next = current >= last ? 0 : current + 1
    else if (event.key === 'ArrowUp') next = current <= 0 ? last : current - 1
    else if (event.key === 'PageDown') next = Math.min(last, current + pageRows())
    else if (event.key === 'PageUp') next = Math.max(0, current - pageRows())
    else if (event.key === 'Enter') {
      event.preventDefault()
      choose(choosable[current])
      return
    }
    if (next === null || last < 0) return
    event.preventDefault()
    setActive(next)
  }

  // A press in the window leaves the keyboard in the field, so that the
  // arrows and Enter go on after a click on „Alle n zeigen“. In the list it
  // holds for what the list shows, not for the list's own ground, which
  // carries its scroll bar.
  const keepTheField = (event: MouseEvent) => {
    if (event.target !== inputRef.current) event.preventDefault()
  }
  const keepTheFieldInList = (event: MouseEvent) => {
    if (event.target !== event.currentTarget) event.preventDefault()
  }

  // The pointer makes a row the candidate when it moves over it, not when
  // the list scrolls beneath a pointer at rest.
  const onPointerMove = (index: number) => (event: PointerEvent) => {
    const before = pointerRef.current
    pointerRef.current = { x: event.clientX, y: event.clientY }
    if (before && before.x === event.clientX && before.y === event.clientY) return
    if (index !== current) setActive(index)
  }

  let index = -1
  const rows = view.rows.map((row) => {
    if (row.kind === 'heading') return null
    index += 1
    const at = index
    const selected = at === current
    if (row.kind === 'more') {
      return (
        <div
          aria-selected={selected}
          className="inqtrix-search-row inqtrix-search-more t-list-regular"
          data-search-more={row.group}
          id={optionId(at)}
          key={row.id}
          onClick={() => choose(row)}
          onPointerMove={onPointerMove(at)}
          role="option"
        >
          {fill(s.showAll, { count: String(row.count) })}
        </div>
      )
    }
    const Icon = row.item.icon
    return (
      <div
        aria-selected={selected}
        className="inqtrix-search-row t-list-regular"
        data-search-item={row.item.id}
        id={optionId(at)}
        key={row.id}
        onClick={() => choose(row)}
        onPointerMove={onPointerMove(at)}
        role="option"
      >
        <Icon aria-hidden className="inqtrix-search-row-icon icon-md" />
        <span className="inqtrix-search-row-text">
          <span className="inqtrix-search-row-name"><MarkedText value={row.title} /></span>
          {row.detail ? <span className="inqtrix-search-row-detail t-meta"><MarkedText value={row.detail} /></span> : null}
        </span>
        {row.item.hint ? (
          <span className="inqtrix-search-row-hint t-meta" data-whole={row.item.hintWhole ? '' : undefined}>{row.item.hint}</span>
        ) : null}
        {row.item.keys ? <Kbd aria-hidden className="shrink-0 max-sm:hidden">{row.item.keys}</Kbd> : null}
      </div>
    )
  })

  // The rows grouped under their headings, as the list of options names them.
  const grouped: Array<{ heading: Extract<SearchRow, { kind: 'heading' }>; rows: ReactNode[] }> = []
  view.rows.forEach((row, at) => {
    if (row.kind === 'heading') grouped.push({ heading: row, rows: [] })
    else grouped.at(-1)?.rows.push(rows[at])
  })

  const nothing = typed && choosable.length === 0
  return (
    <Window
      className="inqtrix-search"
      initialFocusRef={inputRef}
      labelledBy={titleId}
      onClose={onClose}
      open={open}
      returnFocusTarget={returnFocusTarget}
      size="search"
    >
      <h2 className="sr-only" id={titleId}>{s.title}</h2>
      <div className="inqtrix-search-field" onMouseDown={keepTheField}>
        <Search aria-hidden className="icon-md text-muted-foreground" />
        <input
          aria-activedescendant={choosable.length > 0 ? optionId(current) : undefined}
          aria-autocomplete="list"
          aria-controls={listId}
          aria-expanded={choosable.length > 0}
          aria-label={s.field}
          autoComplete="off"
          className="t-body"
          onChange={(event) => {
            setQuery(event.target.value)
            setExpanded(new Set())
            setActive(0)
          }}
          onKeyDown={onKeyDown}
          placeholder={s.placeholder}
          ref={inputRef}
          role="combobox"
          spellCheck={false}
          type="text"
          value={query}
        />
        <WindowDismiss label={t.common.close} onClose={onClose} />
      </div>
      <div
        aria-label={s.results}
        className="inqtrix-search-list"
        id={listId}
        onMouseDown={keepTheFieldInList}
        ref={listRef}
        role="listbox"
      >
        {grouped.map(({ heading, rows: groupRows }) => (
          <div aria-labelledby={`${listId}-${heading.group}`} data-search-group={heading.group} key={heading.id} role="group">
            <div className="inqtrix-search-heading t-caption" id={`${listId}-${heading.group}`} role="presentation">{heading.label}</div>
            {groupRows}
          </div>
        ))}
      </div>
      {nothing ? (
        <p className="inqtrix-search-empty t-list-regular" onMouseDown={keepTheField}>
          {fill(s.nothing, { query: query.trim() })}
        </p>
      ) : null}
      <p aria-live="polite" className="sr-only">
        {typed ? countLabel(view.count, s.countOne, s.count) : ''}
      </p>
    </Window>
  )
}
