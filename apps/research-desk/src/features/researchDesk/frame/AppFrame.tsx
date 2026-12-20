import {
  useCallback,
  useEffect,
  useImperativeHandle,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
  type Ref,
} from 'react'

import { BrandGlyph } from '@/components/BrandGlyph'
import { LoaderCircle, PanelLeftClose, PanelLeftOpen, Plus, Search, type LucideIcon } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Kbd } from '@/components/ui/kbd'
import { NavRow } from '@/components/ui/nav-row'
import { PanelEdge, readPanelWidth, rootFontSize, storePanelWidth } from '@/components/ui/panel-edge'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { modalOpen, useModalFocusTrap } from '@/components/ui/use-modal-focus-trap'
import { usePresence } from '@/components/ui/use-presence'
import type { ResourceActivity } from '@/features/fileLibrary/resourcesModel'
import type { ResearchActivityItem } from '@/features/deepResearch/researchActivity'
import { ResearchActivityRow, ResearchSidebarSection } from '@/features/deepResearch/ResearchSidebar'
import { useLocale } from '@/i18n/LocaleProvider'
import { cn } from '@/lib/utils'
import { fromWidth } from '@/styles/breakpoints'
import { useMediaQuery } from '../hooks/useMediaQuery'
import type { AppView } from '../types'
import { AccountMenu, type AccountMenuProps } from './AccountMenu'
import { ActivityRow, hasActivity } from './ActivityRow'
import { FrameSidebarContext, type FrameNewAction } from './frameSidebarSlot'
import { ModeSwitch } from './ModeSwitch'
import { LIBRARY_PLACES, type FrameMode } from './places'

const SIDEBAR_OPEN_KEY = 'inqtrix.researchDesk.sidebarOpen'
const SIDEBAR_WIDTH_KEY = 'inqtrix.researchDesk.sidebarWidth'
const SIDEBAR_ID = 'frame-sidebar'

/** How narrow and how wide the sidebar's edge may be pulled, in rem, so the
 * width follows the type size. Narrower than 14rem the switch at the end of
 * the sidebar's first row would run into the corner's search. Without a width
 * of the person's own, the sidebar keeps the frame's default (`--sidebar-w`). */
const SIDEBAR_MIN_REM = 14
const SIDEBAR_MAX_REM = 28

/** From this width of the window on the sidebar may stand beside the view.
 * In a narrower window it is hidden and opens over the view, so the view
 * keeps its room. */
const BESIDE_FROM = fromWidth('beside')
/** A pointer that can rest on a thing without pressing it. */
const CAN_POINT = '(hover: hover) and (pointer: fine)'
/** How long the pointer rests on the sidebar's button before the hidden
 * sidebar shows over the view, so that passing the button opens nothing, and
 * how long after the pointer has left it the sidebar goes again. */
const SHOW_AFTER_MS = 150
const LEAVE_AFTER_MS = 320
/** What is drawn outside the sidebar and may still belong to it: an open
 * menu or list of choices, and a dialog. */
const OPEN_CHOICES = '[role="menu"], [role="listbox"]'
const OPENED_FROM_IT = `${OPEN_CHOICES}, [role="dialog"]`

/** How the sidebar lies over the view: shown by a pointer that rests on its
 * button, for as long as the pointer stays on it, or held by a click. */
type Over = 'shown' | 'held' | null

function readSidebarOpen(): boolean {
  try {
    return window.localStorage.getItem(SIDEBAR_OPEN_KEY) !== 'false'
  } catch {
    return true
  }
}

function storeSidebarOpen(open: boolean) {
  try {
    window.localStorage.setItem(SIDEBAR_OPEN_KEY, String(open))
  } catch {
    // Private windows may refuse storage; the sidebar then opens by default.
  }
}

/** The width the person last gave the sidebar, or null for the default. */
function readSidebarWidth(): number | null {
  return readPanelWidth(SIDEBAR_WIDTH_KEY, SIDEBAR_MIN_REM, SIDEBAR_MAX_REM)
}

/** The account and its menu, which holds the settings, the administration
 * and the library's places; the frame knows which place is open. Settings and
 * administration open as windows, from the menu or after a sign-out that
 * failed: the frame names the control the focus returns to when a window
 * closes. */
export type FrameAccount = Omit<AccountMenuProps, 'onLogout' | 'onOpenAdmin' | 'onOpenSettings' | 'onOpenQuota' | 'places'> & {
  onLogout: (returnFocusTo: HTMLElement | null) => void
  /** Left out for whoever does not administer. */
  onOpenAdmin?: (returnFocusTo: HTMLElement | null) => void
  onOpenSettings: (returnFocusTo: HTMLElement | null, section?: 'general') => void
}

/** A working surface's list as the shell draws it in the sidebar, on every
 * page and in the phone's drawer; `leave` closes the drawer after a choice. */
export type FrameList = (leave: () => void) => ReactNode

type AppFrameProps = {
  account: FrameAccount
  /** What goes on among the resources; the sidebar says so above the account
   * while there is something to say. */
  activity?: ResourceActivity
  activeView: AppView
  children: ReactNode
  isDesktop: boolean
  /** The working surfaces' lists; the sidebar shows the one of the surface
   * last opened. A surface without one here draws its list itself, through
   * FrameSidebarContext, while it is open. */
  lists: Partial<Record<FrameMode, FrameList>>
  /** A band above the workspace, such as a failed project action. */
  notice?: ReactNode
  /** The corner's lens opens the search window; the focus returns to the
   * control named when the window closes. */
  onSearch: (returnFocusTo: HTMLElement | null) => void
  onViewChange: (view: AppView) => void
  /** The researches that run or finished unseen: above the sessions in the
   * Agent Desk, in the activity in the Editor; a click opens one. */
  research?: { items: readonly ResearchActivityItem[]; onOpen: (id: string) => void }
  /** The key that opens the search too, for the lens's hint. */
  searchShortcut: { keys: string; label: string }
  /** Handed what the shell may do in the frame (`FrameControls`). */
  controls?: Ref<FrameControls>
}

/** What the shell may do in the frame from outside it, as the search does. */
export type FrameControls = {
  /** Makes way for a window the shell opens by a key: the drawer and a
   * sidebar over the view close, as they do for the lens. Returns the button
   * that opens them where the focus was in them, for the focus to come back
   * to; otherwise null, and the focus comes back to where it was. */
  makeWayForWindow: () => HTMLElement | null
  /** "+ New" of a working surface, as its row in the sidebar runs it. */
  runNew: (mode: FrameMode) => void
  /** Shows or hides the sidebar, as its button does; on a phone the drawer. */
  toggleSidebar: () => void
}

/**
 * The app's frame: a sidebar beside the view. A corner with the mark, the
 * sidebar's toggle and the lens of the search lies above both and never
 * moves. The sidebar holds the switch between Agent Desk and Editor, the list of the
 * working surface last opened (on every page, from `lists`) and the account,
 * whose menu holds the settings and the library's places. The sidebar belongs
 * to the surface: in the Agent Desk "+ New" and the library's places stand
 * above the sessions; in the Editor it is the file area alone, which carries
 * its own actions. Its edge sets its width, which the browser keeps. Hidden, the sidebar slides
 * away under the corner, which then offers "+ New", and the view's first row
 * makes room for the corner.
 *
 * The sidebar stands beside the view only where the window is wide enough
 * for both. In a narrower window it is hidden by itself and its button opens
 * it over the view; there it stays until its button, Escape, a click on the
 * view or a choice in it closes it. Wherever it is hidden, a pointer that
 * rests on its button shows it over the view for as long as the pointer
 * stays on it; a click on the button then sets it beside the view, or holds
 * it where the window is too narrow for that. What the person chose (shown
 * or hidden) is kept and returns with a wide window.
 *
 * On phones the corner has a row of its own above the view, and the sidebar
 * opens over the view as a drawer. It is the same sidebar: the same corner,
 * the same first row with the switch, the same rows, list and account, on
 * the same ground with the same line and shadow, and it comes and goes on
 * the same motion. What differs is that the drawer holds the keyboard, so
 * the app's veil lies behind it.
 */
export function AppFrame({
  account,
  activity,
  activeView,
  children,
  controls,
  isDesktop,
  lists,
  notice,
  onSearch,
  onViewChange,
  research,
  searchShortcut,
}: AppFrameProps) {
  const { t } = useLocale()
  const { onLogout, onOpenAdmin, onOpenSettings, ...menu } = account
  const [open, setOpen] = useState(readSidebarOpen)
  const [drawerOpen, setDrawerOpen] = useState(false)
  // The "+ New" of each working surface, under the surface's name: while one
  // surface leaves and the next shows, both may hold one.
  const [newActions, setNewActions] = useState<Partial<Record<FrameMode, FrameNewAction>>>({})
  const [mode, setMode] = useState<FrameMode>(activeView === 'editor' ? 'editor' : 'agent')
  const [cornerWidth, setCornerWidth] = useState(0)
  // The person's own width in rem (null: the default), and the width the
  // sidebar has right now, measured, which the edge reports and starts from.
  const [width, setWidth] = useState<number | null>(readSidebarWidth)
  const [panelWidth, setPanelWidth] = useState(0)
  const [resizing, setResizing] = useState(false)
  const frameRef = useRef<HTMLDivElement | null>(null)
  const cornerRef = useRef<HTMLDivElement | null>(null)
  const drawerRef = useRef<HTMLElement | null>(null)
  const panelRef = useRef<HTMLDivElement | null>(null)
  // The surface "+ New" sent the person to, until it hands its action over.
  const pendingNewRef = useRef<FrameMode | null>(null)
  const roomBeside = useMediaQuery(BESIDE_FROM)
  const canPoint = useMediaQuery(CAN_POINT)
  const [over, setOver] = useState<Over>(null)
  // Whether the pointer is on the corner or the sidebar, whether a press
  // that began in the sidebar is still held, and the one timer that shows
  // the sidebar or lets it go.
  const pointerOnRef = useRef(false)
  const pressedRef = useRef(false)
  const timerRef = useRef<number | undefined>(undefined)

  // The working surface is the last of Agent Desk and Editor the person
  // opened; Resources and Templates keep it.
  if ((activeView === 'agent' || activeView === 'editor') && activeView !== mode) setMode(activeView)

  // Beside the view where the person wants it and the window has room.
  const beside = isDesktop && roomBeside && open
  // Nothing lies over the view once the sidebar stands beside it or the
  // frame is a phone's.
  if (over !== null && (beside || !isDesktop)) setOver(null)
  const shown = beside || (isDesktop && over !== null)
  const shownRef = useRef(shown)
  shownRef.current = shown
  // The drawer stays on the page until it has slid away.
  const drawer = usePresence(drawerOpen)

  // The drawer is the sidebar, not a window: the app's keys work over it,
  // and it makes way for what they open (`makeWayForWindow`), as the sidebar
  // held over the view does.
  useModalFocusTrap({ holdsAppKeys: false, onClose: () => setDrawerOpen(false), open: drawerOpen, panelRef: drawerRef })
  useEffect(() => {
    if (isDesktop) setDrawerOpen(false)
  }, [isDesktop])

  // The view's first row leaves room for the corner while the sidebar is
  // hidden; the corner's width follows the type and its buttons. The
  // sidebar's panel keeps its width while it slides away, so its measure is
  // the sidebar's width in either state.
  useLayoutEffect(() => {
    const corner = cornerRef.current
    const panel = panelRef.current
    if (!corner) return undefined
    const observer = new ResizeObserver(() => {
      // While the sidebar shows, the corner is narrower (no "+ New"). The
      // view keeps the room of the corner at rest, so nothing shifts under
      // a sidebar that lies over it.
      if (!shownRef.current) setCornerWidth(corner.offsetWidth)
      if (panel) setPanelWidth(panel.offsetWidth / rootFontSize())
    })
    observer.observe(corner)
    if (panel) observer.observe(panel)
    return () => observer.disconnect()
  }, [isDesktop])

  // The browser keeps the width once the edge is let go, and after a key or
  // a double click on it.
  useEffect(() => {
    if (!resizing) storePanelWidth(SIDEBAR_WIDTH_KEY, width)
  }, [resizing, width])

  // A surface that mounts after "+ New" sent the person to it runs the action
  // as soon as it hands it over.
  const registerNewAction = useCallback((surface: FrameMode, action: FrameNewAction | null) => {
    setNewActions((now) => {
      const next = { ...now }
      if (action) next[surface] = action
      else delete next[surface]
      return next
    })
    if (action && pendingNewRef.current === surface) {
      pendingNewRef.current = null
      action.run()
    }
  }, [])
  const sidebar = useMemo(() => ({ registerNewAction }), [registerNewAction])

  const setSidebarOpen = (next: boolean) => {
    setOpen(next)
    storeSidebarOpen(next)
  }

  const clearTimer = () => {
    window.clearTimeout(timerRef.current)
    timerRef.current = undefined
  }
  useEffect(() => clearTimer, [])
  // The sidebar's own button; the keyboard returns to it when the sidebar
  // over the view closes under the focus.
  const sidebarButton = () => cornerRef.current?.querySelector<HTMLElement>(`[aria-controls="${SIDEBAR_ID}"]`) ?? null
  const closeOver = () => {
    clearTimer()
    if (panelRef.current?.contains(document.activeElement)) sidebarButton()?.focus({ preventScroll: true })
    setOver(null)
  }
  // A choice in the sidebar the person holds over the view gives the view
  // its room back. Shown by the pointer, the sidebar stays under it.
  const leaveHeld = () => {
    setDrawerOpen(false)
    if (over === 'held') closeOver()
  }
  // The sidebar's button: beside the view where the window has room for
  // both, over the view where it has not.
  const toggleSidebar = () => {
    clearTimer()
    if (beside) setSidebarOpen(false)
    else if (roomBeside) setSidebarOpen(true)
    else if (over === 'held') closeOver()
    else setOver('held')
  }
  // The sidebar shown by the pointer goes once the pointer has left it, but
  // not while a menu or dialog it opened is open, while something in it is
  // pressed or dragged, or while the person types in it.
  const busy = () => {
    const panel = panelRef.current
    const active = document.activeElement
    return pressedRef.current
      || modalOpen()
      || document.querySelector(OPEN_CHOICES) !== null
      || Boolean(panel && active instanceof HTMLElement && panel.contains(active) && active.matches('input, textarea, [contenteditable="true"]'))
  }
  const leaveSoon = () => {
    clearTimer()
    const leave = () => {
      if (pointerOnRef.current) return
      if (busy()) {
        timerRef.current = window.setTimeout(leave, LEAVE_AFTER_MS)
        return
      }
      setOver((now) => (now === 'shown' ? null : now))
    }
    timerRef.current = window.setTimeout(leave, LEAVE_AFTER_MS)
  }
  const pointerEnters = () => {
    pointerOnRef.current = true
    if (over === 'shown') clearTimer()
  }
  const pointerLeaves = () => {
    pointerOnRef.current = false
    if (over === 'shown') leaveSoon()
  }
  const pointerRestsOnButton = (pointerType: string) => {
    if (!canPoint || pointerType === 'touch' || shown) return
    clearTimer()
    timerRef.current = window.setTimeout(() => setOver((now) => now ?? 'shown'), SHOW_AFTER_MS)
  }
  const pointerLeavesButton = () => {
    if (!shown) clearTimer()
  }

  // Over the view the sidebar closes on Escape pressed in it or on its
  // button, and, held, on a press anywhere else. A menu, a list of choices
  // or a dialog it opened is drawn outside it and takes both itself.
  useEffect(() => {
    if (over === null) return undefined
    const within = (target: EventTarget | null) => target instanceof Node
      && Boolean(cornerRef.current?.contains(target) || panelRef.current?.contains(target))
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.isComposing || !within(event.target)) return
      clearTimer()
      sidebarButton()?.focus({ preventScroll: true })
      setOver(null)
    }
    const onPointerDown = (event: PointerEvent) => {
      if (within(event.target)) {
        pressedRef.current = panelRef.current?.contains(event.target as Node) ?? false
        return
      }
      if (over !== 'held') return
      if (event.target instanceof Element && event.target.closest(OPENED_FROM_IT)) return
      clearTimer()
      setOver(null)
    }
    const released = () => {
      pressedRef.current = false
    }
    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('pointerdown', onPointerDown, true)
    window.addEventListener('pointerup', released, true)
    window.addEventListener('dragend', released, true)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('pointerdown', onPointerDown, true)
      window.removeEventListener('pointerup', released, true)
      window.removeEventListener('dragend', released, true)
      pressedRef.current = false
    }
  }, [over])

  const select = (view: AppView) => {
    leaveHeld()
    if (view !== activeView) onViewChange(view)
  }
  // "+ New" of a working surface: at once where it is open, else once it has
  // opened and handed its action over.
  const runNewIn = (target: FrameMode) => {
    leaveHeld()
    const action = newActions[target]
    if (activeView === target && action) {
      action.run()
      return
    }
    pendingNewRef.current = target
    select(target)
  }
  const runNew = () => runNewIn(mode)
  // What the shell may do in the frame, as the search's actions do: the
  // sidebar's button (on a phone, the drawer's) and "+ New" of a surface.
  useImperativeHandle(controls, () => ({
    makeWayForWindow: () => {
      const active = document.activeElement
      const inDrawer = drawerOpen && active instanceof Node && Boolean(drawerRef.current?.contains(active))
      const inSidebar = over !== null && active instanceof Node
        && Boolean(panelRef.current?.contains(active) || cornerRef.current?.contains(active))
      const back = inDrawer
        ? frameRef.current?.querySelector<HTMLElement>('[data-frame-corner] button') ?? null
        : inSidebar ? sidebarButton() : null
      setDrawerOpen(false)
      clearTimer()
      setOver(null)
      return back
    },
    runNew: runNewIn,
    toggleSidebar: () => (isDesktop ? toggleSidebar() : setDrawerOpen((now) => !now)),
  }))
  const openWindow = (open: (returnFocusTo: HTMLElement | null) => void) => () => {
    // The drawer closes for the window and takes the account along: the
    // focus then returns to the button that opens the drawer.
    // A sidebar over the view closes for the window as well, and the focus
    // then returns to its button.
    const from = over !== null
      ? sidebarButton()
      : frameRef.current?.querySelector<HTMLElement>(drawerOpen ? '[data-frame-corner] button' : '[data-account-trigger]')
    setDrawerOpen(false)
    clearTimer()
    setOver(null)
    open(from ?? null)
  }
  // Sign-out leaves the drawer as it is, so the account stays in reach.
  const logout = () => onLogout(
    (drawerOpen ? drawerRef.current : frameRef.current)?.querySelector<HTMLElement>('[data-account-trigger]') ?? null,
  )
  const accountMenu: AccountMenuProps = {
    ...menu,
    onLogout: logout,
    onOpenAdmin: onOpenAdmin ? openWindow(onOpenAdmin) : undefined,
    onOpenQuota: openWindow((target) => onOpenSettings(target, 'general')),
    onOpenSettings: openWindow(onOpenSettings),
    places: LIBRARY_PLACES.map((place) => ({
      attention: place.view === 'deep-research' && (research?.items.length ?? 0) > 0 ? t.deepResearch.placeAttention : undefined,
      current: activeView === place.view,
      icon: place.icon,
      label: place.label(t),
      onSelect: () => select(place.view),
    })),
  }
  const list = lists[mode]?.(leaveHeld)
  const researchHere = research
    ? {
      items: research.items,
      onOpen: (id: string) => {
        leaveHeld()
        research.onOpen(id)
      },
    }
    : undefined
  // The lens opens the search, a window over the whole app: the drawer and a
  // sidebar over the view close for it, as they do for the settings. The
  // focus then returns to the lens of the corner that stays, on a phone the
  // one in the top row.
  const openSearch = () => {
    setDrawerOpen(false)
    clearTimer()
    setOver(null)
    onSearch(frameRef.current?.querySelector<HTMLElement>('[data-frame-corner] [data-frame-search]') ?? null)
  }

  const newLabel = mode === 'agent' ? t.frame.newSession : t.frame.newDocument
  const newPending = activeView === mode && newActions[mode]?.pending === true
  // The button hides a sidebar that stays: beside the view, or held over it.
  const stays = beside || over === 'held'
  // What every corner holds besides the sidebar's own button.
  const corner = {
    create: { busy: newPending, label: newLabel, run: runNew },
    search: { onOpen: openSearch, shortcut: searchShortcut },
  }
  const frameStyle = {
    '--frame-corner-inset': isDesktop && !beside ? `${cornerWidth}px` : '0px',
    ...(width === null ? {} : { '--sidebar-w': `${width}rem` }),
  } as CSSProperties

  return (
    <FrameSidebarContext.Provider value={sidebar}>
      <div
        className="relative flex min-h-0 w-full flex-1 overflow-hidden"
        data-frame
        data-resizing={resizing || undefined}
        data-sidebar={beside ? 'open' : shown ? 'floating' : 'closed'}
        data-view={activeView}
        ref={frameRef}
        style={frameStyle}
      >
        {isDesktop ? (
          <>
            <div
              className="inqtrix-frame-corner"
              data-frame-corner
              onPointerEnter={pointerEnters}
              onPointerLeave={pointerLeaves}
              ref={cornerRef}
            >
              <CornerControls
                {...corner}
                shows={shown}
                sidebar={{
                  expanded: shown,
                  hides: stays,
                  onClick: toggleSidebar,
                  onPointerEnter: (event) => pointerRestsOnButton(event.pointerType),
                  onPointerLeave: pointerLeavesButton,
                  silent: over === 'shown',
                }}
              />
            </div>
            {/* Neither a landmark nor focusable while hidden: its areas are the
                navigation, and the list it holds is the surface's own region. */}
            <div className="inqtrix-frame-slot" data-frame-sidebar id={SIDEBAR_ID} inert={!shown || undefined}>
              <div
                className="inqtrix-frame-panel"
                onPointerEnter={pointerEnters}
                onPointerLeave={pointerLeaves}
                ref={panelRef}
              >
                <SwitchRow mode={mode} onSelect={select} />
                <SidebarBody
                  account={accountMenu}
                  activity={activity}
                  activeView={activeView}
                  list={list}
                  mode={mode}
                  newLabel={newLabel}
                  newPending={newPending}
                  onNew={runNew}
                  onSelect={select}
                  research={researchHere}
                  roomForList
                />
              </div>
            </div>
            {/* The sidebar's edge sets its width; while the sidebar is hidden
                or lies over the view, it is out of reach. */}
            <PanelEdge
              // Without the sidebar beside the view, its edge's line is gone.
              className={cn('z-10', !beside && 'bg-transparent transition-[background-color] duration-(--duration-panel) ease-(--ease-settle)')}
              controls={SIDEBAR_ID}
              data-frame-edge
              inert={!beside || undefined}
              label={t.frame.resize}
              max={SIDEBAR_MAX_REM}
              min={SIDEBAR_MIN_REM}
              onChange={setWidth}
              onReset={() => setWidth(null)}
              onResizing={setResizing}
              panelRef={panelRef}
              resizing={resizing}
              side="start"
              width={width ?? panelWidth}
            />
          </>
        ) : null}
        <div className="flex min-h-0 min-w-0 flex-1 flex-col" data-frame-view>
          {isDesktop ? null : (
            // The corner in a row of its own, as it stands on desktop while
            // the sidebar is away. The drawer's corner then lies over it.
            <div className="inqtrix-frame-bar">
              <div className="inqtrix-frame-corner" data-frame-corner>
                <CornerControls
                  {...corner}
                  shows={false}
                  sidebar={{ expanded: drawerOpen, hides: false, onClick: () => setDrawerOpen(true) }}
                />
              </div>
            </div>
          )}
          {notice}
          <div className="min-h-0 min-w-0 flex-1" data-frame-content>{children}</div>
        </div>
      </div>
      {!isDesktop && drawer.present ? (
        <div className="inqtrix-frame-drawer-layer" data-state={drawerOpen ? 'open' : 'closed'} inert={!drawerOpen || undefined}>
          <div className="inqtrix-frame-drawer-veil inqtrix-veil" onMouseDown={() => setDrawerOpen(false)} />
          <aside
            aria-label={t.frame.areas}
            aria-modal="true"
            className="inqtrix-frame-drawer"
            data-frame-drawer
            id={SIDEBAR_ID}
            onAnimationEnd={(event) => {
              if (!drawerOpen && event.target === event.currentTarget) drawer.left()
            }}
            ref={drawerRef}
            role="dialog"
            tabIndex={-1}
          >
            <div className="inqtrix-frame-corner">
              <CornerControls
                {...corner}
                shows
                sidebar={{ expanded: true, hides: true, onClick: () => setDrawerOpen(false) }}
              />
            </div>
            <SwitchRow mode={mode} onSelect={select} />
            <SidebarBody
              account={accountMenu}
              activity={activity}
              activeView={activeView}
              list={list}
              mode={mode}
              newLabel={newLabel}
              newPending={newPending}
              onNew={runNew}
              onSelect={select}
              research={researchHere}
            />
          </aside>
        </div>
      ) : null}
    </FrameSidebarContext.Provider>
  )
}

/** Mark and wordmark, the mark on the axis of the sidebar's icons. */
function Brand() {
  const { t } = useLocale()
  return (
    <span className="inqtrix-brand inqtrix-frame-brand mr-1.5 text-foreground">
      <BrandGlyph />
      <span>{t.appName}</span>
    </span>
  )
}

/** What the corner holds, the same wherever the corner stands (above
 * sidebar and view on desktop, in the phone's top row, at the head of the
 * phone's drawer): the mark, the sidebar's button, the lens of the search,
 * and "+ New" while the sidebar is away, whose rows carry it otherwise. */
function CornerControls({
  create,
  search,
  shows,
  sidebar,
}: {
  create: { busy: boolean; label: string; run: () => void }
  search: { onOpen: () => void; shortcut: { keys: string; label: string } }
  /** Whether the sidebar shows in the place this corner belongs to. */
  shows: boolean
  sidebar: {
    expanded: boolean
    /** The button hides the sidebar; otherwise it shows it. */
    hides: boolean
    onClick: () => void
    onPointerEnter?: (event: ReactPointerEvent<HTMLButtonElement>) => void
    onPointerLeave?: () => void
    silent?: boolean
  }
}) {
  const { t } = useLocale()
  return (
    <>
      <Brand />
      <QuietIconButton
        controls={SIDEBAR_ID}
        expanded={sidebar.expanded}
        icon={sidebar.hides ? PanelLeftClose : PanelLeftOpen}
        label={sidebar.hides ? t.frame.collapse : t.frame.expand}
        onClick={sidebar.onClick}
        onPointerEnter={sidebar.onPointerEnter}
        onPointerLeave={sidebar.onPointerLeave}
        silent={sidebar.silent}
      />
      <QuietIconButton frameSearch icon={Search} keyShortcut={search.shortcut} label={t.frame.search} onClick={search.onOpen} />
      {shows ? null : (
        <QuietIconButton busy={create.busy} icon={create.busy ? LoaderCircle : Plus} label={create.label} onClick={create.run} />
      )}
    </>
  )
}

/** The sidebar's first row: the switch between the working surfaces at its
 * end. The corner lies over the start of this row. */
function SwitchRow({ mode, onSelect }: { mode: FrameMode; onSelect: (mode: FrameMode) => void }) {
  return (
    <div className="flex h-[var(--header-h)] shrink-0 items-center justify-end px-2">
      <ModeSwitch mode={mode} onSelect={onSelect} />
    </div>
  )
}

/** Below the corner. In the Agent Desk: "+ New" and the library's places,
 * then the sessions. In the Editor: the file area alone, from the corner to
 * the account; it creates documents itself, and the library's places stand
 * in the account's menu, as they do everywhere. At the foot the account,
 * and above it what goes on among the resources, while something does. */
function SidebarBody({
  account,
  activity,
  activeView,
  list,
  mode,
  newLabel,
  newPending,
  onNew,
  onSelect,
  research,
  roomForList = false,
}: {
  account: AccountMenuProps
  activity?: ResourceActivity
  activeView: AppView
  /** The shell's list of the surface last opened, if it draws one. */
  list: ReactNode
  mode: FrameMode
  newLabel: string
  newPending: boolean
  onNew: () => void
  onSelect: (view: AppView) => void
  research?: { items: readonly ResearchActivityItem[]; onOpen: (id: string) => void }
  /** The sidebar beside the view keeps the place of the list even while the
   * surface draws none; the drawer gives it only to a list. */
  roomForList?: boolean
}) {
  const { t } = useLocale()
  // Without rows above it the list starts where the first row would.
  const slotClassName = cn('flex min-h-0 flex-1 flex-col overflow-hidden', mode === 'agent' ? 'mt-3' : 'inqtrix-frame-actions')
  return (
    <>
      {mode === 'agent' ? (
        <nav aria-label={t.frame.areas} className="inqtrix-frame-actions flex shrink-0 flex-col gap-1.5 px-2" data-frame-areas>
          <NavRow busy={newPending} icon={newPending ? LoaderCircle : Plus} label={newLabel} onClick={onNew} />
          {LIBRARY_PLACES.map((place) => (
            <NavRow
              current={activeView === place.view}
              icon={place.icon}
              key={place.view}
              label={place.label(t)}
              onClick={() => onSelect(place.view)}
            />
          ))}
        </nav>
      ) : null}
      {mode === 'agent' && research ? <ResearchSidebarSection items={research.items} onOpen={research.onOpen} /> : null}
      {roomForList || list ? (
        <div className={slotClassName} data-frame-slot>
          {list}
        </div>
      ) : (
        <div className="flex-1" />
      )}
      {mode === 'editor' && research && research.items.length > 0 ? (
        <div className="shrink-0 px-2 pt-2" data-frame-research-activity>
          <ResearchActivityRow items={research.items} onOpen={research.onOpen} />
        </div>
      ) : null}
      {hasActivity(activity) ? (
        <div className="shrink-0 px-2 pt-2" data-frame-activity>
          <ActivityRow activity={activity} onShow={() => onSelect('database')} />
        </div>
      ) : null}
      <div className="flex shrink-0 p-2" data-frame-account>
        <AccountMenu {...account} />
      </div>
    </>
  )
}

function QuietIconButton({
  busy = false,
  controls,
  expanded,
  frameSearch = false,
  icon: Icon,
  keyShortcut,
  label,
  onClick,
  onPointerEnter,
  onPointerLeave,
  silent = false,
}: {
  busy?: boolean
  controls?: string
  expanded?: boolean
  /** The lens of the search, to which the focus returns from its window. */
  frameSearch?: boolean
  icon: LucideIcon
  /** A key that does the same, named for assistive technology and shown
   * in the tooltip. */
  keyShortcut?: { keys: string; label: string }
  label: string
  onClick: () => void
  onPointerEnter?: (event: ReactPointerEvent<HTMLButtonElement>) => void
  onPointerLeave?: () => void
  /** Shows no tooltip: what the button showed lies where the tooltip would. */
  silent?: boolean
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          aria-busy={busy || undefined}
          aria-controls={controls}
          aria-expanded={expanded}
          aria-keyshortcuts={keyShortcut?.keys}
          aria-label={label}
          className="shrink-0"
          data-frame-search={frameSearch || undefined}
          disabled={busy}
          onClick={onClick}
          onPointerEnter={onPointerEnter}
          onPointerLeave={onPointerLeave}
          size="icon"
          type="button"
          variant="ghost"
        >
          <Icon className={cn('icon-md', busy && 'animate-spin')} />
        </Button>
      </TooltipTrigger>
      {silent ? null : (
        <TooltipContent>
          {label}
          {keyShortcut ? <Kbd aria-hidden className="ml-2">{keyShortcut.label}</Kbd> : null}
        </TooltipContent>
      )}
    </Tooltip>
  )
}
