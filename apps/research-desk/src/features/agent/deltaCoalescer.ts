import type { ResearchRunEvent } from '@/features/researchRuns/types'

type Flush = () => void

/** Upper bound on how long a merged frame may wait when animation frames do
 * not run (a hidden tab pauses requestAnimationFrame): the backstop timer
 * flushes so the pending text can never fall behind a reconnect catch-up
 * that arrives on the direct history path. */
export const COALESCE_BACKSTOP_MS = 120

/** Schedule one flush per animation frame with a timer backstop; a test may
 * pass its own scheduler. Whichever fires first flushes, the other is a no-op. */
function frameScheduler(flush: Flush): void {
  let done = false
  const once = () => {
    if (done) return
    done = true
    flush()
  }
  if (typeof requestAnimationFrame === 'function') requestAnimationFrame(once)
  setTimeout(once, COALESCE_BACKSTOP_MS)
}

/** The payload of a frame; none where the frame carries its fields in itself
 * (a live gap, a stream without live text). */
function payloadOf(event: ResearchRunEvent): Record<string, unknown> | null {
  const data: unknown = event.data
  return typeof data === 'object' && data !== null ? data as Record<string, unknown> : null
}

/** The attempt of a message a frame's payload names, as one key; none where it names none. */
function attemptKey(runId: string, data: Record<string, unknown>): string | null {
  const message = data.message
  if (typeof message !== 'object' || message === null) return null
  const { attempt, message_id: messageId } = message as Record<string, unknown>
  return typeof messageId === 'string' && typeof attempt === 'number'
    ? `${runId}\u0000${messageId}\u0000${attempt}`
    : null
}

/**
 * Coalesce consecutive live text frames of ONE attempt of a message into a
 * single event per animation frame.
 *
 * An event of `deltaType` (`inqtrix.answer.delta`) names its message and
 * attempt (`message`), its place in the attempt (`ordinal`), the UTF-8
 * `offset` of its text and the text itself (`delta`). A burst of frames, as a
 * reconnect replays the newest attempt from its first frame on, would be a
 * reducer dispatch and a Markdown re-parse each. Only a frame that follows the
 * pending one (the next ordinal at the next offset) joins it: the merged frame
 * starts at the first part's `ordinal` and `offset`, names its last part's
 * ordinal in `last_ordinal` and carries the last part's `turn_outcome`, so the
 * live text's own checks see what the parts would have shown (a frame that
 * does not follow still surfaces). Nothing joins the last frame of an
 * attempt. It never reorders: any other event flushes the pending frame
 * first and goes on unchanged, also one without a payload (a live gap and a
 * stream without live text carry their fields in the frame itself), and a
 * caller that dispatches a history batch on another path calls `flush()`
 * before it.
 */
export function createRunEventCoalescer(
  deltaType: string,
  sink: (event: ResearchRunEvent) => void,
  schedule: (flush: Flush) => void = frameScheduler,
): { push: (event: ResearchRunEvent) => void; flush: Flush } {
  let pending: ResearchRunEvent | null = null
  let pendingKey: string | null = null
  let pendingNextOrdinal = 0
  let pendingNextOffset = 0
  let scheduled = false
  const flush: Flush = () => {
    scheduled = false
    if (!pending) return
    const event = pending
    pending = null
    pendingKey = null
    sink(event)
  }
  const push = (event: ResearchRunEvent): void => {
    // Only a live text frame with its payload joins another; every other
    // frame goes on as it came, after the frame that waits.
    const data: Record<string, unknown> = (event.type === deltaType ? payloadOf(event) : null) ?? {}
    const key = attemptKey(event.run_id, data)
    const { delta, offset, ordinal } = data
    if (key === null || typeof delta !== 'string' || typeof offset !== 'number' || typeof ordinal !== 'number') {
      flush()
      sink(event)
      return
    }
    const bytes = new TextEncoder().encode(delta).byteLength
    if (
      pending
      && pendingKey === key
      && pending.data.turn_outcome === undefined
      && ordinal === pendingNextOrdinal
      && offset === pendingNextOffset
    ) {
      pending = {
        ...event,
        data: {
          ...pending.data,
          delta: `${pending.data.delta as string}${delta}`,
          last_ordinal: ordinal,
          ...(data.turn_outcome === undefined ? {} : { turn_outcome: data.turn_outcome }),
        },
      }
      pendingNextOrdinal += 1
      pendingNextOffset += bytes
      return
    }
    flush()
    pending = { ...event, data: { ...data } }
    pendingKey = key
    pendingNextOrdinal = ordinal + 1
    pendingNextOffset = offset + bytes
    if (!scheduled) {
      scheduled = true
      schedule(flush)
    }
  }
  return { push, flush }
}
