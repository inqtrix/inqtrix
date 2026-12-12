import * as React from 'react'

/** What closes leaves the page by the end of its leaving animation; this is
 * only the net under an animation that never ends. */
const LEAVE_AT_THE_LATEST_MS = 1_000

/**
 * Keeps what closes on the page until it has moved out. `present` says
 * whether to draw it; call `left` from its `onAnimationEnd` once it is
 * closed.
 */
export function usePresence(open: boolean): { left: () => void; present: boolean } {
  const [present, setPresent] = React.useState(open)
  if (open && !present) setPresent(true)
  React.useEffect(() => {
    if (open || !present) return undefined
    const timer = window.setTimeout(() => setPresent(false), LEAVE_AT_THE_LATEST_MS)
    return () => window.clearTimeout(timer)
  }, [open, present])
  const left = React.useCallback(() => setPresent(false), [])
  return { left, present }
}
