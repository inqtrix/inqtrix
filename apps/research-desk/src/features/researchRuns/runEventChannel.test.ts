import { describe, expect, it, vi } from 'vitest'

import { createEventContractGate, EVENT_CONTRACT_VERSION } from './eventContract'
import {
  noteParkedTransition,
  subscribeRunEventsWithFallback,
  type RunEventChannelDeps,
  type RunEventTransport,
} from './runEventChannel'
import type { ResearchRunEvent } from './types'

function event(sequence: number, type = 'inqtrix.agent.activity'): ResearchRunEvent {
  return {
    type,
    run_id: 'run_1',
    sequence,
    created_at: sequence,
    data: {},
  } as ResearchRunEvent
}

/** A frame as the server delivers it: with the sequence delivered before it. */
function chained(
  sequence: number,
  prevSequence: number,
  type = 'inqtrix.agent.activity',
): ResearchRunEvent {
  return { ...event(sequence, type), prev_sequence: prevSequence }
}

const instantSleep: NonNullable<RunEventChannelDeps['sleep']> = () =>
  Promise.resolve()

describe('subscribeRunEventsWithFallback', () => {
  it('stays on SSE when the stream ends with a terminal event', async () => {
    const seen: number[] = []
    const transports: RunEventTransport[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver) => {
        deliver(event(1))
        deliver(event(2, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onEvent: (e) => seen.push(e.sequence),
      onTransportChange: (t) => transports.push(t),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    expect(seen).toEqual([1, 2])
    expect(transports).toEqual(['sse'])
  })

  it('degrades to polling after an SSE failure and resumes at the last sequence', async () => {
    const seen: number[] = []
    const transports: RunEventTransport[] = []
    const polledAfter: (number | null)[] = []
    let sseAttempts = 0
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver) => {
        sseAttempts += 1
        deliver(event(1))
        deliver(event(2))
        throw new Error('proxy cut the stream')
      },
      pollOnce: async (after) => {
        polledAfter.push(after)
        return {
          events: [event(3), event(4, 'inqtrix.run.completed')],
          terminal: true,
        }
      },
      onEvent: (e) => seen.push(e.sequence),
      onTransportChange: (t) => transports.push(t),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    expect(sseAttempts).toBe(1)
    // No event lost, no duplicate needed: the poll starts AFTER the
    // last delivered sequence.
    expect(polledAfter).toEqual([2])
    expect(seen).toEqual([1, 2, 3, 4])
    expect(transports).toEqual(['sse', 'polling'])
  })

  it('retries SSE after pollsPerSseRetry polls and switches back on success', async () => {
    const transports: RunEventTransport[] = []
    const seen: number[] = []
    let sseAttempts = 0
    let polls = 0
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver) => {
        sseAttempts += 1
        if (sseAttempts === 1) throw new Error('down')
        deliver(event(10, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        polls += 1
        return { events: [event(polls)], terminal: false }
      },
      onEvent: (e) => seen.push(e.sequence),
      onTransportChange: (t) => transports.push(t),
      signal: new AbortController().signal,
      pollsPerSseRetry: 2,
      sleep: instantSleep,
    })
    expect(sseAttempts).toBe(2)
    expect(polls).toBe(2)
    expect(seen).toEqual([1, 2, 10])
    expect(transports).toEqual(['polling', 'sse'])
  })

  it('treats a clean SSE end WITHOUT terminal as a transport cut', async () => {
    const transports: RunEventTransport[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async () => ({ sawTerminal: false }),
      pollOnce: async () => ({
        events: [event(1, 'inqtrix.run.completed')],
        terminal: true,
      }),
      onEvent: () => undefined,
      onTransportChange: (t) => transports.push(t),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    expect(transports).toEqual(['polling'])
  })

  it('aborts a stream that never produces activity and falls back to polling', async () => {
    const transports: RunEventTransport[] = []
    let attemptAborted = false
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, _deliver, attempt) =>
        new Promise((_resolve, reject) => {
          attempt.signal.addEventListener('abort', () => {
            attemptAborted = true
            reject(attempt.signal.reason)
          }, { once: true })
        }),
      pollOnce: async () => ({
        events: [event(1, 'inqtrix.run.completed')],
        terminal: true,
      }),
      onEvent: () => undefined,
      onTransportChange: (transport) => transports.push(transport),
      signal: new AbortController().signal,
      firstActivityTimeoutMs: 1,
      sleep: instantSleep,
    })
    expect(attemptAborted).toBe(true)
    expect(transports).toEqual(['polling'])
  })

  it('falls back after an active stream stalls and polls after the last sequence', async () => {
    const transports: RunEventTransport[] = []
    const polledAfter: Array<number | null> = []
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver, attempt) => {
        deliver(event(7))
        return new Promise((_resolve, reject) => {
          attempt.signal.addEventListener(
            'abort',
            () => reject(attempt.signal.reason),
            { once: true },
          )
        })
      },
      pollOnce: async (after) => {
        polledAfter.push(after)
        return {
          events: [event(8, 'inqtrix.run.completed')],
          terminal: true,
        }
      },
      onEvent: () => undefined,
      onTransportChange: (transport) => transports.push(transport),
      signal: new AbortController().signal,
      inactivityTimeoutMs: 1,
      sleep: instantSleep,
    })
    expect(polledAfter).toEqual([7])
    expect(transports).toEqual(['sse', 'polling'])
  })

  it('treats a comment heartbeat as real SSE activity', async () => {
    const transports: RunEventTransport[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, _deliver, attempt) => {
        attempt.onActivity()
        return new Promise((_resolve, reject) => {
          attempt.signal.addEventListener(
            'abort',
            () => reject(attempt.signal.reason),
            { once: true },
          )
        })
      },
      pollOnce: async () => ({
        events: [event(1, 'inqtrix.run.completed')],
        terminal: true,
      }),
      onEvent: () => undefined,
      onTransportChange: (transport) => transports.push(transport),
      signal: new AbortController().signal,
      inactivityTimeoutMs: 1,
      sleep: instantSleep,
    })
    expect(transports).toEqual(['sse', 'polling'])
  })

  it('keeps reporting polling while a reconnect has no activity', async () => {
    const transports: RunEventTransport[] = []
    let attempts = 0
    let polls = 0
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, _deliver, attempt) => {
        attempts += 1
        if (attempts === 1) throw new Error('down')
        return new Promise((_resolve, reject) => {
          attempt.signal.addEventListener(
            'abort',
            () => reject(attempt.signal.reason),
            { once: true },
          )
        })
      },
      pollOnce: async () => {
        polls += 1
        return {
          events: polls === 2 ? [event(2, 'inqtrix.run.completed')] : [],
          terminal: polls === 2,
        }
      },
      onEvent: () => undefined,
      onTransportChange: (transport) => transports.push(transport),
      signal: new AbortController().signal,
      firstActivityTimeoutMs: 1,
      pollsPerSseRetry: 1,
      sleep: instantSleep,
    })
    expect(attempts).toBe(2)
    expect(transports).toEqual(['polling'])
  })

  it('stops promptly on abort while polling', async () => {
    const controller = new AbortController()
    let polls = 0
    await subscribeRunEventsWithFallback({
      streamSse: async () => {
        throw new Error('down')
      },
      pollOnce: async () => {
        polls += 1
        controller.abort()
        return { events: [], terminal: false }
      },
      onEvent: () => undefined,
      signal: controller.signal,
      sleep: instantSleep,
    })
    expect(polls).toBe(1)
  })

  it('does not open a stream when the parent signal is already aborted', async () => {
    const controller = new AbortController()
    controller.abort()
    let attempts = 0
    await subscribeRunEventsWithFallback({
      streamSse: async () => {
        attempts += 1
        return { sawTerminal: false }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onEvent: () => undefined,
      signal: controller.signal,
      sleep: instantSleep,
    })
    expect(attempts).toBe(0)
  })
})

describe('replay/live boundary (history batching)', () => {
  it('buffers frames before the inqtrix.stream.live marker as ONE history batch', async () => {
    const history: number[][] = []
    const live: number[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver) => {
        deliver(event(1))
        deliver(event(2))
        deliver(event(3, 'inqtrix.stream.live'))
        deliver(event(4))
        deliver(event(5, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onEvent: (e) => live.push(e.sequence),
      onHistory: (events) => history.push(events.map((e) => e.sequence)),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    // The marker itself is transport state and reaches neither channel.
    expect(history).toEqual([[1, 2]])
    expect(live).toEqual([4, 5])
  })

  it('flushes an unfinished catch-up as history when the stream ends before a marker', async () => {
    // Terminal runs end right after their replay and never emit the marker —
    // everything the attempt carried was replay by definition.
    const history: number[][] = []
    const live: number[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver) => {
        deliver(event(1))
        deliver(event(2, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onEvent: (e) => live.push(e.sequence),
      onHistory: (events) => history.push(events.map((e) => e.sequence)),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    expect(history).toEqual([[1, 2]])
    expect(live).toEqual([])
  })

  it('treats the first polling page as history and later pages as live', async () => {
    const history: number[][] = []
    const live: number[] = []
    let polls = 0
    await subscribeRunEventsWithFallback({
      streamSse: async () => {
        throw new Error('kein Stream')
      },
      pollOnce: async () => {
        polls += 1
        if (polls === 1) return { events: [event(1), event(2)], terminal: false }
        return { events: [event(3, 'inqtrix.run.completed')], terminal: true }
      },
      onEvent: (e) => live.push(e.sequence),
      onHistory: (events) => history.push(events.map((e) => e.sequence)),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    expect(history).toEqual([[1, 2]])
    expect(live).toEqual([3])
  })

  it('resumes AFTER buffered history sequences (no re-fetch of flushed replay)', async () => {
    const polledAfter: (number | null)[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver) => {
        deliver(event(7))
        throw new Error('Stream riss nach dem Replay ab')
      },
      pollOnce: async (after) => {
        polledAfter.push(after)
        return { events: [event(8, 'inqtrix.run.completed')], terminal: true }
      },
      onEvent: () => undefined,
      onHistory: () => undefined,
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    // The buffered (then flushed) event 7 advanced the cursor even though it
    // never went through the live path.
    expect(polledAfter).toEqual([7])
  })

  it('falls back to per-event delivery when no onHistory is provided', async () => {
    const seen: number[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver) => {
        deliver(event(1))
        deliver(event(2, 'inqtrix.stream.live'))
        deliver(event(3, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onEvent: (e) => seen.push(e.sequence),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    // Old consumers keep the flat stream; the marker still never leaks.
    expect(seen).toEqual([1, 3])
  })
})

describe('unavailable disposition (share revoked / run deleted)', () => {
  function httpError(status: number): Error {
    const error = new Error(`HTTP ${status}`)
    ;(error as Error & { status: number }).status = status
    return error
  }

  it('ends polling AND the SSE retry on a 404 poll and never rejects', async () => {
    // The revocation shape: the stream dies without a terminal event,
    // the fallback poll answers 404. Retrying would hammer a
    // deliberate, non-disclosing answer.
    let polls = 0
    let sseAttempts = 0
    const unavailable: number[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async () => {
        sseAttempts += 1
        return { sawTerminal: false }
      },
      pollOnce: async () => {
        polls += 1
        throw httpError(404)
      },
      onEvent: () => undefined,
      onUnavailable: (status) => unavailable.push(status),
      signal: new AbortController().signal,
      pollsPerSseRetry: 1,
      sleep: instantSleep,
    })
    expect(unavailable).toEqual([404])
    expect(polls).toBe(1)
    expect(sseAttempts).toBe(1)
  })

  it('treats a 401 poll the same way (global reload already handled it)', async () => {
    const unavailable: number[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async () => ({ sawTerminal: false }),
      pollOnce: async () => {
        throw httpError(401)
      },
      onEvent: () => undefined,
      onUnavailable: (status) => unavailable.push(status),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    expect(unavailable).toEqual([401])
  })

  it('still rejects loudly on a non-availability poll failure', async () => {
    // A genuine outage (500, network) keeps the documented loud path:
    // reclassifying it as "unavailable" would hide a real incident.
    await expect(subscribeRunEventsWithFallback({
      streamSse: async () => ({ sawTerminal: false }),
      pollOnce: async () => {
        throw httpError(500)
      },
      onEvent: () => undefined,
      onUnavailable: () => {
        throw new Error('must not classify a 500 as unavailable')
      },
      signal: new AbortController().signal,
      sleep: instantSleep,
    })).rejects.toThrow('HTTP 500')
  })
})

describe('parked runs poll instead of holding a stream', () => {
  it('never opens a stream while the run is parked', async () => {
    // The regression: a parked run's SSE stream held one of the
    // browser's six connections per origin. With two agent runs open,
    // approval gates never rendered and even /api/auth/session hung.
    const streamSse = vi.fn()
    const pollOnce = vi
      .fn()
      .mockResolvedValue({ events: [], terminal: true })
    await subscribeRunEventsWithFallback({
      onEvent: () => undefined,
      pollOnce,
      preferPolling: () => true,
      signal: new AbortController().signal,
      streamSse,
    })
    expect(streamSse).not.toHaveBeenCalled()
    expect(pollOnce).toHaveBeenCalled()
  })

  it('returns to the stream as soon as the run wakes', async () => {
    let parked = true
    const streamSse = vi
      .fn()
      .mockResolvedValue({ sawTerminal: true })
    const pollOnce = vi.fn().mockImplementation(async () => {
      parked = false
      return { events: [], terminal: false }
    })
    await subscribeRunEventsWithFallback({
      onEvent: () => undefined,
      pollOnce,
      preferPolling: () => parked,
      signal: new AbortController().signal,
      sleep: async () => undefined,
      streamSse,
    })
    // One poll noticed the wake-up; the stream took over immediately
    // instead of waiting out the outage retry budget.
    expect(pollOnce).toHaveBeenCalledTimes(1)
    expect(streamSse).toHaveBeenCalledTimes(1)
  })

  it('keeps the full retry budget when polling after an OUTAGE', async () => {
    // Not parked: a flaky network must not be hammered with reconnects.
    const streamSse = vi
      .fn()
      .mockRejectedValueOnce(new Error('stream tot'))
      .mockResolvedValue({ sawTerminal: true })
    let polls = 0
    const pollOnce = vi.fn().mockImplementation(async () => {
      polls += 1
      return { events: [], terminal: polls > 12 }
    })
    await subscribeRunEventsWithFallback({
      onEvent: () => undefined,
      pollOnce,
      pollsPerSseRetry: 3,
      preferPolling: () => false,
      signal: new AbortController().signal,
      sleep: async () => undefined,
      streamSse,
    })
    expect(pollOnce).toHaveBeenCalledTimes(3)
  })
})

describe('a parked run is not a limited connection', () => {
  it('does not report a run as polling when it is parked from the start', async () => {
    // A reload or a shared view opens a run that already waits for a person.
    // Polling is the plan there, and the hint "live connection limited" was
    // wrong: nothing is limited, the run has nothing to send.
    const transports: RunEventTransport[] = []
    await subscribeRunEventsWithFallback({
      onEvent: () => undefined,
      onTransportChange: (transport) => transports.push(transport),
      pollOnce: async () => ({ events: [], terminal: true }),
      preferPolling: () => true,
      signal: new AbortController().signal,
      sleep: instantSleep,
      streamSse: async () => ({ sawTerminal: true }),
    })
    expect(transports).toEqual(['parked'])
  })

  it('reports the real outage once the woken run cannot stream', async () => {
    let parked = true
    const transports: RunEventTransport[] = []
    let polls = 0
    await subscribeRunEventsWithFallback({
      onEvent: () => undefined,
      onTransportChange: (transport) => transports.push(transport),
      pollOnce: async () => {
        polls += 1
        parked = false
        return { events: [], terminal: polls > 1 }
      },
      preferPolling: () => parked,
      signal: new AbortController().signal,
      sleep: instantSleep,
      streamSse: async () => {
        throw new Error('stream tot')
      },
    })
    expect(transports).toEqual(['parked', 'polling'])
  })

  it('ends the outage hint when a run on the fallback parks', async () => {
    let parked = false
    const transports: RunEventTransport[] = []
    let polls = 0
    await subscribeRunEventsWithFallback({
      onEvent: () => undefined,
      onTransportChange: (transport) => transports.push(transport),
      pollOnce: async () => {
        polls += 1
        parked = true
        return { events: [], terminal: polls > 1 }
      },
      pollsPerSseRetry: 1,
      preferPolling: () => parked,
      signal: new AbortController().signal,
      sleep: instantSleep,
      streamSse: async () => {
        throw new Error('stream tot')
      },
    })
    expect(transports).toEqual(['polling', 'parked'])
  })

  it('still rejects loudly when the poll of a parked run fails', async () => {
    // The outage while parked: nothing may swallow it because the run is
    // parked. The caller turns this rejection into a visible run error; while
    // the channel rides the outage out, the polling hint shows it.
    const transports: RunEventTransport[] = []
    await expect(subscribeRunEventsWithFallback({
      onEvent: () => undefined,
      onTransportChange: (transport) => transports.push(transport),
      pollOnce: async () => {
        throw Object.assign(new Error('HTTP 500'), { status: 500 })
      },
      preferPolling: () => true,
      signal: new AbortController().signal,
      sleep: instantSleep,
      streamSse: async () => ({ sawTerminal: true }),
    })).rejects.toThrow('HTTP 500')
    expect(transports).toEqual(['parked', 'polling'])
  })
})

describe('a parked run waits for a wake-up, not for a polling cadence', () => {
  it('polls nothing for a minute without an invalidation and exactly once after one', async () => {
    vi.useFakeTimers()
    try {
      const controller = new AbortController()
      let polls = 0
      let wake = () => undefined as void
      const run = subscribeRunEventsWithFallback({
        onEvent: () => undefined,
        parkedWake: (signal) => new Promise<void>((resolve) => {
          wake = resolve
          signal.addEventListener('abort', () => resolve(), { once: true })
        }),
        pollOnce: async () => {
          polls += 1
          return { events: [], terminal: false }
        },
        preferPolling: () => true,
        signal: controller.signal,
        sleep: (ms, signal) => new Promise<void>((resolve) => {
          const timer = setTimeout(resolve, ms)
          signal.addEventListener('abort', () => {
            clearTimeout(timer)
            resolve()
          }, { once: true })
        }),
        streamSse: async () => {
          throw new Error('a parked run holds no stream')
        },
      })
      await vi.advanceTimersByTimeAsync(0)
      // Its first page after the start, then nothing while nothing happens.
      expect(polls).toBe(1)
      await vi.advanceTimersByTimeAsync(60_000)
      expect(polls).toBe(1)
      // A runs invalidation: one look after the last sequence.
      wake()
      await vi.advanceTimersByTimeAsync(0)
      expect(polls).toBe(2)
      // The safety look after two quiet minutes.
      await vi.advanceTimersByTimeAsync(120_000)
      expect(polls).toBe(3)
      controller.abort()
      await run
    } finally {
      vi.useRealTimers()
    }
  })
})

describe('a brief outage is ridden out, a lasting one is reported', () => {
  const networkCut = () => new TypeError('Load failed')

  it('keeps following a running run through a few failed polls', async () => {
    // A few seconds without network must not end the subscription of a
    // running run: its row would show an error until a reload although the
    // run goes on.
    let polls = 0
    const waits: number[] = []
    const received: number[] = []
    const transports: RunEventTransport[] = []
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    await subscribeRunEventsWithFallback({
      streamSse: async () => ({ sawTerminal: false }),
      pollOnce: async () => {
        polls += 1
        if (polls <= 2) throw networkCut()
        return { events: [event(4, 'inqtrix.run.completed')], terminal: true }
      },
      onEvent: (delivered) => received.push(delivered.sequence ?? -1),
      onHistory: (events) => received.push(...events.map((item) => item.sequence ?? -1)),
      onTransportChange: (transport) => transports.push(transport),
      signal: new AbortController().signal,
      pollIntervalMs: 3_000,
      sleep: async (ms) => { waits.push(ms) },
    })
    warn.mockRestore()
    expect(received).toEqual([4])
    expect(polls).toBe(3)
    expect(waits).toEqual([3_000, 6_000])
    expect(transports).toEqual(['polling'])
  })

  it('starts the budget and the wait afresh after a poll that answers', async () => {
    // Two short outages are two outages, not one long one: the second must
    // not inherit the failures and the longer wait of the first.
    const answers = ['cut', 'cut', 'ok', 'cut', 'cut', 'done']
    let polls = 0
    const waits: number[] = []
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    await subscribeRunEventsWithFallback({
      streamSse: async () => ({ sawTerminal: false }),
      pollOnce: async () => {
        const answer = answers[polls]
        polls += 1
        if (answer === 'cut') throw networkCut()
        return answer === 'done'
          ? { events: [event(5, 'inqtrix.run.completed')], terminal: true }
          : { events: [event(4, 'inqtrix.progress.message')], terminal: false }
      },
      onEvent: () => undefined,
      signal: new AbortController().signal,
      maxOutagePolls: 2,
      pollIntervalMs: 3_000,
      sleep: async (ms) => { waits.push(ms) },
    })
    warn.mockRestore()
    expect(polls).toBe(6)
    expect(waits).toEqual([3_000, 6_000, 3_000, 3_000, 6_000])
  })

  it('reports an outage that outlasts the budget loudly', async () => {
    let polls = 0
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    await expect(subscribeRunEventsWithFallback({
      streamSse: async () => ({ sawTerminal: false }),
      pollOnce: async () => {
        polls += 1
        throw networkCut()
      },
      onEvent: () => undefined,
      signal: new AbortController().signal,
      maxOutagePolls: 3,
      sleep: instantSleep,
    })).rejects.toThrow('Load failed')
    warn.mockRestore()
    expect(polls).toBe(4)
  })

  it('does not ask again where no retry can change the answer', async () => {
    let polls = 0
    await expect(subscribeRunEventsWithFallback({
      streamSse: async () => ({ sawTerminal: false }),
      pollOnce: async () => {
        polls += 1
        throw Object.assign(new Error('HTTP 400'), { status: 400 })
      },
      onEvent: () => undefined,
      signal: new AbortController().signal,
      sleep: instantSleep,
    })).rejects.toThrow('HTTP 400')
    expect(polls).toBe(1)
  })
})

describe('the frame chain', () => {
  it('drops a duplicate before it checks the chain', async () => {
    const seen: number[] = []
    const streamSse = vi.fn(async (
      _after: number | null,
      deliver: (delivered: ResearchRunEvent) => void,
    ) => {
      deliver(chained(1, 0))
      deliver(chained(2, 1))
      // A stale copy whose predecessor lies beyond the last sequence: a
      // duplicate first, so it never reads as a gap.
      deliver(chained(2, 7))
      deliver(chained(3, 2, 'inqtrix.run.completed'))
      return { sawTerminal: true }
    })
    await subscribeRunEventsWithFallback({
      streamSse,
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onEvent: (delivered) => seen.push(delivered.sequence),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    expect(seen).toEqual([1, 2, 3])
    expect(streamSse).toHaveBeenCalledTimes(1)
  })

  it('reloads a broken chain once, from the last sequence', async () => {
    const afters: (number | null)[] = []
    const seen: number[] = []
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    await subscribeRunEventsWithFallback({
      streamSse: async (after, deliver) => {
        afters.push(after)
        if (afters.length === 1) {
          deliver(chained(1, 0))
          deliver(chained(3, 2))
          deliver(chained(4, 3, 'inqtrix.run.completed'))
          return { sawTerminal: true }
        }
        deliver(chained(2, 1))
        deliver(chained(3, 2))
        deliver(chained(4, 3, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onEvent: (delivered) => seen.push(delivered.sequence),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    const warnings = warn.mock.calls.length
    warn.mockRestore()
    expect(afters).toEqual([null, 1])
    expect(seen).toEqual([1, 2, 3, 4])
    expect(warnings).toBe(0)
  })

  it('resets from the summary when the reload breaks again, instead of reloading in a loop', async () => {
    const afters: (number | null)[] = []
    const seen: number[] = []
    let resets = 0
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    await subscribeRunEventsWithFallback({
      streamSse: async (after, deliver) => {
        afters.push(after)
        // Bounds a client that would reload forever: the fifth attempt ends the run cleanly.
        if (afters.length >= 5) {
          deliver(chained((after ?? 0) + 1, after ?? 0, 'inqtrix.run.completed'))
          return { sawTerminal: true }
        }
        // A server that keeps losing frame 2.
        if (after === null) deliver(chained(1, 0))
        deliver(chained(3, 2))
        deliver(chained(4, 3, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onChainReset: () => {
        resets += 1
      },
      onEvent: (delivered) => seen.push(delivered.sequence),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    const warnings = warn.mock.calls.length
    warn.mockRestore()
    expect(afters).toEqual([null, 1])
    expect(resets).toBe(1)
    expect(warnings).toBe(1)
    expect(seen).toEqual([1, 3, 4])
  })

  // A viewer that falls too far behind its run gets a gap frame and its
  // stream ends: it resumes from its last sequence at once, quietly, and
  // never shows the polling fallback for it.
  it('resumes quietly from the last sequence when the server ends the stream with a gap frame', async () => {
    const afters: (number | null)[] = []
    const seen: number[] = []
    const transports: string[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async (after, deliver) => {
        afters.push(after)
        if (afters.length === 1) {
          deliver(chained(1, 0))
          deliver(chained(2, 1))
          deliver({ type: 'inqtrix.stream.gap', run_id: 'run-1', scope: 'durable', after: 2 } as unknown as ResearchRunEvent)
          return { sawTerminal: false }
        }
        deliver(chained(3, 2))
        deliver(chained(4, 3, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onEvent: (delivered) => seen.push(delivered.sequence),
      onTransportChange: (transport) => transports.push(transport),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    expect(afters).toEqual([null, 2])
    expect(seen).toEqual([1, 2, 3, 4])
    expect(transports).not.toContain('polling')
  })

  // A gap of live text ends nothing: the stream goes on, and the gap reaches
  // the run, which drops the live text of that one attempt.
  it('hands a live gap on to the run and keeps its stream', async () => {
    const afters: (number | null)[] = []
    const seen: string[] = []
    const liveGap = {
      type: 'inqtrix.stream.gap', run_id: 'run-1', scope: 'live',
      message: { message_id: 'msg_1', attempt: 1 }, requested_ordinal: 2, earliest_ordinal: 2,
    } as unknown as ResearchRunEvent
    await subscribeRunEventsWithFallback({
      streamSse: async (after, deliver) => {
        afters.push(after)
        // A second stream would mean the gap ended the first: it ends the run
        // at once, so that such a stream can never loop.
        if (afters.length > 1) {
          deliver(chained(2, after ?? 0, 'inqtrix.run.completed'))
          return { sawTerminal: true }
        }
        deliver(chained(1, 0))
        deliver({ type: 'inqtrix.stream.live', run_id: 'run-1' } as unknown as ResearchRunEvent)
        deliver(liveGap)
        deliver(chained(2, 1, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      onEvent: (delivered) => seen.push(delivered.type),
      onHistory: (events) => seen.push(...events.map((delivered) => delivered.type)),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    expect(afters).toEqual([null])
    expect(seen).toEqual(['inqtrix.agent.activity', 'inqtrix.stream.gap', 'inqtrix.run.completed'])
  })

  it('reloads a broken polling page once, at once, from the last sequence', async () => {
    const polledAfter: (number | null)[] = []
    const waits: number[] = []
    const seen: number[] = []
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    await subscribeRunEventsWithFallback({
      streamSse: async () => {
        throw new Error('kein Stream')
      },
      pollOnce: async (after) => {
        polledAfter.push(after)
        if (polledAfter.length === 1) {
          return { events: [chained(1, 0), chained(3, 2)], terminal: false }
        }
        return {
          events: [chained(2, 1), chained(3, 2), chained(4, 3, 'inqtrix.run.completed')],
          terminal: true,
        }
      },
      onEvent: (delivered) => seen.push(delivered.sequence),
      signal: new AbortController().signal,
      sleep: async (ms) => {
        waits.push(ms)
      },
    })
    warn.mockRestore()
    expect(polledAfter).toEqual([null, 1])
    expect(waits).toEqual([])
    expect(seen).toEqual([1, 2, 3, 4])
  })

  it('follows has_more at once and keeps every such page as history', async () => {
    const history: number[][] = []
    const live: number[] = []
    const waits: number[] = []
    let polls = 0
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    await subscribeRunEventsWithFallback({
      streamSse: async () => {
        throw new Error('kein Stream')
      },
      pollOnce: async () => {
        polls += 1
        if (polls === 1) {
          return { events: [chained(1, 0), chained(2, 1)], terminal: false, hasMore: true }
        }
        if (polls === 2) return { events: [chained(3, 2)], terminal: false, hasMore: false }
        return { events: [chained(4, 3, 'inqtrix.run.completed')], terminal: true }
      },
      onEvent: (delivered) => live.push(delivered.sequence),
      onHistory: (events) => history.push(events.map((delivered) => delivered.sequence)),
      signal: new AbortController().signal,
      sleep: async (ms) => {
        waits.push(ms)
      },
    })
    warn.mockRestore()
    expect(history).toEqual([[1, 2], [3]])
    expect(live).toEqual([4])
    expect(waits).toEqual([3000])
  })
})

describe('the event contract of the stream', () => {
  /** The marker as the server sends it: no sequence, and the version it speaks. */
  function liveMarker(version?: number): ResearchRunEvent {
    return {
      type: 'inqtrix.stream.live',
      run_id: 'run_1',
      ...(version === undefined ? {} : { event_contract_version: version }),
    } as unknown as ResearchRunEvent
  }

  /** A page with an open draft: it compares and stops frames, but never reloads here. */
  function contractGate() {
    return createEventContractGate({
      hasUnsentDraft: () => true,
      reload: () => undefined,
      storage: () => ({ getItem: () => null, setItem: () => undefined }),
    })
  }

  it('applies no frame of a stream whose marker names another version, its replay included', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    const contract = contractGate()
    const history: number[][] = []
    const live: number[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver) => {
        deliver(chained(1, 0))
        deliver(chained(2, 1))
        deliver(liveMarker(EVENT_CONTRACT_VERSION + 1))
        deliver(chained(3, 2))
        deliver(chained(4, 3, 'inqtrix.run.completed'))
        return { sawTerminal: true }
      },
      pollOnce: async () => {
        throw new Error('must not poll')
      },
      contract,
      onEvent: (delivered) => live.push(delivered.sequence),
      onHistory: (events) => history.push(events.map((delivered) => delivered.sequence)),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    warn.mockRestore()
    expect(contract.appliesFrames()).toBe(false)
    expect(history).toEqual([])
    expect(live).toEqual([])
  })

  it('applies no frame, streamed or polled, once the capabilities named another version', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    const contract = contractGate()
    contract.compare(EVENT_CONTRACT_VERSION + 1)
    const seen: number[] = []
    const polledAfter: (number | null)[] = []
    await subscribeRunEventsWithFallback({
      streamSse: async (_after, deliver) => {
        deliver(chained(1, 0))
        throw new Error('Stream riss ab')
      },
      pollOnce: async (after) => {
        polledAfter.push(after)
        return { events: [chained(2, 1), chained(3, 2, 'inqtrix.run.completed')], terminal: true }
      },
      contract,
      onEvent: (delivered) => seen.push(delivered.sequence),
      onHistory: (events) => seen.push(...events.map((delivered) => delivered.sequence)),
      signal: new AbortController().signal,
      sleep: instantSleep,
    })
    warn.mockRestore()
    expect(seen).toEqual([])
    // The cursor still moves, so the run is not read again from its start.
    expect(polledAfter).toEqual([1])
  })

  it('applies every frame when the marker names this version or none', async () => {
    for (const marker of [liveMarker(EVENT_CONTRACT_VERSION), liveMarker()]) {
      const contract = contractGate()
      const history: number[][] = []
      const live: number[] = []
      await subscribeRunEventsWithFallback({
        streamSse: async (_after, deliver) => {
          deliver(chained(1, 0))
          deliver(marker)
          deliver(chained(2, 1, 'inqtrix.run.completed'))
          return { sawTerminal: true }
        },
        pollOnce: async () => {
          throw new Error('must not poll')
        },
        contract,
        onEvent: (delivered) => live.push(delivered.sequence),
        onHistory: (events) => history.push(events.map((delivered) => delivered.sequence)),
        signal: new AbortController().signal,
        sleep: instantSleep,
      })
      expect(history).toEqual([[1]])
      expect(live).toEqual([2])
      expect(contract.appliesFrames()).toBe(true)
    }
  })
})

describe('noteParkedTransition', () => {
  const waiting = (status: string): ResearchRunEvent => ({
    created_at: 0,
    data: { status },
    run_id: 'run_1',
    sequence: 1,
    type: 'inqtrix.run.waiting',
  })

  it('parks a run waiting on a human decision', () => {
    const parked = new Set<string>()
    noteParkedTransition(parked, waiting('waiting_for_approval'))
    expect(parked.has('run_1')).toBe(true)
    parked.clear()
    noteParkedTransition(parked, waiting('waiting_for_input'))
    expect(parked.has('run_1')).toBe(true)
  })

  it('does NOT park a parent waiting for its children', () => {
    // Its children stream THROUGH this connection: closing it would
    // blind the surface exactly while a delegated run does the work.
    const parked = new Set<string>()
    noteParkedTransition(parked, waiting('waiting_for_children'))
    expect(parked.has('run_1')).toBe(false)
  })

  it('unparks the moment the run wakes', () => {
    const parked = new Set(['run_1'])
    noteParkedTransition(parked, {
      data: {},
      run_id: 'run_1',
      type: 'inqtrix.run.resumed',
    })
    expect(parked.has('run_1')).toBe(false)
  })

  it('unparks on every terminal end', () => {
    for (const type of [
      'inqtrix.run.completed',
      'inqtrix.run.failed',
      'inqtrix.run.cancelled',
    ]) {
      const parked = new Set(['run_1'])
      noteParkedTransition(parked, {
        data: {},
        run_id: 'run_1',
        type,
      })
      expect(parked.has('run_1'), type).toBe(false)
    }
  })

  it('ignores ordinary progress events', () => {
    const parked = new Set(['run_1'])
    noteParkedTransition(parked, event(4))
    expect(parked.has('run_1')).toBe(true)
  })
})
