import * as React from 'react'
import { createPortal } from 'react-dom'

import { ChevronLeft, X } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Kbd } from '@/components/ui/kbd'
import { Sheet, SheetBeside, SheetLayout } from '@/components/ui/sheet'
import { useModalFocusTrap } from '@/components/ui/use-modal-focus-trap'
import { usePresence } from '@/components/ui/use-presence'
import { cn } from '@/lib/utils'

/** The app's mount point: what lies behind a window. Dialogs and menus a
 * window opens are drawn beside it, so they stay within reach. */
const APP_ROOT_ID = 'root'

let windowsOpen = 0

/** While a window is open the app behind it is out of reach, for the pointer,
 * the keyboard and assistive technology alike. */
function holdTheAppBehind(): () => void {
  const app = document.getElementById(APP_ROOT_ID)
  windowsOpen += 1
  if (windowsOpen === 1) app?.setAttribute('inert', '')
  return () => {
    windowsOpen -= 1
    if (windowsOpen === 0) app?.removeAttribute('inert')
  }
}

type WindowProps = {
  children: React.ReactNode
  className?: string
  /** What takes the focus when the window opens; without it, or while it is
   * hidden, the first control of the window. */
  initialFocusRef?: React.RefObject<HTMLElement | null>
  /** The id of the element that names the window, a `WindowTitle`. */
  labelledBy: string
  onClose: () => void
  open: boolean
  /** Where the focus goes when the window closes; by default the element
   * focused when it opened. Name one when that element is gone by then, such
   * as the entry of a menu. */
  returnFocusTarget?: HTMLElement | null
  /** `narrow` for what is read or set, `wide` for lists and tables beside a
   * navigation, `full` for looking at one thing as large as the screen
   * allows, such as a file, `search` for the search: smaller, near the top
   * of the screen. A window keeps the size it opened in. */
  size?: 'narrow' | 'wide' | 'full' | 'search'
}

/**
 * A window over the whole app, which stays as it is behind a blurring veil:
 * for what a person sets or looks up without leaving the work. Escape, a
 * click beside it or its cross close it, and the focus returns to where it
 * came from. A dialog or a menu opened in the window takes Escape first. It
 * opens in one of four sizes and keeps it; on phones it fills the screen
 * (window.css, .inqtrix-window). The content lays the window out itself and
 * carries a `WindowTitle` and a `WindowDismiss`.
 */
export function Window({
  children,
  className,
  initialFocusRef,
  labelledBy,
  onClose,
  open,
  returnFocusTarget,
  size = 'narrow',
}: WindowProps) {
  const panelRef = React.useRef<HTMLElement>(null)
  // A closed window fades out and then leaves the page.
  const { left, present } = usePresence(open)

  useModalFocusTrap({ initialFocusRef, onClose, open, panelRef, returnFocusTarget })
  // A layout effect, so that the app is within reach again before the focus
  // returns to it.
  React.useLayoutEffect(() => (open ? holdTheAppBehind() : undefined), [open])

  if (!present) return null
  return createPortal((
    <div
      className="inqtrix-window-layer inqtrix-veil"
      data-state={open ? 'open' : 'closed'}
      data-window-layer
      inert={!open || undefined}
      onAnimationEnd={(event) => {
        if (!open && event.target === event.currentTarget) left()
      }}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <section
        aria-labelledby={labelledBy}
        aria-modal="true"
        className={cn('inqtrix-window', className)}
        data-size={size}
        data-window
        ref={panelRef}
        role="dialog"
        tabIndex={-1}
      >
        {children}
      </section>
    </div>
  ), document.body)
}

/**
 * The parts of a window that lists places and shows the open one: a `nav` on
 * the sidebar's ground beside a `main`, each under a head of its own. On a
 * phone the two take turns; `data-pane` on the split says which one shows
 * (`list` or `section`).
 */
export function WindowSplit({ className, ...props }: React.ComponentPropsWithoutRef<'div'>) {
  return <div className={cn('inqtrix-window-split', className)} {...props} />
}

export const WindowNav = React.forwardRef<HTMLElement, React.ComponentPropsWithoutRef<'nav'>>(
  ({ className, ...props }, ref) => <nav className={cn('inqtrix-window-nav', className)} ref={ref} {...props} />,
)
WindowNav.displayName = 'WindowNav'

export function WindowMain({ className, ...props }: React.ComponentPropsWithoutRef<'div'>) {
  return <div className={cn('inqtrix-window-main', className)} {...props} />
}

/** The place in a window where a sheet opens, for the parts that draw one. */
const WindowSheetPlace = React.createContext<HTMLElement | null>(null)

/**
 * What a window's main part shows, with room for a sheet beside it: head
 * and body stand in the place a sheet opens in, as a page does on its own.
 * What the window shows draws its sheet with `WindowSheet`.
 */
export function WindowSheets({ children }: { children: React.ReactNode }) {
  const [place, setPlace] = React.useState<HTMLDivElement | null>(null)
  return (
    <SheetLayout className="inqtrix-window-sheets" ref={setPlace}>
      <SheetBeside className="flex flex-col">
        <WindowSheetPlace.Provider value={place}>{children}</WindowSheetPlace.Provider>
      </SheetBeside>
    </SheetLayout>
  )
}

/**
 * A sheet within a window, for the thing a row of a list there opens: the
 * app's sheet, drawn at the end of the window's main part. Escape closes
 * the sheet first, the window after it.
 */
export function WindowSheet(props: React.ComponentProps<typeof Sheet>) {
  const place = React.useContext(WindowSheetPlace)
  return place ? createPortal(<Sheet {...props} />, place) : null
}

/** The first row of a window or of one of its parts: the title, and at its
 * end the way out. */
export function WindowHead({ className, ...props }: React.ComponentPropsWithoutRef<'div'>) {
  return <div className={cn('inqtrix-window-head', className)} {...props} />
}

/** What a window shows below its head; it scrolls by itself. */
export const WindowBody = React.forwardRef<HTMLDivElement, React.ComponentPropsWithoutRef<'div'>>(
  ({ className, ...props }, ref) => <div className={cn('inqtrix-window-body', className)} ref={ref} {...props} />,
)
WindowBody.displayName = 'WindowBody'

/** The name of a window or of what it shows right now. */
export function WindowTitle({ className, ...props }: React.ComponentPropsWithoutRef<'h2'>) {
  return <h2 className={cn('min-w-0 truncate t-title text-foreground', className)} {...props} />
}

/**
 * The way back from what a window shows to the list it came from, at the
 * start of a `WindowHead`. It shows where the two take turns, on a phone,
 * and stands where the way back of a sheet stands that takes its whole
 * place (window.css, .inqtrix-window-back).
 */
export const WindowBack = React.forwardRef<HTMLButtonElement, { label: string; onBack: () => void }>(
  ({ label, onBack }, ref) => (
    <Button
      aria-label={label}
      className="inqtrix-window-back hidden max-sm:inline-flex"
      data-window-back
      onClick={onBack}
      ref={ref}
      size="icon"
      type="button"
      variant="ghost"
    >
      <ChevronLeft />
    </Button>
  ),
)
WindowBack.displayName = 'WindowBack'

/** The way out of a window: the key that closes it, and a cross. */
export function WindowDismiss({ label, onClose }: { label: string; onClose: () => void }) {
  return (
    <span className="flex shrink-0 items-center gap-1" data-window-dismiss>
      <Kbd aria-hidden className="max-sm:hidden">Esc</Kbd>
      <Button aria-label={label} onClick={onClose} size="icon" type="button" variant="ghost">
        <X />
      </Button>
    </span>
  )
}
