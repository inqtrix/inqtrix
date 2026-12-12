import { useSyncExternalStore } from 'react'

/**
 * Which research is open in the place "Deep Research": its page, or none and
 * the list. Every part of the app may open one (a card, a row of the sidebar,
 * a search), so it is kept here and not in the page. The browser keeps it for
 * the tab, so a reload returns to the same page.
 */

const KEY = 'inqtrix.deepResearch.open'
const listeners = new Set<() => void>()

function read(): string | null {
  try {
    return window.sessionStorage.getItem(KEY)
  } catch {
    return null
  }
}

let current: string | null = typeof window === 'undefined' ? null : read()

export function openResearch(id: string | null): void {
  if (id === current) return
  current = id
  try {
    if (id === null) window.sessionStorage.removeItem(KEY)
    else window.sessionStorage.setItem(KEY, id)
  } catch {
    // A private window may refuse storage; the page then opens the list after a reload.
  }
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function useOpenResearch(): string | null {
  return useSyncExternalStore(subscribe, () => current, () => null)
}
