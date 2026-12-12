import { createContext, useContext, useEffect } from 'react'

import type { FrameMode } from './places'

/** What "+ New" does in the open working surface: a new session in the
 * Agent Desk, a new document in the Editor. */
export type FrameNewAction = {
  /** The action is on its way (a session waits for the server). */
  pending: boolean
  run: () => void
}

type FrameSidebar = {
  /** Registers the "+ New" of a working surface under its name; null when
   * it unmounts. */
  registerNewAction: (surface: FrameMode, action: FrameNewAction | null) => void
}

export const FrameSidebarContext = createContext<FrameSidebar>({
  registerNewAction: () => undefined,
})

/**
 * Which working surface the parts below belong to, as the shell renders it.
 * A surface that is on its way out while the next one already shows keeps
 * its "+ New" to itself: the frame runs the action of the surface it shows.
 */
export const FrameSurfaceContext = createContext<FrameMode | null>(null)

/** Hands the frame this surface's "+ New" while the surface is mounted; a
 * part outside a working surface hands nothing. */
export function useFrameNewAction(action: FrameNewAction): void {
  const { registerNewAction } = useContext(FrameSidebarContext)
  const surface = useContext(FrameSurfaceContext)
  const { pending, run } = action
  useEffect(() => {
    if (!surface) return undefined
    registerNewAction(surface, { pending, run })
    return () => registerNewAction(surface, null)
  }, [pending, registerNewAction, run, surface])
}
