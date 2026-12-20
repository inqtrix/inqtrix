/**
 * Run-event transport with a polling fallback.
 *
 * The app is fetch-first with wake signals (events flip stale
 * flags, rows are truth), so the CONTENT never depends on streaming —
 * only the wake channel does. Primary transport is SSE; when the stream
 * fails to open or dies without a terminal event (SSE-buffering
 * proxies, flaky networks), the channel degrades VISIBLY to keyset
 * polling over the same replay buffer (`?format=json&after=N`) and
 * periodically retries SSE in the background, switching back on
 * success. Sequence numbers make the handoff lossless in both
 * directions (events are applied idempotently downstream).
 *
 * The core is dependency-injected so the switching contract is
 * unit-testable in the node-only vitest setup.
 */

import {
  fetchRunEventsPage,
  streamResearchRunEvents,
  type ClientOptions,
} from '@/api/inqtrixClient'
import { followUntilLast, type BrowserEventStream } from './browserEventStream'
import type { EventContractGate } from './eventContract'
import { isLiveGap, STREAM_GAP_TYPE } from './liveFrames'
import type { ResearchRunEvent } from './types'

/** `parked` holds no stream either, but by choice: the run waits for a person
 * and has nothing to send, so nothing is degraded. Only `polling` is the
 * fallback. */
export type RunEventTransport = 'sse' | 'polling' | 'parked'

export type RunEventsPage = {
  events: ResearchRunEvent[]
  terminal: boolean
  /** The next page follows at once (the server's page limit was reached). */
  hasMore?: boolean
}

export type RunEventChannelDeps = {
  /** Open the SSE stream after *afterSequence*, delivering every event
   * through *deliver*; resolves when the stream ENDS (`sawTerminal`
   * distinguishes an ordered end from a transport cut); throws when it
   * cannot open / dies hard. */
  streamSse: (
    afterSequence: number | null,
    deliver: (event: ResearchRunEvent) => void,
    attempt: { signal: AbortSignal; onActivity: () => void },
  ) => Promise<{ sawTerminal: boolean }>
  /** One polling page over the same replay buffer. */
  pollOnce: (afterSequence: number | null) => Promise<RunEventsPage>
  /** Whether this run is parked: it holds no stream and reads its events
   * only when it is woken.
   *
   * A parked run produces no events, but its SSE stream still occupies
   * one of the browser's six connections per origin — and the gateway
   * speaks HTTP/1.1. With two agent runs open, everything else starved:
   * approval gates never rendered, `/quota/usage` and even
   * `/api/auth/session` hung while the server answered curl in 27 ms.
   *
   * A parked run reads one SHORT page after its last sequence when it is
   * woken (`parkedWake`), and at the latest after `parkedSafetyPollMs`.
   * Same replay buffer, same sequence numbers, applied idempotently
   * downstream. */
  preferPolling?: () => boolean
  /** Resolves when a parked run should look again: a `runs` invalidation
   * (the run resumed or ended) or a reconnect of the user's stream. */
  parkedWake?: (signal: AbortSignal) => Promise<void>
  /** The safety look of a parked run that nothing woke (default 120 s). */
  parkedSafetyPollMs?: number
  onEvent: (event: ResearchRunEvent) => void
  /** HISTORY delivery: events the transport replayed as catch-up (SSE frames
   * before the server's `inqtrix.stream.live` boundary marker, or the first
   * polling page after a (re)start) arrive here as ONE batch instead of N
   * `onEvent` calls. History renders in place — only what arrives after the
   * boundary is genuinely new and may animate. Omitted: history falls back
   * to per-event `onEvent` (the pre-marker behaviour). */
  onHistory?: (events: ResearchRunEvent[]) => void
  /** Visible degradation hook (No Silent Fallbacks): fired only after
   * the transport is proven active or polling takes over. */
  onTransportChange?: (transport: RunEventTransport) => void
  /** Terminal disposition: the poll answered 404 (this run is no longer
   * available to this session) or 401 (credentials gone). Polling AND
   * the SSE retry end for good; the promise resolves instead of
   * rejecting. The 404 is deliberately non-disclosing on the server
   * (revoked share, deleted run, expired retention, foreign workspace
   * and unknown id all answer identically), so the callback carries no
   * reason beyond the status -- the UI must say "no longer available",
   * never "access revoked". The channel only decides that RETRYING is
   * pointless for both statuses; how each surface PRESENTS them (calm
   * lock for 404, loud auth error for 401 -- cookie mode reloads
   * globally, apikey mode has no reload) is the consumer's call. */
  onUnavailable?: (status: 401 | 404) => void
  /** The frame chain broke again before the reload of its gap closed it:
   * the consumer reads the run again from its summary (rows are the
   * truth). The channel has logged a warning and goes on; the surface
   * shows nothing of it. */
  onChainReset?: () => void
  /** The event contract the page applies frames under: the live marker's
   * version is compared before the replay it closes is delivered, and no
   * frame reaches `onEvent` or `onHistory` while the versions differ. The
   * cursor still moves. Omitted: every frame is applied. */
  contract?: Pick<EventContractGate, 'appliesFrames' | 'compare'>
  signal: AbortSignal
  /** Poll cadence while degraded (default 3000 ms). */
  pollIntervalMs?: number
  /** Polls between background SSE retry attempts (default 10). */
  pollsPerSseRetry?: number
  /** Failed polls in a row the channel rides out before it rejects
   * (default 6). A network cut, a timeout or an overloaded edge (408, 429,
   * 5xx) is retried with a doubling wait, so a few seconds without network
   * do not turn a running run into an error; an outage that outlasts the
   * budget, or an answer no retry can change, still rejects loudly. */
  maxOutagePolls?: number
  /** Longest wait between two retried polls (default 30000 ms). */
  outageBackoffMaxMs?: number
  /** Maximum wait for the first SSE bytes (default 15000 ms). */
  firstActivityTimeoutMs?: number
  /** Maximum quiet period after SSE became live (default 30000 ms). */
  inactivityTimeoutMs?: number
  /** Injectable for tests. */
  sleep?: (ms: number, signal: AbortSignal) => Promise<void>
}

function defaultSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(done, ms)
    function done() {
      signal.removeEventListener('abort', onAbort)
      resolve()
    }
    function onAbort() {
      window.clearTimeout(timer)
      done()
    }
    signal.addEventListener('abort', onAbort, { once: true })
  })
}

/** A poll failure that a later poll can outlive: no HTTP answer at all
 * (network cut, timeout), a request timeout, a rate limit or a server-side
 * failure. Every other answer stays the same however often it is asked. */
function isOutagePollFailure(status: number | undefined): boolean {
  return status === undefined || status === 408 || status === 429 || status >= 500
}

/**
 * Subscribe until a terminal event or abort. Never rejects after the
 * first successful delivery path — transport errors degrade instead.
 * The initial SSE open failure ALSO degrades. A failed poll is an outage
 * the channel rides out for a bounded number of polls (see
 * `maxOutagePolls`), on the visible polling hint; only an outage that
 * outlasts that budget, or an answer no retry can change, is reported
 * loudly by throwing.
 */
export async function subscribeRunEventsWithFallback(
  deps: RunEventChannelDeps,
): Promise<void> {
  const {
    onEvent,
    onHistory,
    onTransportChange,
    signal,
    pollIntervalMs = 3000,
    pollsPerSseRetry = 10,
    firstActivityTimeoutMs = 15_000,
    inactivityTimeoutMs = 30_000,
    parkedSafetyPollMs = 120_000,
    maxOutagePolls = 6,
    outageBackoffMaxMs = 30_000,
    sleep = defaultSleep,
  } = deps
  /** A parked run reads when it is woken; everything else streams. */
  const shouldStream = () => !deps.preferPolling?.()
  /** A parked run looks again when it is woken, at the latest after the
   * safety interval: it has no cadence of its own. */
  const waitParked = async () => {
    const waiting = new AbortController()
    const stop = () => waiting.abort()
    signal.addEventListener('abort', stop, { once: true })
    try {
      await Promise.race([
        sleep(parkedSafetyPollMs, waiting.signal),
        ...(deps.parkedWake ? [deps.parkedWake(waiting.signal)] : []),
      ])
    } finally {
      waiting.abort()
      signal.removeEventListener('abort', stop)
    }
  }
  let lastSequence: number | null = null
  let reportedTransport: RunEventTransport | null = null
  const reportTransport = (transport: RunEventTransport) => {
    if (reportedTransport === transport) return
    reportedTransport = transport
    onTransportChange?.(transport)
  }
  // The frame chain. A frame at or below the last sequence is a duplicate
  // and is dropped first. A frame whose `prev_sequence` lies beyond the last
  // sequence shows that a frame went missing: the gap is reloaded once, from
  // the last sequence. Breaking again before that reload closed the gap
  // resets from the run summary instead, so a broken delivery never loops.
  let reloadUntil: number | null = null
  const admit = (event: ResearchRunEvent): 'deliver' | 'drop' | 'reload' => {
    if (typeof event.sequence !== 'number') return 'deliver'
    if (lastSequence !== null && event.sequence <= lastSequence) return 'drop'
    if (
      typeof event.prev_sequence === 'number'
      && event.prev_sequence > (lastSequence ?? 0)
    ) {
      if (reloadUntil === null) {
        reloadUntil = event.sequence
        return 'reload'
      }
      console.warn(
        `Inqtrix run event chain broke again after a reload (frame ${event.sequence}`
          + ` follows ${event.prev_sequence}, last sequence ${lastSequence}); resetting from the run summary.`,
      )
      reloadUntil = null
      deps.onChainReset?.()
    }
    lastSequence = event.sequence
    if (reloadUntil !== null && lastSequence >= reloadUntil) reloadUntil = null
    return 'deliver'
  }
  const appliesFrames = () => deps.contract?.appliesFrames() !== false
  const deliverLive = (event: ResearchRunEvent) => {
    if (appliesFrames()) onEvent(event)
  }
  const deliverHistory = (events: ResearchRunEvent[]) => {
    if (events.length === 0 || !appliesFrames()) return
    if (onHistory) onHistory(events)
    else for (const event of events) onEvent(event)
  }

  const trySse = async (): Promise<'terminal' | 'ended' | 'failed' | 'reload'> => {
    if (signal.aborted) return 'terminal'
    const attemptController = new AbortController()
    let attemptActive = true
    // Catch-up phase of THIS attempt: frames before the server's boundary
    // marker are buffered history. `null` = the marker arrived, we are live.
    // A stream that ends or dies before the marker (terminal runs end right
    // after their replay; transport cuts) flushes the buffer in the finally —
    // everything it carried was replay by definition.
    let catchUp: ResearchRunEvent[] | null = []
    const flushCatchUp = () => {
      if (!catchUp) return
      const buffered = catchUp
      catchUp = null
      deliverHistory(buffered)
    }
    // A broken chain ends this attempt; the next one replays the gap.
    let reloading = false
    let activitySeen = false
    let watchdog: number | null = null
    let rejectInterruption: (reason: unknown) => void = () => undefined
    const interruption = new Promise<never>((_resolve, reject) => {
      rejectInterruption = reject
    })
    const clearWatchdog = () => {
      if (watchdog === null) return
      globalThis.clearTimeout(watchdog)
      watchdog = null
    }
    const interrupt = (message: string) => {
      if (!attemptActive) return
      const reason = new DOMException(message, 'TimeoutError')
      attemptController.abort(reason)
      rejectInterruption(reason)
    }
    const armWatchdog = (timeoutMs: number, message: string) => {
      clearWatchdog()
      watchdog = globalThis.setTimeout(
        () => interrupt(message),
        timeoutMs,
      ) as unknown as number
    }
    const onActivity = () => {
      if (!attemptActive) return
      if (!activitySeen) {
        activitySeen = true
        reportTransport('sse')
      }
      armWatchdog(
        inactivityTimeoutMs,
        'Inqtrix run event stream became inactive.',
      )
    }
    const onParentAbort = () => {
      if (!attemptActive) return
      const reason = new DOMException(
        'Inqtrix run event subscription was aborted.',
        'AbortError',
      )
      attemptController.abort(reason)
      rejectInterruption(reason)
    }
    signal.addEventListener('abort', onParentAbort, { once: true })
    armWatchdog(
      firstActivityTimeoutMs,
      'Inqtrix run event stream produced no initial activity.',
    )
    try {
      const { sawTerminal } = await Promise.race([
        deps.streamSse(
          lastSequence,
          (event) => {
            if (!attemptActive) return
            onActivity()
            if (event.type === STREAM_LIVE_MARKER_TYPE) {
              // Transport state, never a run event: consume it here — it must
              // not reach consumers and carries no sequence to track. Its
              // contract version decides before the replay it closes lands.
              deps.contract?.compare(
                (event as { event_contract_version?: unknown }).event_contract_version,
              )
              flushCatchUp()
              return
            }
            if (event.type === STREAM_GAP_TYPE && !isLiveGap(event as { scope?: unknown })) {
              // The server dropped this viewer: it fell too far behind its
              // run. Transport state too, never a run event: resume from the
              // last sequence at once and quietly, the way a broken chain does.
              // A gap of live text ends nothing: it goes on to the run, which
              // drops the live text of that one attempt.
              reloading = true
              interrupt('Inqtrix run event stream fell behind; resuming from the last sequence.')
              attemptActive = false
              return
            }
            const verdict = admit(event)
            if (verdict === 'drop') return
            if (verdict === 'reload') {
              reloading = true
              interrupt('Inqtrix run event chain broke; reloading from the last sequence.')
              attemptActive = false
              return
            }
            if (catchUp) {
              catchUp.push(event)
              return
            }
            deliverLive(event)
          },
          { signal: attemptController.signal, onActivity },
        ),
        interruption,
      ])
      if (reloading) return 'reload'
      return sawTerminal ? 'terminal' : 'ended'
    } catch (error) {
      if (signal.aborted) return 'terminal'
      if (reloading) return 'reload'
      console.warn('Inqtrix run event stream failed; polling instead.', error)
      return 'failed'
    } finally {
      attemptActive = false
      flushCatchUp()
      clearWatchdog()
      signal.removeEventListener('abort', onParentAbort)
      if (!attemptController.signal.aborted) attemptController.abort()
    }
  }

  let outcome: 'terminal' | 'ended' | 'failed' | 'parked' | 'reload'
    = shouldStream() ? await trySse() : 'parked'
  while (outcome !== 'terminal' && !signal.aborted) {
    if (outcome === 'reload') {
      // The gap is reloaded at once, quietly, after the last sequence.
      outcome = shouldStream() ? await trySse() : 'parked'
      continue
    }
    // WHY this episode polls decides how it ends. Parked: back to the
    // stream the moment the run wakes. Transport outage: keep the full
    // retry budget, so a flaky network is not hammered with reconnects.
    const parked = outcome === 'parked'
    reportTransport(parked ? 'parked' : 'polling')
    let pollsSinceRetry = 0
    // First page of each polling episode = catch-up (everything missed while
    // the stream was down), and so is every page that follows a page with
    // more to come; later pages arrive on cadence and count as live.
    // Decided here in the transport — no timestamp heuristics, no clock skew.
    let catchingUp = true
    let failedPolls = 0
    for (;;) {
      if (signal.aborted) return
      let page: RunEventsPage
      try {
        page = await deps.pollOnce(lastSequence)
      } catch (error) {
        if (signal.aborted) return
        const status = (error as { status?: number }).status
        if (status === 401 || status === 404) {
          // The run is gone for this session -- not a transport outage.
          // Retrying (polling or SSE) would hammer a deliberate answer.
          deps.onUnavailable?.(status)
          return
        }
        if (!isOutagePollFailure(status) || failedPolls >= maxOutagePolls) {
          throw error
        }
        // A few seconds without network must not end the subscription of a
        // running run, or its row shows an error until a reload although the
        // run goes on. Meanwhile the polling hint shows the outage, for a
        // parked run too.
        failedPolls += 1
        reportTransport('polling')
        console.warn(
          `Inqtrix run event poll failed (${failedPolls}/${maxOutagePolls}); retrying.`,
          error,
        )
        await sleep(
          Math.min(outageBackoffMaxMs, pollIntervalMs * 2 ** (failedPolls - 1)),
          signal,
        )
        continue
      }
      if (failedPolls > 0) reportTransport(parked ? 'parked' : 'polling')
      failedPolls = 0
      const admitted: ResearchRunEvent[] = []
      let reload = false
      for (const event of page.events) {
        const verdict = admit(event)
        if (verdict === 'reload') {
          reload = true
          break
        }
        if (verdict === 'deliver') admitted.push(event)
      }
      if (catchingUp) deliverHistory(admitted)
      else for (const event of admitted) deliverLive(event)
      // A gap is reloaded at once, after the last sequence.
      if (reload) continue
      if (page.terminal) return
      // Only a page that moved the cursor is followed at once.
      catchingUp = page.hasMore === true && admitted.length > 0
      if (catchingUp) continue
      pollsSinceRetry += 1
      if (parked ? shouldStream() : pollsSinceRetry >= pollsPerSseRetry) break
      if (parked) await waitParked()
      else await sleep(pollIntervalMs, signal)
    }
    if (signal.aborted) return
    outcome = shouldStream() ? await trySse() : 'parked'
  }
}

/** The server's replay/live boundary on the SSE stream: everything before
 * this frame was served from the buffer (history), everything after is live.
 * Emitted by the runs router; consumed HERE — it never reaches consumers. */
const STREAM_LIVE_MARKER_TYPE = 'inqtrix.stream.live'

const TERMINAL_EVENT_TYPES = new Set([
  'inqtrix.run.completed',
  'inqtrix.run.failed',
  'inqtrix.run.cancelled',
])

/** The run's frames from the browser's one event stream, as `streamSse`
 * hands them on: until the run's last event, or until the attempt ends. */
export function sharedRunStream(
  events: BrowserEventStream,
  runId: string,
): RunEventChannelDeps['streamSse'] {
  return async (afterSequence, deliver, attempt) => ({
    sawTerminal: await followUntilLast(events, `run:${runId}`, afterSequence, {
      lastTypes: TERMINAL_EVENT_TYPES,
      onActivity: attempt.onActivity,
      onFrame: (frame) => deliver(frame.data as ResearchRunEvent),
      signal: attempt.signal,
    }),
  })
}

/** An event as the stream of *streamRunId* delivered it. A run's stream also
 * brings the progress of every run below it; such a frame names the stream it
 * came on, so it reaches the record of the run the stream belongs to. */
export function deliveredOn(streamRunId: string, event: ResearchRunEvent): ResearchRunEvent {
  return event.run_id === streamRunId ? event : { ...event, stream_run_id: streamRunId }
}

/** The client-bound channel: SSE via the shared reader, polling via the
 * `?format=json` page — the ONE subscription entry point for run event
 * consumers. With the browser's one event stream the run's frames come from
 * there instead of a stream of its own. Every event names the stream it came
 * on where it is of another run (`deliveredOn`). */
export function subscribeRunEvents(params: {
  eventsUrl: string
  /** The browser's one event stream; `null` holds a stream of the run's own. */
  events?: BrowserEventStream | null
  options: ClientOptions
  runId: string
  signal: AbortSignal
  /** See RunEventChannelDeps.preferPolling. */
  preferPolling?: () => boolean
  /** See RunEventChannelDeps.parkedWake. */
  parkedWake?: (signal: AbortSignal) => Promise<void>
  onEvent: (event: ResearchRunEvent) => void
  /** Catch-up batches (see RunEventChannelDeps.onHistory). */
  onHistory?: (events: ResearchRunEvent[]) => void
  onTransportChange?: (transport: RunEventTransport) => void
  /** See RunEventChannelDeps.onUnavailable. */
  onUnavailable?: (status: 401 | 404) => void
  /** See RunEventChannelDeps.onChainReset. */
  onChainReset?: () => void
  /** See RunEventChannelDeps.contract. */
  contract?: RunEventChannelDeps['contract']
}): Promise<void> {
  const separator = params.eventsUrl.includes('?') ? '&' : '?'
  return subscribeRunEventsWithFallback({
    streamSse: params.events ? sharedRunStream(params.events, params.runId) : async (afterSequence, deliver, attempt) => {
      let sawTerminal = false
      const url
        = afterSequence === null
          ? params.eventsUrl
          : `${params.eventsUrl}${separator}after=${afterSequence}`
      await streamResearchRunEvents(url, {
        ...params.options,
        signal: attempt.signal,
        onActivity: attempt.onActivity,
        onEvent: (event) => {
          if (TERMINAL_EVENT_TYPES.has(event.type)) sawTerminal = true
          deliver(event)
        },
      })
      return { sawTerminal }
    },
    pollOnce: async (afterSequence) => {
      const page = await fetchRunEventsPage(params.eventsUrl, afterSequence, {
        ...params.options,
        signal: params.signal,
      })
      return { events: page.data, terminal: page.terminal, hasMore: page.has_more === true }
    },
    onEvent: (event) => params.onEvent(deliveredOn(params.runId, event)),
    onHistory: params.onHistory
      ? (events) => params.onHistory?.(events.map((event) => deliveredOn(params.runId, event)))
      : undefined,
    onTransportChange: params.onTransportChange,
    onUnavailable: params.onUnavailable,
    onChainReset: params.onChainReset,
    contract: params.contract,
    parkedWake: params.parkedWake,
    preferPolling: params.preferPolling,
    signal: params.signal,
  })
}


/** Statuses in which a run waits for a HUMAN and emits nothing. */
const PARKED_RUN_STATUSES = new Set([
  'waiting_for_approval',
  'waiting_for_input',
])

export function isParkedRunStatus(status: string): boolean {
  return PARKED_RUN_STATUSES.has(status)
}

/**
 * Keep the parked set in step with the run's own lifecycle events.
 *
 * `run.waiting` carries the status it parked in — a children-wait is
 * NOT parked: the parent is idle but its children stream through it, so
 * closing that stream would blind the surface exactly while a delegated
 * run works. Anything that resumes, completes or dies clears the flag,
 * so a run never stays on the slow poll after it woke.
 */
export function noteParkedTransition(
  parked: Set<string>,
  event: Pick<ResearchRunEvent, 'run_id' | 'type' | 'data'>,
): void {
  if (event.type === 'inqtrix.run.waiting') {
    const status = (event.data as { status?: unknown } | undefined)?.status
    if (typeof status === 'string' && isParkedRunStatus(status)) {
      parked.add(event.run_id)
      return
    }
    parked.delete(event.run_id)
    return
  }
  if (
    event.type === 'inqtrix.run.resumed'
    || event.type === 'inqtrix.run.started'
    || event.type === 'inqtrix.run.completed'
    || event.type === 'inqtrix.run.failed'
    || event.type === 'inqtrix.run.cancelled'
  ) {
    parked.delete(event.run_id)
  }
}
