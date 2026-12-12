import { useSyncExternalStore } from 'react'

/**
 * What a new session of the Agent Desk starts: a conversation, or a Deep
 * Research, whose report then stands under "Deep Research". The switch above
 * the input chooses it, and "Neue Recherche" in the place chooses it before it
 * opens the Agent Desk. It lasts until a session starts or the switch turns
 * back; a reload starts with a conversation.
 */

export type StartMode = 'conversation' | 'research'

let current: StartMode = 'conversation'
const listeners = new Set<() => void>()

export function setStartMode(mode: StartMode): void {
  if (mode === current) return
  current = mode
  for (const listener of listeners) listener()
}

export function startMode(): StartMode {
  return current
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function useStartMode(): StartMode {
  return useSyncExternalStore(subscribe, () => current, () => 'conversation')
}
