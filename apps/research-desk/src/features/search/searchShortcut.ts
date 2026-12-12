import { useEffect, useRef } from 'react'

import { appKeysHeld } from '@/components/ui/use-modal-focus-trap'

/** Whether the keyboard is an Apple one: there the app's keys go with ⌘, and
 * Control K stays the text field's own (it deletes to the end of the line). */
export function isApplePlatform(): boolean {
  if (typeof navigator === 'undefined') return false
  return /Mac|iPhone|iPad|iPod/.test(navigator.platform || navigator.userAgent)
}

/** The key that opens the search, as a key hint shows it and as
 * `aria-keyshortcuts` names it. */
export function searchShortcut(ctrl: string, apple = isApplePlatform()): { keys: string; label: string } {
  return apple ? { keys: 'Meta+K', label: '⌘ K' } : { keys: 'Control+K', label: `${ctrl} K` }
}

/** The key that opens the settings, as a key hint shows it. */
export function settingsShortcut(ctrl: string, apple = isApplePlatform()): string {
  return apple ? '⌘ ,' : `${ctrl} ,`
}

type KeyPress = Pick<KeyboardEvent, 'altKey' | 'ctrlKey' | 'isComposing' | 'key' | 'metaKey' | 'shiftKey'>

/** Whether a key press is the app's own key with `key`: with ⌘ on an Apple
 * keyboard, with Control on any other, without further keys and not while a
 * word is composed. A browser sends some key events without a key, such as
 * when a suggestion of its own is taken; they are no key of the app. */
function appKey(event: KeyPress, key: string, apple: boolean): boolean {
  if (typeof event.key !== 'string' || event.isComposing || event.altKey || event.shiftKey) return false
  if (event.key.toLowerCase() !== key) return false
  return apple ? event.metaKey && !event.ctrlKey : event.ctrlKey && !event.metaKey
}

/** Whether a key press asks for the search (K). */
export function asksForSearch(event: KeyPress, apple: boolean): boolean {
  return appKey(event, 'k', apple)
}

/** Whether a key press asks for the settings (the comma). */
export function asksForSettings(event: KeyPress, apple: boolean): boolean {
  return appKey(event, ',', apple)
}

/** An open menu or list of choices that has the focus answers the keyboard
 * itself (`role` as the menus and selects of the app set it). */
const OPEN_CHOICES = '[role="menu"], [role="listbox"]'

function choicesHaveTheKeyboard(): boolean {
  const active = document.activeElement
  return active instanceof Element && active.closest(OPEN_CHOICES) !== null
}

/**
 * The app's keys, from anywhere, in the Editor and in a text field too: K
 * opens the search and closes it again, the comma opens the settings. The
 * keys are taken before anything on the page sees them. While another window
 * or a dialog is open, or a menu or a list of choices has the focus, they do
 * nothing: what lies on top answers the keyboard. Then they reach it, but
 * the browser does not act on them either (Control K would move to its
 * address bar). A panel of the work that lies over it on a small screen (the
 * sidebar's drawer, the Agent Desk's canvas) is no window: there they work
 * as everywhere, and the lens beside it stays within reach too. A key held
 * down acts once.
 */
export function useAppShortcuts({
  enabled,
  onSettings,
  onToggleSearch,
  searchOpen,
}: {
  enabled: boolean
  onSettings: () => void
  onToggleSearch: () => void
  searchOpen: boolean
}) {
  const handlers = useRef({ onSettings, onToggleSearch })
  handlers.current = { onSettings, onToggleSearch }
  useEffect(() => {
    if (!enabled) return undefined
    const apple = isApplePlatform()
    const onKeyDown = (event: KeyboardEvent) => {
      const search = asksForSearch(event, apple)
      if (!search && !asksForSettings(event, apple)) return
      event.preventDefault()
      const free = !appKeysHeld() && !choicesHaveTheKeyboard()
      // Over the search, K is the search's own key: it closes it.
      if (search ? !searchOpen && !free : !free) return
      event.stopPropagation()
      if (event.repeat) return
      if (search) handlers.current.onToggleSearch()
      else handlers.current.onSettings()
    }
    window.addEventListener('keydown', onKeyDown, true)
    return () => window.removeEventListener('keydown', onKeyDown, true)
  }, [enabled, searchOpen])
}
