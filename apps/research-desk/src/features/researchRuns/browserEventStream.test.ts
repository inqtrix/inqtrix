import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { bundledEventStreamPath } from '@/api/inqtrixClient'
import {
  createBrowserEventStream,
  type BrowserEventStream,
  type BundledConnect,
  type EventFrame,
} from './browserEventStream'
import { applyAnswerFrame, type LiveAnswer } from './liveFrames'
import { sharedRunStream, subscribeRunEventsWithFallback } from './runEventChannel'

type Response = {
  closed: boolean
  /** The server ends the response. */
  end: () => void
  push: (frame: EventFrame) => void
  subscriptions: Map<string, number | null>
  tab: string
}

/** One browser: its Web Locks, its BroadcastChannels and the event stream
 * responses its tabs open. */
function fakeBrowser() {
  const holders = new Set<string>()
  const queues = new Map<string, Array<() => void>>()
  const grantNext = (name: string) => {
    const next = queues.get(name)?.shift()
    if (next) next()
    else holders.delete(name)
  }
  const locks = {
    request(name: string, options: { signal?: AbortSignal }, callback: (lock: unknown) => Promise<void>) {
      return new Promise<void>((resolve, reject) => {
        const grant = () => {
          options.signal?.removeEventListener('abort', cancel)
          holders.add(name)
          void Promise.resolve()
            .then(callback)
            .then(resolve, reject)
            .finally(() => grantNext(name))
        }
        const cancel = () => {
          const queue = queues.get(name) ?? []
          const index = queue.indexOf(grant)
          if (index >= 0) queue.splice(index, 1)
          reject(new DOMException('The lock request was aborted.', 'AbortError'))
        }
        if (!holders.has(name)) {
          grant()
          return
        }
        options.signal?.addEventListener('abort', cancel, { once: true })
        queues.set(name, [...(queues.get(name) ?? []), grant])
      })
    },
  }

  const channels = new Map<string, Set<FakeChannel>>()
  class FakeChannel {
    name: string
    onmessage: ((event: MessageEvent) => void) | null = null
    constructor(name: string) {
      this.name = name
      channels.set(name, new Set([...(channels.get(name) ?? []), this]))
    }
    postMessage(message: unknown) {
      const copy = structuredClone(message)
      for (const peer of channels.get(this.name) ?? []) {
        if (peer === this) continue
        queueMicrotask(() => {
          if (channels.get(peer.name)?.has(peer)) peer.onmessage?.({ data: copy } as MessageEvent)
        })
      }
    }
    close() {
      channels.get(this.name)?.delete(this)
    }
  }

  const responses: Response[] = []
  const connectFor = (tab: string): BundledConnect => (subscriptions, { onFrame, signal }) =>
    new Promise<void>((resolve, reject) => {
      const response: Response = {
        closed: false,
        end: () => {
          response.closed = true
          resolve()
        },
        push: (frame) => {
          if (!response.closed) onFrame(frame)
        },
        subscriptions: new Map(subscriptions),
        tab,
      }
      signal.addEventListener('abort', () => {
        response.closed = true
        reject(new DOMException('The stream was aborted.', 'AbortError'))
      }, { once: true })
      responses.push(response)
    })

  const tab = (label: string, userId = 'user-ada'): BrowserEventStream => {
    const events = createBrowserEventStream({
      connect: connectFor(label),
      locks,
      openChannel: (name) => new FakeChannel(name),
      userId,
      workspaceId: 'ws-1',
    })
    if (!events) throw new Error('no shared stream')
    return events
  }

  return {
    locks,
    open: () => responses.filter((response) => !response.closed),
    /** How many responses the tabs opened so far. */
    opened: () => responses.length,
    tab,
  }
}

function collect(events: BrowserEventStream, stream: string, after: number | null) {
  const frames: EventFrame[] = []
  const controller = new AbortController()
  const done = events.follow(stream, after, {
    onFrame: (frame) => frames.push(frame),
    signal: controller.signal,
  })
  return { controller, done, frames }
}

function runFrame(runId: string, sequence: number, type = 'inqtrix.agent.activity'): EventFrame {
  return {
    data: { created_at: sequence, data: {}, prev_sequence: sequence - 1, run_id: runId, sequence, type },
    event: type,
    id: null,
    stream: `run:${runId}`,
  }
}

function liveMarker(runId: string): EventFrame {
  return {
    data: { run_id: runId, type: 'inqtrix.stream.live' },
    event: 'inqtrix.stream.live',
    id: null,
    stream: `run:${runId}`,
  }
}

function userFrame(event: string, data: Record<string, unknown>, id: string | null = null): EventFrame {
  return { data, event, id, stream: 'user' }
}

const ANSWER_PARTS = ['Eins ', 'zwei ', 'drei ', 'vier ', 'fünf']

/** The frame of part *ordinal* of the one message the run writes: transient,
 * named, without a sequence. */
function answerFrame(runId: string, ordinal: number): EventFrame {
  const offset = new TextEncoder().encode(ANSWER_PARTS.slice(0, ordinal).join('')).byteLength
  return {
    data: {
      attempt: 1,
      data: {
        after_sequence: 1,
        delta: ANSWER_PARTS[ordinal],
        message: { attempt: 1, message_id: 'msg_1' },
        offset,
        ordinal,
        received_at: 1,
        ...(ordinal === ANSWER_PARTS.length - 1 ? { turn_outcome: 'answer' } : {}),
      },
      run_id: runId,
      segment_id: 'seg_1',
      type: 'inqtrix.answer.delta',
    },
    event: 'inqtrix.answer.delta',
    id: null,
    stream: `run:${runId}`,
  }
}

function liveGapFrame(runId: string): EventFrame {
  return {
    data: {
      earliest_ordinal: 2,
      message: { attempt: 1, message_id: 'msg_1' },
      requested_ordinal: 2,
      run_id: runId,
      scope: 'live',
      type: 'inqtrix.stream.gap',
    },
    event: 'inqtrix.stream.gap',
    id: null,
    stream: `run:${runId}`,
  }
}

/** Lets announcements, the settling of a change and the reconnect happen. */
const settle = () => vi.advanceTimersByTimeAsync(200)

beforeEach(() => {
  vi.useFakeTimers()
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('one event stream per browser and user', () => {
  it('opens one stream for two tabs', async () => {
    const browser = fakeBrowser()
    const first = browser.tab('A')
    const second = browser.tab('B')
    first.start()
    second.start()
    collect(first, 'run:run-1', 0)
    collect(second, 'run:run-2', 5)
    await settle()

    expect(browser.open()).toHaveLength(1)
  })

  it('names the subscriptions of both tabs in its request', async () => {
    const browser = fakeBrowser()
    const first = browser.tab('A')
    const second = browser.tab('B')
    first.start()
    second.start()
    collect(first, 'run:run-1', 0)
    collect(second, 'run:run-2', 5)
    collect(second, 'user', 41)
    await settle()

    const [response] = browser.open()
    expect(Object.fromEntries(response.subscriptions)).toEqual({
      'run:run-1': 0,
      'run:run-2': 5,
      user: 41,
    })
    expect(bundledEventStreamPath(new Map<string, number | null>([
      ['run:run-1', 0],
      ['run:run-2', 5],
      ['job:job-1', 2],
      ['user', 41],
    ]))).toBe('/v1/events/stream?runs=run-1:0,run-2:5&jobs=job-1:2&user_after=41')
  })

  it('hands a frame only to the tab that follows its subscription', async () => {
    const browser = fakeBrowser()
    const first = browser.tab('A')
    const second = browser.tab('B')
    first.start()
    second.start()
    const leading = collect(first, 'run:run-1', 0)
    const following = collect(second, 'run:run-2', 0)
    await settle()

    browser.open()[0].push(runFrame('run-2', 1))
    await vi.advanceTimersByTimeAsync(10)

    expect(following.frames.map((frame) => frame.data.sequence)).toEqual([1])
    expect(leading.frames).toEqual([])
  })

  it('hands a tab that joins a running run every frame from its own cursor, once and in order', async () => {
    const browser = fakeBrowser()
    const first = browser.tab('A')
    const second = browser.tab('B')
    first.start()
    second.start()
    const leading = collect(first, 'run:run-1', 0)
    await settle()
    const [early] = browser.open()
    for (const sequence of [1, 2, 3, 4, 5]) early.push(runFrame('run-1', sequence))
    await vi.advanceTimersByTimeAsync(10)

    // The second tab learns of the run while its frames already flow, and
    // three more arrive before the leader connects again for it.
    const seen: number[] = []
    let resets = 0
    // A broken chain ends the attempt and starts another one.
    let attempts = 0
    const shared = sharedRunStream(second, 'run-1')
    const run = subscribeRunEventsWithFallback({
      onChainReset: () => { resets += 1 },
      onEvent: (event) => seen.push(event.sequence),
      onHistory: (events) => seen.push(...events.map((event) => event.sequence)),
      pollOnce: async () => {
        throw new Error('the run must not poll')
      },
      signal: new AbortController().signal,
      streamSse: (after, deliver, attempt) => {
        attempts += 1
        return shared(after, deliver, attempt)
      },
    })
    await vi.advanceTimersByTimeAsync(10)
    expect(attempts).toBe(1)
    for (const sequence of [6, 7, 8]) early.push(runFrame('run-1', sequence))
    await settle()

    const [again] = browser.open()
    expect(again.subscriptions.get('run:run-1')).toBe(0)
    for (const sequence of [1, 2, 3, 4, 5, 6, 7, 8]) again.push(runFrame('run-1', sequence))
    again.push(liveMarker('run-1'))
    again.push(runFrame('run-1', 9, 'inqtrix.run.completed'))
    await run

    expect(seen).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9])
    expect(attempts).toBe(1)
    expect(resets).toBe(0)
    const sequences = leading.frames.map((frame) => frame.data.sequence).filter((sequence) => typeof sequence === 'number')
    expect(sequences).toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9])
  })

  it('waits longer each time a response ends after nothing but its ready frame', async () => {
    const browser = fakeBrowser()
    const first = browser.tab('A')
    first.start()
    collect(first, 'user', 41)
    await settle()
    expect(browser.opened()).toBe(1)

    // As when reading the user's invalidations fails: the server sends the ready frame and ends
    // the response. Asking again at once would loop for as long as the failure lasts.
    browser.open()[0].push(userFrame('ready', { cursor: '41', user_id: 'user-ada' }))
    browser.open()[0].end()
    await vi.advanceTimersByTimeAsync(500)
    expect(browser.opened()).toBe(1)
    await vi.advanceTimersByTimeAsync(600)
    expect(browser.opened()).toBe(2)

    browser.open()[0].push(userFrame('ready', { cursor: '41', user_id: 'user-ada' }))
    browser.open()[0].end()
    await vi.advanceTimersByTimeAsync(1_500)
    expect(browser.opened()).toBe(2)
    await vi.advanceTimersByTimeAsync(600)
    expect(browser.opened()).toBe(3)
  })

  it('hands every tab one ready frame of its user, however often the stream connects again', async () => {
    const browser = fakeBrowser()
    const first = browser.tab('A')
    const second = browser.tab('B')
    first.start()
    second.start()
    const leading = collect(first, 'user', 41)
    const following = collect(second, 'user', 41)
    await settle()
    browser.open()[0].push(userFrame('ready', { cursor: '41', user_id: 'user-ada' }))
    await vi.advanceTimersByTimeAsync(10)

    // A new run makes the leader connect again, and that connection starts
    // with a ready frame of its own: no tab reloads its lists for it.
    collect(second, 'run:run-1', 0)
    await settle()
    const [again] = browser.open()
    again.push(userFrame('ready', { cursor: '41', user_id: 'user-ada' }))
    // A ready frame of another user always goes on, so that the page leaves.
    again.push(userFrame('ready', { cursor: '7', user_id: 'user-bert' }))
    await vi.advanceTimersByTimeAsync(10)

    expect(browser.open()).toHaveLength(1)
    expect(leading.frames.map((frame) => frame.data.user_id)).toEqual(['user-ada', 'user-bert'])
    expect(following.frames.map((frame) => frame.data.user_id)).toEqual(['user-ada', 'user-bert'])
  })

  it('hands the stream over without a gap when the leading tab closes', async () => {
    const browser = fakeBrowser()
    const first = browser.tab('A')
    const second = browser.tab('B')
    const third = browser.tab('C')
    first.start()
    second.start()
    third.start()
    const seen: number[] = []
    let resets = 0
    const run = subscribeRunEventsWithFallback({
      onChainReset: () => { resets += 1 },
      onEvent: (event) => seen.push(event.sequence),
      onHistory: (events) => seen.push(...events.map((event) => event.sequence)),
      pollOnce: async () => {
        throw new Error('the run must not poll')
      },
      signal: new AbortController().signal,
      streamSse: sharedRunStream(second, 'run-1'),
    })
    collect(third, 'run:run-2', 7)
    await settle()

    const before = browser.open()
    expect(before.map((response) => response.tab)).toEqual(['A'])
    before[0].push(runFrame('run-1', 1))
    before[0].push(runFrame('run-1', 2))
    before[0].push(liveMarker('run-1'))
    before[0].push(runFrame('run-1', 3))
    await vi.advanceTimersByTimeAsync(10)

    first.close()
    await settle()

    const after = browser.open()
    expect(after.map((response) => response.tab)).toEqual(['B'])
    // Every tab announced its subscriptions again with its own cursor.
    expect(Object.fromEntries(after[0].subscriptions)).toEqual({ 'run:run-1': 3, 'run:run-2': 7 })
    after[0].push(liveMarker('run-1'))
    after[0].push(runFrame('run-1', 4))
    after[0].push(runFrame('run-1', 5, 'inqtrix.run.completed'))
    await run

    expect(seen).toEqual([1, 2, 3, 4, 5])
    expect(resets).toBe(0)
  })

  it('tells a subscription beyond the server\'s limit that it is not served, in the tab that follows it', async () => {
    // The server names at most 64 subscriptions per stream. The 65th was cut
    // without a word: its run waited for frames that never came.
    const browser = fakeBrowser()
    const first = browser.tab('A')
    const second = browser.tab('B')
    first.start()
    second.start()
    const ended = new Map<string, unknown>()
    for (let index = 0; index < 65; index += 1) {
      const stream = `run:run-${index}`
      collect(second, stream, 0).done.then(
        () => ended.set(stream, 'resolved'),
        (error: unknown) => ended.set(stream, error),
      )
    }
    await settle()

    const [response] = browser.open()
    expect(response.subscriptions.size).toBe(64)
    expect(response.subscriptions.has('run:run-64')).toBe(false)
    expect([...ended.keys()]).toEqual(['run:run-64'])
    expect(ended.get('run:run-64')).toMatchObject({ name: 'not_found', status: 404 })
  })

  it('leaves every tab its own streams without Web Locks or BroadcastChannel, said once in the log', () => {
    const info = vi.spyOn(console, 'info').mockImplementation(() => undefined)
    const connect: BundledConnect = async () => undefined
    const { locks } = fakeBrowser()

    expect(createBrowserEventStream({
      connect,
      locks: null,
      openChannel: () => {
        throw new Error('no channel without a lock')
      },
      userId: 'user-ada',
      workspaceId: 'ws-1',
    })).toBeNull()
    expect(createBrowserEventStream({
      connect,
      locks,
      openChannel: null,
      userId: 'user-ada',
      workspaceId: 'ws-1',
    })).toBeNull()
    expect(info).toHaveBeenCalledTimes(1)
  })

  it("never hands one user's frames to the tab of another user in the same browser", async () => {
    const browser = fakeBrowser()
    const ada = browser.tab('A', 'user-ada')
    const bert = browser.tab('B', 'user-bert')
    ada.start()
    bert.start()
    const adas = collect(ada, 'user', null)
    const berts = collect(bert, 'user', null)
    await settle()

    const adaStream = browser.open().find((response) => response.tab === 'A')
    adaStream?.push(userFrame('ready', { cursor: '3', user_id: 'user-ada' }))
    adaStream?.push(userFrame('invalidate', { scope: 'runs' }, '4'))
    await vi.advanceTimersByTimeAsync(10)

    expect(adas.frames.map((frame) => frame.event)).toEqual(['ready', 'invalidate'])
    expect(berts.frames).toEqual([])
    expect(browser.open().map((response) => response.tab).sort()).toEqual(['A', 'B'])
  })

  it('never hands the live text one user reads to the tab of another user of the same run', async () => {
    // A run shared with a second account: each account reads it on a stream
    // of its own, checked by the server for that account.
    const browser = fakeBrowser()
    const ada = browser.tab('A', 'user-ada')
    const bert = browser.tab('B', 'user-bert')
    ada.start()
    bert.start()
    const adas = collect(ada, 'run:run-1', 0)
    const berts = collect(bert, 'run:run-1', 0)
    await settle()

    browser.open().find((response) => response.tab === 'A')?.push(answerFrame('run-1', 0))
    await vi.advanceTimersByTimeAsync(10)

    expect(adas.frames.map((frame) => frame.data.type)).toEqual(['inqtrix.answer.delta'])
    expect(berts.frames).toEqual([])
    expect(browser.open().map((response) => response.tab).sort()).toEqual(['A', 'B'])
  })

  it('hands a gap of live text to every tab of the run and keeps the stream', async () => {
    const browser = fakeBrowser()
    const first = browser.tab('A')
    const second = browser.tab('B')
    first.start()
    second.start()
    const leading = collect(first, 'run:run-1', 0)
    const following = collect(second, 'run:run-1', 0)
    await settle()

    const [response] = browser.open()
    response.push(answerFrame('run-1', 0))
    response.push(liveGapFrame('run-1'))
    await settle()

    for (const tab of [leading, following]) {
      expect(tab.frames.map((frame) => frame.data.type)).toEqual(['inqtrix.answer.delta', 'inqtrix.stream.gap'])
    }
    // The gap ended no response: the leader did not connect again.
    expect(browser.opened()).toBe(1)
    expect(browser.open()).toEqual([response])
  })

  it('hands the live text to a following tab in order, and a reconnect adds no part twice', async () => {
    const browser = fakeBrowser()
    const first = browser.tab('A')
    const second = browser.tab('B')
    const third = browser.tab('C')
    first.start()
    second.start()
    third.start()
    collect(first, 'user', 41)
    await settle()

    // The following tab reads the run through its channel, as the desk does,
    // and puts the live text together.
    const ordinals: number[] = []
    let live: LiveAnswer | undefined
    const run = subscribeRunEventsWithFallback({
      onEvent: (event) => {
        if (event.type !== 'inqtrix.answer.delta') return
        ordinals.push(event.data.ordinal as number)
        live = applyAnswerFrame(live, event.data)
      },
      pollOnce: async () => {
        throw new Error('the run must not poll')
      },
      signal: new AbortController().signal,
      streamSse: sharedRunStream(second, 'run-1'),
    })
    await settle()

    const [before] = browser.open()
    before.push(runFrame('run-1', 1))
    before.push(liveMarker('run-1'))
    for (const ordinal of [0, 1, 2]) before.push(answerFrame('run-1', ordinal))
    await vi.advanceTimersByTimeAsync(10)

    // A third tab follows another run: the leader connects again, and the
    // new response brings the run's newest attempt from its first part on.
    collect(third, 'run:run-2', 0)
    await settle()
    const [again] = browser.open()
    expect(again).not.toBe(before)
    again.push(liveMarker('run-1'))
    for (const ordinal of [0, 1, 2, 3, 4]) again.push(answerFrame('run-1', ordinal))
    again.push(runFrame('run-1', 2, 'inqtrix.run.completed'))
    await run

    expect(ordinals).toEqual([0, 1, 2, 0, 1, 2, 3, 4])
    expect(live?.message?.text).toBe('Eins zwei drei vier fünf')
    expect(live?.message?.outcome).toBe('answer')
  })
})
