import { useEffect, useRef, type RefObject } from 'react'

const FOCUSABLE =
  'a[href],button:not([disabled]),textarea:not([disabled]),input:not([disabled]),select:not([disabled]),[tabindex]:not([tabindex="-1"])'

/** The open traps in the order they opened, each with its panel and whether
 * it holds the app's own keys while it is open. A dialog may open over a
 * window or over another dialog; only the last one answers the keyboard. */
const openTraps: Array<{ holdsAppKeys: RefObject<boolean>; panel: RefObject<HTMLElement | null> }> = []

/** The panels whose trap has closed. One that fades out is still drawn for a
 * moment, and a focus that came back into it goes with it. */
const closedPanels = new WeakSet<Element>()

/** Whether something that holds the keyboard is open: a window, a dialog, or
 * a panel of the work that lies over it on a small screen. What lies on top
 * alone answers the keyboard then. */
export function modalOpen(): boolean {
  return openTraps.length > 0
}

/** Whether something open holds the app's own keys (the search, the
 * settings): a window or a dialog does, and the keys do nothing while it is
 * open. A panel of the work that lies over it on a small screen does not (the
 * sidebar's drawer, a side panel such as the Agent Desk's canvas): the corner
 * with the lens stays within reach beside it, and the keys work there as
 * everywhere. */
export function appKeysHeld(): boolean {
  return openTraps.some((trap) => trap.holdsAppKeys.current)
}

/** Whether `element` lies in a panel whose trap has closed, such as one that
 * is fading out. */
export function inClosedPanel(element: Element): boolean {
  for (let node: Element | null = element; node; node = node.parentElement) {
    if (closedPanels.has(node)) return true
  }
  return false
}

/** Whether `panel` lies on top of all that holds the keyboard. */
export function isTopModal(panel: Element): boolean {
  return openTraps[openTraps.length - 1]?.panel.current === panel
}

type ModalFocusTrapOptions = {
  dismissable?: boolean
  /** Whether the app's own keys do nothing while it is open: true (the
   * default) for a window or a dialog, false for a panel of the work that
   * lies over it on a small screen. */
  holdsAppKeys?: boolean
  /** Preferred first focus target. Falls back to the first visible control
   * and finally the panel itself when absent or currently hidden. */
  initialFocusRef?: RefObject<HTMLElement | null>
  onClose: () => void
  open: boolean
  panelRef: RefObject<HTMLElement | null>
  /** Explicit launcher for portals opened from a transient menu item. */
  returnFocusTarget?: HTMLElement | null
}

export function useModalFocusTrap({
  dismissable = true,
  holdsAppKeys = true,
  initialFocusRef,
  onClose,
  open,
  panelRef,
  returnFocusTarget: explicitReturnFocusTarget,
}: ModalFocusTrapOptions) {
  const onCloseRef = useRef(onClose)
  const dismissableRef = useRef(dismissable)
  const holdsAppKeysRef = useRef(holdsAppKeys)
  onCloseRef.current = onClose
  dismissableRef.current = dismissable
  holdsAppKeysRef.current = holdsAppKeys

  useEffect(() => {
    if (!open) return undefined
    const trap = { holdsAppKeys: holdsAppKeysRef, panel: panelRef }
    openTraps.push(trap)
    // The panel as it opened: when it closes, the ref may be gone already.
    const panelElement = panelRef.current
    if (panelElement) closedPanels.delete(panelElement)
    let returnFocusTarget = explicitReturnFocusTarget
      ?? document.activeElement as HTMLElement | null
    const visibleFocusables = () => {
      const panel = panelRef.current
      if (!panel) return [] as HTMLElement[]
      return Array.from(
        panel.querySelectorAll<HTMLElement>(FOCUSABLE),
      ).filter((element) => element.offsetParent !== null)
    }

    const focusInitialControl = () => {
      const panel = panelRef.current
      if (!panel || panel.contains(document.activeElement)) return
      const active = document.activeElement as HTMLElement | null
      if (
        explicitReturnFocusTarget === undefined
        &&
        active
        && active !== document.body
        && active !== document.documentElement
        && active.isConnected
      ) {
        returnFocusTarget = active
      }
      const preferred = initialFocusRef?.current
      ;(
        preferred && preferred.offsetParent !== null
          ? preferred
          : visibleFocusables()[0] ?? panel
      )?.focus()
    }
    focusInitialControl()
    // A menu/popover that launched the modal may restore focus to its trigger
    // while it unmounts, after this effect's first focus transfer. Revalidate
    // once after that teardown without overriding focus already inside the
    // dialog.
    const initialFocusFrame = window.requestAnimationFrame(focusInitialControl)

    // What launched the panel may take the focus back for longer than one
    // frame: a menu that fades out holds it until it is gone, and then the
    // page itself has it. While this panel lies on top it takes the focus
    // again whenever it lands in something older than the panel, or nowhere.
    const onTop = () => openTraps[openTraps.length - 1] === trap
    const onFocusIn = (event: FocusEvent) => {
      const panel = panelRef.current
      const target = event.target
      if (!panel || !onTop() || !(target instanceof Node) || panel.contains(target)) return
      let layer: HTMLElement = panel
      while (layer.parentElement && layer.parentElement !== document.body) layer = layer.parentElement
      if (layer.compareDocumentPosition(target) & Node.DOCUMENT_POSITION_PRECEDING) focusInitialControl()
    }
    let nowhereFrame = 0
    const onFocusOut = (event: FocusEvent) => {
      if (event.relatedTarget !== null) return
      window.cancelAnimationFrame(nowhereFrame)
      nowhereFrame = window.requestAnimationFrame(() => {
        const active = document.activeElement
        if (onTop() && (active === null || active === document.body)) focusInitialControl()
      })
    }

    // A menu or a list the panel opened is drawn outside the panel and holds
    // the focus while it is open: Escape pressed there closes it, and the
    // panel stays. Whether another listener already took the key says
    // nothing: a menu that is fading out still claims it.
    const pressedInALayerAbove = (target: EventTarget | null) => {
      const panel = panelRef.current
      return target instanceof Element
        && panel !== null
        && !panel.contains(target)
        && target !== document.body
        && target !== document.documentElement
    }

    // A sheet open within the panel is the innermost thing: Escape closes it
    // wherever in the panel the key is pressed (the sheet listens itself),
    // and the panel stays.
    const sheetOpenWithin = () => panelRef.current?.querySelector('[data-sheet][data-state="open"]') != null

    const onKeyDown = (event: KeyboardEvent) => {
      if (openTraps[openTraps.length - 1] !== trap) return
      if (event.key === 'Escape') {
        if (!dismissableRef.current || pressedInALayerAbove(event.target) || sheetOpenWithin()) return
        event.preventDefault()
        onCloseRef.current()
        return
      }
      if (event.key !== 'Tab') return
      const items = visibleFocusables()
      if (items.length === 0) {
        // Nothing in the panel takes the focus, as while it works with every
        // control disabled: Tab has no place to go, and the panel keeps it.
        event.preventDefault()
        panelRef.current?.focus()
        return
      }
      const first = items[0]
      const last = items[items.length - 1]
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault()
        first.focus()
      }
    }

    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('focusin', onFocusIn)
    document.addEventListener('focusout', onFocusOut)
    return () => {
      window.cancelAnimationFrame(initialFocusFrame)
      window.cancelAnimationFrame(nowhereFrame)
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('focusin', onFocusIn)
      document.removeEventListener('focusout', onFocusOut)
      openTraps.splice(openTraps.indexOf(trap), 1)
      if (panelElement) closedPanels.add(panelElement)
      const restorePreviousFocus = () => {
        if (!returnFocusTarget?.isConnected) return
        const active = document.activeElement as HTMLElement | null
        const activeIsMeaningful = Boolean(
          active
          && active !== document.body
          && active !== document.documentElement
          && active.isConnected,
        )
        if (!activeIsMeaningful) returnFocusTarget.focus()
      }
      returnFocusTarget?.focus?.()
      // WebKit can move focus back to the document body after a focused
      // dialog subtree is removed. Repair that teardown race once, but never
      // override another control that has already received focus.
      window.requestAnimationFrame(restorePreviousFocus)
    }
  }, [explicitReturnFocusTarget, initialFocusRef, open, panelRef])
}
