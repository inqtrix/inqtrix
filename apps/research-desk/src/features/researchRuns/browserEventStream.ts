/**
 * One event stream per browser and user.
 *
 * HTTP/1.1 tabs share a limited number of connections per origin.
 * Tabs of one user in one workspace share one `GET /v1/events/stream`.
 * a Web Lock named after the workspace and the user picks the tab that holds
 * the stream, the leader, and a BroadcastChannel of the same name carries the
 * rest. Every tab announces its subscriptions there with its cursors (runs,
 * indexing jobs, the user's invalidations); the leader connects for all of them
 * and sends every frame to every tab, and each tab hands a frame only to its
 * own followers of that subscription, whose chain and version checks stay
 * where they are. A new subscription makes the leader connect again, from the
 * cursors. When the leader's tab closes, the next waiting tab gets the lock,
 * every tab announces its subscriptions again with its own cursors, and the
 * new leader connects.
 *
 * Without Web Locks or BroadcastChannel (plain HTTP on a local network is no
 * secure context, so it has no Web Locks) there is no shared stream:
 * `createBrowserEventStream` answers `null`, says so once in the log, and every
 * tab keeps its own streams. A sign-out or another user closes the channel, the
 * lock and the stream; the name keeps tabs of another user off them.
 */

import { useEffect, useMemo } from 'react'

import { streamBundledEvents } from '@/api/inqtrixClient'
import { isLiveGap, STREAM_GAP_TYPE } from './liveFrames'

/** One frame of the shared stream: the subscription it belongs to, and the
 * frame of that subscription's own stream. */
export type EventFrame = {
  data: Record<string, unknown>
  /** The SSE event name: the user's frames are named by it, the others carry
   * their type in `data` as well. */
  event: string | null
  id: string | null
  /** `run:<id>`, `job:<id>` or `user`. */
  stream: string
}

export type FollowOptions = {
  onActivity?: () => void
  onFrame: (frame: EventFrame) => void
  /** Ends the follow; it resolves then. */
  signal: AbortSignal
}

export type BrowserEventStream = {
  /** Leaves the lock, the channel and the stream; every follow rejects. */
  close: () => void
  /** Hands on the frames of *stream* after *after* until the signal aborts.
   * Rejects when the shared stream failed (with the request's error), when the
   * user may not see the subscription (status 404) or when the stream closed. */
  follow: (stream: string, after: number | null, options: FollowOptions) => Promise<void>
  /** Joins the channel and waits for the lock. */
  start: () => void
}

/** Opens the bundled stream for these subscriptions and their cursors. */
export type BundledConnect = (
  subscriptions: ReadonlyMap<string, number | null>,
  handlers: {
    onActivity: () => void
    onFrame: (frame: EventFrame) => void
    signal: AbortSignal
  },
) => Promise<void>

type LockManagerLike = {
  request(
    name: string,
    options: { signal?: AbortSignal },
    callback: (lock: unknown) => Promise<void>,
  ): Promise<unknown>
}

type ChannelLike = {
  close(): void
  onmessage: ((event: MessageEvent) => void) | null
  postMessage(message: unknown): void
}

type Message =
  | { kind: 'activity' }
  | { kind: 'bye'; tab: string }
  | { error: { message: string; name: string; status?: number }; kind: 'failed' }
  | { after: number | null; id: number; kind: 'follow'; stream: string; tab: string }
  | { frame: EventFrame; kind: 'frame' }
  | { kind: 'leader' }
  | { id: number; kind: 'unfollow'; tab: string }

type Follow = FollowOptions & {
  cursor: number | null
  id: number
  /** The user's stream: its first ready frame was handed on. */
  readySeen: boolean
  reject: (error: unknown) => void
  resolve: () => void
  stream: string
}

const UNAVAILABLE_TYPE = 'inqtrix.stream.unavailable'
/** The most subscriptions one stream names (the server's limit). */
const MAX_SUBSCRIPTIONS = 64
/** Subscriptions announced within this time share one new connection. */
const CHANGE_SETTLE_MS = 50
/** The leader tells the other tabs at most this often that the stream lives. */
const ACTIVITY_SHARE_MS = 1_000
/** The longest wait before connecting again after responses without a frame. */
const EMPTY_RETRY_MAX_MS = 30_000

let fallbackLogged = false

/** The name of the lock and of the channel: tabs of another workspace or of
 * another user never share them. */
export function eventChannelName(workspaceId: string, userId: string): string {
  return `inqtrix.researchDesk.events.${workspaceId}.${userId}`
}

/** Where a frame moves its subscription's cursor: a run's or a job's sequence,
 * the user's invalidation id; `null` after a reset (the newest again);
 * `undefined` for a frame that moves nothing. */
function framePosition(frame: EventFrame): number | null | undefined {
  if (frame.stream === 'user') {
    if (frame.event === 'reset') return null
    const raw = frame.event === 'ready' ? frame.data.cursor : frame.id
    const position = Number(raw)
    return raw !== null && raw !== undefined && Number.isSafeInteger(position) ? position : undefined
  }
  const sequence = frame.data.sequence
  return typeof sequence === 'number' ? sequence : undefined
}

function moved(cursor: number | null, frame: EventFrame): number | null {
  const position = framePosition(frame)
  if (position === undefined) return cursor
  if (position === null || cursor === null) return position
  return Math.max(cursor, position)
}

/** Whether a follow standing at *cursor* takes *frame*: a run's or a job's
 * frame at or below the cursor was handed on already, and one whose previous
 * sequence lies beyond the cursor leaves a gap that the next connection
 * replays from the cursor. A tab that joins a running run would otherwise
 * see the live frames before its own replay, and its chain would break. */
function continues(cursor: number | null, frame: EventFrame): boolean {
  if (frame.stream === 'user') return true
  const { prev_sequence: previous, sequence } = frame.data
  if (typeof sequence !== 'number') return true
  if (cursor !== null && sequence <= cursor) return false
  return typeof previous !== 'number' || previous <= (cursor ?? 0)
}

/** The cursor that serves both: a run's or a job's lower sequence; for the
 * user's stream, where none means the newest, the lower of those given. */
function lowest(first: number | null, second: number | null): number | null {
  if (first === null) return second
  if (second === null) return first
  return Math.min(first, second)
}

function pause(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = setTimeout(done, ms)
    function done() {
      signal.removeEventListener('abort', done)
      clearTimeout(timer)
      resolve()
    }
    signal.addEventListener('abort', done, { once: true })
  })
}

function errorFacts(error: unknown): { message: string; name: string; status?: number } {
  const status = (error as { status?: unknown } | null)?.status
  return {
    message: error instanceof Error ? error.message : String(error),
    name: error instanceof Error ? error.name : 'Error',
    ...(typeof status === 'number' ? { status } : {}),
  }
}

/** The shared event stream of this tab, or `null` when this browser offers no
 * Web Locks or BroadcastChannel here; then every tab holds its own streams. */
export function createBrowserEventStream({
  connect,
  locks = globalThis.navigator?.locks as LockManagerLike | undefined,
  openChannel = typeof BroadcastChannel === 'function'
    ? (name: string) => new BroadcastChannel(name)
    : undefined,
  userId,
  workspaceId,
}: {
  connect: BundledConnect
  locks?: LockManagerLike | null
  openChannel?: ((name: string) => ChannelLike) | null
  userId: string
  workspaceId: string
}): BrowserEventStream | null {
  if (!locks || !openChannel) {
    if (!fallbackLogged) {
      fallbackLogged = true
      console.info(
        'Inqtrix: no Web Locks or BroadcastChannel here (plain HTTP is no secure context);'
          + ' every tab holds its own event streams.',
      )
    }
    return null
  }
  const lockManager = locks
  const open = openChannel
  const name = eventChannelName(workspaceId, userId)
  const tab = `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`

  let started = false
  let leading = false
  let channel: ChannelLike | null = null
  let held: AbortController | null = null
  let nextId = 0
  const local = new Map<number, Follow>()
  // The leader's view: the follows of every tab, and where each stream resumes.
  const wanted = new Map<string, string>()
  const cursors = new Map<string, number | null>()
  let response: AbortController | null = null
  let settleTimer: ReturnType<typeof setTimeout> | null = null
  let kicked = false
  let wake: (() => void) | null = null
  let activityShared = 0

  const post = (message: Message) => channel?.postMessage(message)

  const end = (follow: Follow, error: unknown) => {
    if (!local.delete(follow.id)) return
    if (leading) unwant(tab, follow.id)
    else if (started) post({ id: follow.id, kind: 'unfollow', tab })
    if (error === null) follow.resolve()
    else follow.reject(error)
  }

  const failAll = (error: unknown) => {
    for (const follow of [...local.values()]) end(follow, error)
  }

  const deliver = (frame: EventFrame) => {
    for (const follow of [...local.values()]) {
      if (follow.stream !== frame.stream || !local.has(follow.id)) continue
      if (frame.data.type === UNAVAILABLE_TYPE) {
        end(follow, Object.assign(
          new Error(`The subscription ${frame.stream} is not available.`),
          { name: 'not_found', status: 404 },
        ))
        continue
      }
      if (frame.event === 'ready') {
        // Every connection of the shared stream starts with the user's ready
        // frame. A follow takes its first one only: the others are no
        // reconnect of its own. A ready frame of another user always goes on,
        // so that the page leaves.
        if (follow.readySeen && frame.data.user_id === userId) continue
        follow.readySeen = true
      }
      if (!continues(follow.cursor, frame)) continue
      follow.cursor = moved(follow.cursor, frame)
      follow.onFrame(frame)
    }
  }

  const touch = () => {
    for (const follow of [...local.values()]) follow.onActivity?.()
  }

  const kick = () => {
    kicked = true
    wake?.()
  }

  const settle = () => {
    if (!leading || settleTimer !== null) return
    settleTimer = setTimeout(() => {
      settleTimer = null
      response?.abort()
      kick()
    }, CHANGE_SETTLE_MS)
  }

  const want = (owner: string, id: number, stream: string, after: number | null) => {
    wanted.set(`${owner}:${id}`, stream)
    cursors.set(stream, cursors.has(stream) ? lowest(cursors.get(stream) ?? null, after) : after)
    settle()
  }

  function unwant(owner: string, id: number) {
    const stream = wanted.get(`${owner}:${id}`)
    if (stream === undefined) return
    wanted.delete(`${owner}:${id}`)
    // A stream nobody follows leaves with the next connection; it is no
    // reason to connect again.
    if (![...wanted.values()].includes(stream)) cursors.delete(stream)
  }

  const announce = () => {
    for (const follow of local.values()) {
      post({ after: follow.cursor, id: follow.id, kind: 'follow', stream: follow.stream, tab })
    }
  }

  const shareActivity = () => {
    touch()
    const now = Date.now()
    if (now - activityShared < ACTIVITY_SHARE_MS) return
    activityShared = now
    post({ kind: 'activity' })
  }

  const leaderFrame = (frame: EventFrame) => {
    // A gap of stored events ends the response, and the leader connects again
    // from the cursors: no tab needs to see it. A gap of live text ends
    // nothing and goes to every tab of its run, like the live text itself.
    if (frame.data.type === STREAM_GAP_TYPE && !isLiveGap(frame.data)) return
    // The cursor stays below a gap: a tab that joined lower is replayed from
    // there by the next connection.
    const cursor = cursors.get(frame.stream) ?? null
    if (cursors.has(frame.stream) && continues(cursor, frame)) cursors.set(frame.stream, moved(cursor, frame))
    deliver(frame)
    post({ frame, kind: 'frame' })
  }

  const kickedOrLeft = (signal: AbortSignal) => new Promise<void>((resolve) => {
    if (kicked || signal.aborted) {
      resolve()
      return
    }
    const done = () => {
      wake = null
      signal.removeEventListener('abort', done)
      resolve()
    }
    wake = done
    signal.addEventListener('abort', done, { once: true })
  })

  /** Holds the stream while this tab holds the lock. */
  const lead = async (signal: AbortSignal) => {
    if (signal.aborted) return
    leading = true
    for (const follow of local.values()) want(tab, follow.id, follow.stream, follow.cursor)
    post({ kind: 'leader' })
    let empty = 0
    while (!signal.aborted) {
      await kickedOrLeft(signal)
      kicked = false
      if (signal.aborted) break
      if (cursors.size === 0) continue
      const subscriptions = [...cursors]
      // The server names at most MAX_SUBSCRIPTIONS: each one beyond is told
      // so, as a subscription the server cannot serve is, and its follower
      // falls back the way its own stream would have.
      for (const [stream] of subscriptions.slice(MAX_SUBSCRIPTIONS)) {
        leaderFrame({ data: { type: UNAVAILABLE_TYPE }, event: UNAVAILABLE_TYPE, id: null, stream })
      }
      const current = new AbortController()
      response = current
      let framed = false
      try {
        await connect(new Map(subscriptions.slice(0, MAX_SUBSCRIPTIONS)), {
          onActivity: shareActivity,
          onFrame: (frame) => {
            // Progress is a frame that moves a subscription on. A response that ended after its
            // ready frame alone failed on the server, and the next attempt waits for it.
            if (frame.event !== 'ready' && framePosition(frame) !== undefined) framed = true
            leaderFrame(frame)
          },
          signal: current.signal,
        })
      } catch (error) {
        if (!current.signal.aborted && !signal.aborted) {
          // Every follower falls back the way its own stream would have.
          console.warn('Inqtrix: the shared event stream failed.', error)
          failAll(error)
          wanted.clear()
          cursors.clear()
          post({ error: errorFacts(error), kind: 'failed' })
          continue
        }
      } finally {
        response = null
      }
      if (signal.aborted) break
      // A change was settled: connect again at once.
      if (current.signal.aborted) continue
      // The server ended the response: a gap, a tail that stopped, or every
      // subscription ended. Connect again from the cursors.
      empty = framed ? 0 : empty + 1
      if (empty > 0) await pause(Math.min(EMPTY_RETRY_MAX_MS, 1_000 * 2 ** (empty - 1)), signal)
      kick()
    }
    leading = false
    wanted.clear()
    cursors.clear()
  }

  const onMessage = (event: MessageEvent) => {
    const message = event.data as Message
    if (leading) {
      if (message.kind === 'follow') want(message.tab, message.id, message.stream, message.after)
      else if (message.kind === 'unfollow') unwant(message.tab, message.id)
      else if (message.kind === 'bye') {
        for (const key of [...wanted.keys()]) {
          if (key.startsWith(`${message.tab}:`)) unwant(message.tab, Number(key.slice(message.tab.length + 1)))
        }
      }
      return
    }
    if (message.kind === 'frame') deliver(message.frame)
    else if (message.kind === 'activity') touch()
    else if (message.kind === 'leader') announce()
    else if (message.kind === 'failed') failAll(Object.assign(new Error(message.error.message), message.error))
  }

  return {
    close: () => {
      if (!started) return
      started = false
      if (settleTimer !== null) clearTimeout(settleTimer)
      settleTimer = null
      held?.abort()
      held = null
      response?.abort()
      post({ kind: 'bye', tab })
      channel?.close()
      channel = null
      failAll(new DOMException('The shared event stream closed.', 'AbortError'))
    },
    follow: (stream, after, options) => new Promise<void>((resolve, reject) => {
      if (options.signal.aborted) {
        resolve()
        return
      }
      const follow: Follow = {
        ...options,
        cursor: stream === 'user' ? after : after ?? 0,
        id: ++nextId,
        readySeen: false,
        reject,
        resolve,
        stream,
      }
      local.set(follow.id, follow)
      options.signal.addEventListener('abort', () => end(follow, null), { once: true })
      if (leading) want(tab, follow.id, stream, follow.cursor)
      else if (started) post({ after: follow.cursor, id: follow.id, kind: 'follow', stream, tab })
    }),
    start: () => {
      if (started) return
      started = true
      const own = new AbortController()
      held = own
      channel = open(name)
      channel.onmessage = onMessage
      lockManager.request(name, { signal: own.signal }, () => lead(own.signal)).catch((error) => {
        if (!own.signal.aborted) console.warn('Inqtrix: the event stream lock failed.', error)
      })
      announce()
    },
  }
}

/** Follows *stream* until a frame of one of *lastTypes* arrived (handed on
 * first) or *signal* aborts; resolves whether that last frame came. */
export async function followUntilLast(
  events: BrowserEventStream,
  stream: string,
  after: number | null,
  { lastTypes, onActivity, onFrame, signal }: FollowOptions & { lastTypes: ReadonlySet<string> },
): Promise<boolean> {
  const ended = new AbortController()
  const stop = () => ended.abort()
  signal.addEventListener('abort', stop, { once: true })
  if (signal.aborted) stop()
  let sawLast = false
  try {
    await events.follow(stream, after, {
      onActivity,
      onFrame: (frame) => {
        onFrame(frame)
        if (lastTypes.has(String(frame.data.type))) {
          sawLast = true
          ended.abort()
        }
      },
      signal: ended.signal,
    })
  } finally {
    signal.removeEventListener('abort', stop)
  }
  return sawLast
}

/** The shared event stream of the signed-in user in this workspace; mounted
 * once, by the desk's shell. `null` while nobody is signed in, and in a
 * browser without the APIs it needs. */
export function useBrowserEventStream({
  enabled,
  userId,
  workspaceId,
}: {
  enabled: boolean
  userId: string | null
  workspaceId: string
}): BrowserEventStream | null {
  const events = useMemo(
    () => (enabled && userId
      ? createBrowserEventStream({
        connect: (subscriptions, { onActivity, onFrame, signal }) => streamBundledEvents(subscriptions, {
          onActivity,
          onEvent: (data, metadata) => {
            const { stream, ...rest } = data
            onFrame({ data: rest, event: metadata.event, id: metadata.id, stream: String(stream) })
          },
          signal,
          workspaceId,
        }),
        userId,
        workspaceId,
      })
      : null),
    [enabled, userId, workspaceId],
  )
  useEffect(() => {
    if (!events) return undefined
    events.start()
    return () => events.close()
  }, [events])
  return events
}
