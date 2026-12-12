import * as React from 'react'

import { ChevronLeft, X } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Kbd } from '@/components/ui/kbd'
import {
  clampPanelWidth,
  PanelEdge,
  readPanelWidth,
  rootFontSize,
  storePanelWidth,
} from '@/components/ui/panel-edge'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { isTopModal, modalOpen } from '@/components/ui/use-modal-focus-trap'
import { usePresence } from '@/components/ui/use-presence'
import { cn } from '@/lib/utils'

/** How narrow and how wide a sheet's edge may be pulled, in rem. */
const SHEET_MIN_REM = 22.5
const SHEET_MAX_REM = 45
/** A sheet's width until a person pulls its edge. */
const SHEET_DEFAULT_REM = 30
/** What lies beside a sheet keeps at least this width. Where sheet and
 * content do not fit side by side, the sheet takes the whole place
 * (sheet.css, .inqtrix-sheet-layout[data-fill]). */
const BESIDE_MIN_REM = 20
const WIDTH_KEY = 'inqtrix.researchDesk.sheetWidth.'

/**
 * The place a sheet opens in: what is worked on (`SheetBeside`) and, at its
 * end, the `Sheet`. It says by itself whether the two fit side by side.
 */
export const SheetLayout = React.forwardRef<HTMLDivElement, React.ComponentPropsWithoutRef<'div'>>(({ className, style, ...props }, ref) => {
  const layoutRef = React.useRef<HTMLDivElement | null>(null)
  // The place itself, for whoever draws a sheet into it from elsewhere.
  const setLayout = React.useCallback((node: HTMLDivElement | null) => {
    layoutRef.current = node
    if (typeof ref === 'function') ref(node)
    else if (ref) ref.current = node
  }, [ref])
  const share = { '--sheet-beside': `${BESIDE_MIN_REM}rem`, ...style } as React.CSSProperties
  React.useLayoutEffect(() => {
    const layout = layoutRef.current
    if (!layout) return undefined
    const measure = () => {
      const room = layout.getBoundingClientRect().width / rootFontSize()
      layout.toggleAttribute('data-fill', room < SHEET_MIN_REM + BESIDE_MIN_REM)
    }
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(layout)
    return () => observer.disconnect()
  }, [])
  return (
    <div className={cn('inqtrix-sheet-layout', className)} data-sheet-layout ref={setLayout} style={share} {...props} />
  )
})
SheetLayout.displayName = 'SheetLayout'

/** What a sheet opens beside: it makes room and stays in use. */
export function SheetBeside({ className, ...props }: React.ComponentPropsWithoutRef<'div'>) {
  return <div className={cn('inqtrix-sheet-beside', className)} {...props} />
}

type SheetProps = {
  children: React.ReactNode
  className?: string
  /** What takes the focus when the sheet opens; without it, or while it is
   * hidden, the sheet itself. */
  initialFocusRef?: React.RefObject<HTMLElement | null>
  /** The id of the element that names the sheet, a `SheetTitle`. */
  labelledBy: string
  /** Names the sheet's kind: sheets of one name share the width a person
   * gave them, kept by the browser. */
  name: string
  onClose: () => void
  open: boolean
  /** Names the sheet's edge for assistive technology. */
  resizeLabel: string
  /** What the sheet shows. When another row or card is opened in the open
   * sheet, the sheet takes the focus again and returns it to that row or
   * card when it closes. It names what was opened and so stays the same
   * while that is edited or saved. */
  subject?: string
  /** The width in rem until a person pulls the edge. */
  width?: number
}

/**
 * A sheet for the thing a person opened from a list or a gallery: it glides
 * in from the end of a `SheetLayout` and pushes what lies beside it aside,
 * which stays in use. Its edge sets its width, which the browser keeps.
 * Escape closes it, pressed in the sheet or beside it, after any menu or
 * dialog on top; closed, the focus is back on the row or card it came from.
 * Where the two do not fit side by side, the sheet takes the whole place and
 * its head shows the way back. The content carries a `SheetHead` with a
 * `SheetTitle`, a `SheetBody` and, for the main actions, a `SheetFoot`.
 */
export function Sheet({
  children,
  className,
  initialFocusRef,
  labelledBy,
  name,
  onClose,
  open,
  resizeLabel,
  subject,
  width: defaultWidth = SHEET_DEFAULT_REM,
}: SheetProps) {
  const id = React.useId()
  const panelRef = React.useRef<HTMLElement>(null)
  const openerRef = React.useRef<HTMLElement | null>(null)
  const onCloseRef = React.useRef(onClose)
  onCloseRef.current = onClose
  const { left, present } = usePresence(open)
  const widthKey = WIDTH_KEY + name
  const [width, setWidth] = React.useState<number | null>(() => readPanelWidth(widthKey, SHEET_MIN_REM, SHEET_MAX_REM))
  const [resizing, setResizing] = React.useState(false)
  // A closing sheet shows what it showed last until it has moved out.
  const [kept, setKept] = React.useState(children)
  if (open && kept !== children) setKept(children)

  React.useEffect(() => {
    if (!resizing) storePanelWidth(widthKey, width)
  }, [resizing, width, widthKey])

  // While the edge is pulled the whole place keeps the resize cursor and
  // selects no text.
  React.useLayoutEffect(() => {
    const layout = panelRef.current?.closest('[data-sheet-layout]')
    if (!resizing || !layout) return undefined
    layout.setAttribute('data-resizing', '')
    return () => layout.removeAttribute('data-resizing')
  }, [resizing])

  // Opened, or shown another subject, the sheet takes the focus and
  // remembers where it came from.
  React.useEffect(() => {
    const panel = panelRef.current
    if (!open || !panel) return
    const active = document.activeElement
    if (active instanceof HTMLElement && active !== document.body && !panel.contains(active)) {
      openerRef.current = active
    }
    const preferred = initialFocusRef?.current
    const first = preferred && preferred.offsetParent !== null ? preferred : panel
    first.focus({ preventScroll: true })
  }, [initialFocusRef, open, subject])

  // Closed, the focus returns, unless it has moved on to another part of
  // the app by then. This runs once the closing sheet is drawn, not while
  // React removes the old effect: there React puts the focus back where it
  // was before it redrew, whatever an effect did with it.
  React.useLayoutEffect(() => {
    if (open) return
    const opener = openerRef.current
    openerRef.current = null
    const active = document.activeElement
    const adrift = !active || active === document.body || Boolean(panelRef.current?.contains(active))
    if (!adrift) return
    if (opener?.isConnected) opener.focus({ preventScroll: true })
  }, [open])

  // Escape closes the sheet from within it and from beside it. A menu, a
  // dialog or a window on top is drawn outside this place and takes the key
  // itself, as does the rest of the app. A sheet in a window is the
  // innermost thing of that window: while the window lies on top, the key
  // closes the sheet wherever in the window it is pressed, and the window
  // only after it.
  React.useEffect(() => {
    if (!open) return undefined
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing) return
      const layout = panelRef.current?.closest('[data-sheet-layout]')
      if (!layout) return
      const modal = layout.closest('[aria-modal="true"]')
      if (modal && !isTopModal(modal)) return
      const target = event.target
      if (target === document.body || target === document.documentElement) {
        if (!modal && modalOpen()) return
      } else if (!(target instanceof Node) || !(modal ?? layout).contains(target)) return
      onCloseRef.current()
    }
    document.addEventListener('keydown', onKeyDown)
    return () => document.removeEventListener('keydown', onKeyDown)
  }, [open])

  if (!present) return null
  const shown = width ?? clampPanelWidth(defaultWidth, SHEET_MIN_REM, SHEET_MAX_REM)
  const state = open ? 'open' : 'closed'
  const measure = { '--sheet-w': `${shown}rem` } as React.CSSProperties
  /** No wider than what the place leaves once the content beside has its share. */
  const withinThePlace = (rem: number) => {
    const layout = panelRef.current?.closest('[data-sheet-layout]')
    if (!layout) return rem
    const room = layout.getBoundingClientRect().width / rootFontSize() - BESIDE_MIN_REM
    return Math.max(SHEET_MIN_REM, Math.min(rem, room))
  }
  return (
    <>
      <PanelEdge
        className="inqtrix-sheet-edge"
        controls={id}
        data-sheet-edge
        inert={!open || undefined}
        label={resizeLabel}
        max={SHEET_MAX_REM}
        min={SHEET_MIN_REM}
        onChange={(rem) => setWidth(withinThePlace(rem))}
        onReset={() => setWidth(null)}
        onResizing={setResizing}
        panelRef={panelRef}
        resizing={resizing}
        side="end"
        width={shown}
      />
      <div aria-hidden className="inqtrix-sheet-slot" data-state={state} style={measure} />
      <aside
        aria-labelledby={labelledBy}
        className={cn('inqtrix-sheet', className)}
        data-sheet={name}
        data-state={state}
        id={id}
        inert={!open || undefined}
        onAnimationEnd={(event) => {
          if (!open && event.target === event.currentTarget) left()
        }}
        ref={panelRef}
        style={measure}
        tabIndex={-1}
      >
        {open ? children : kept}
      </aside>
    </>
  )
}

type SheetHeadProps = React.ComponentPropsWithoutRef<'header'> & {
  /** Names the way back, shown where the sheet takes the whole place. */
  backLabel: string
  /** Names the cross, shown where the sheet lies beside the content. */
  closeLabel: string
  onClose: () => void
}

/** The first row of a sheet: its title, its actions and the way out. */
export function SheetHead({ backLabel, children, className, closeLabel, onClose, ...props }: SheetHeadProps) {
  return (
    <header className={cn('inqtrix-sheet-head', className)} {...props}>
      <Button
        aria-label={backLabel}
        className="hidden in-data-[fill]:inline-flex"
        data-sheet-back
        onClick={onClose}
        size="icon"
        type="button"
        variant="ghost"
      >
        <ChevronLeft />
      </Button>
      {children}
      <Tooltip>
        <TooltipTrigger asChild>
          <Button
            aria-label={closeLabel}
            className="in-data-[fill]:hidden"
            data-sheet-close
            onClick={onClose}
            size="icon"
            type="button"
            variant="ghost"
          >
            <X />
          </Button>
        </TooltipTrigger>
        <TooltipContent className="flex items-center gap-1.5">{closeLabel}<Kbd aria-hidden>Esc</Kbd></TooltipContent>
      </Tooltip>
    </header>
  )
}

/** The name of what a sheet shows. */
export function SheetTitle({ className, ...props }: React.ComponentProps<'h2'>) {
  return <h2 className={cn('min-w-0 flex-1 truncate t-title text-foreground', className)} {...props} />
}

/** What a sheet shows below its head; it scrolls by itself. */
export const SheetBody = React.forwardRef<HTMLDivElement, React.ComponentPropsWithoutRef<'div'>>(
  ({ className, ...props }, ref) => <div className={cn('inqtrix-sheet-body', className)} ref={ref} {...props} />,
)
SheetBody.displayName = 'SheetBody'

type SheetBandProps = Omit<React.ComponentPropsWithoutRef<'div'>, 'title'> & {
  /** The ways out, as buttons under the words. */
  actions?: React.ReactNode
  /** Names what stands against it; left out where the place above the band
   * has said it. */
  title?: string
}

/** A band in a sheet for what stands against something: its name, what
 * happened, and the ways out. */
export function SheetBand({ actions, children, className, title, ...props }: SheetBandProps) {
  return (
    <div
      className={cn('rounded-md border border-warning/25 bg-warning-subtle px-3 py-2.5', className)}
      data-sheet-band
      role="status"
      {...props}
    >
      {title ? <p className="t-label text-warning">{title}</p> : null}
      <div className={cn('flex flex-col gap-1 t-meta text-muted-foreground [overflow-wrap:anywhere]', title && 'mt-1')}>
        {children}
      </div>
      {actions ? <div className="mt-2 flex flex-wrap gap-2">{actions}</div> : null}
    </div>
  )
}

/** The last row of a sheet: what state the thing is in, and its main actions. */
export function SheetFoot({ className, ...props }: React.ComponentPropsWithoutRef<'footer'>) {
  return <footer className={cn('inqtrix-sheet-foot', className)} {...props} />
}
