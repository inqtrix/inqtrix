/**
 * The steps of a status replay: a recorded run's stream as the desk hands it to
 * its reducer, each step at the server time the browser got it.
 *
 * A recording keeps every part of every response the page read (`frames`): the
 * browser's one bundled stream (`/v1/events/stream`, each frame naming its
 * subscription in `stream`), or, in the earlier format, the run's own stream
 * (`/v1/runs/<id>/events`). The run's frames are read as the desk's reader
 * reads a stream (`streamServerSentEvents`: frames end at a blank line, also
 * across parts) and passed on as its channel passes them
 * (`subscribeRunEventsWithFallback`): what a response sends before its live
 * marker is the history it replays, applied as one batch when the marker
 * comes; every later frame is applied alone; a stored event the run holds
 * already is dropped; the marker, a gap of stored events and an unavailable
 * subscription are the transport's and reach no one. A gap of live text, a
 * degraded stream, the live text and the progress go on like stored events.
 *
 * The times are the server's: the browser's arrival time, less the smallest
 * difference between arrival and creation over the stored events that came
 * live (the clock skew plus the fastest delivery, as the desk estimates it
 * for its run clock). The steps keep the order in which the browser got them.
 */
import type { ResearchRunEvent } from '@/features/researchRuns/types'

/** One part of a response the page read, as the recording keeps it. */
export type RecordedFrame = {
  /** The response: its parts share it. */
  id: string
  /** When the page got the part (ms, the page's clock). */
  t: number
  /** `open`, `chunk`, `close` or `error`. */
  kind: string
  url?: string
  status?: number
  /** The text of a chunk as it came, or the message of an error. */
  text?: string
}

/** A recorded run: the responses its page read and the events its runs stored. */
export type RunRecording = {
  /** The name of the case. */
  fall: string
  run: string
  kinder: string[]
  /** When it was recorded. */
  aufgenommen?: string
  /** The requests the page sent. */
  posts?: { t: number; path: string }[]
  frames: RecordedFrame[]
  /** The stored events of the run and of its children, by run. */
  events: Record<string, ResearchRunEvent[]>
}

/** What the desk applies at one moment: the history a response replayed, or one frame. */
export type ReplayStep = {
  /** Server time (s). */
  at: number
  /** Replayed before the response's live marker: one batch, not live. */
  history: boolean
  events: ResearchRunEvent[]
}

const LIVE_MARKER = 'inqtrix.stream.live'
const GAP = 'inqtrix.stream.gap'
const UNAVAILABLE = 'inqtrix.stream.unavailable'

type Response = {
  /** The bundled stream: its frames name their subscription. */
  bundled: boolean
  /** The start of a frame whose end has not come yet. */
  rest: string
  /** What the response replayed so far; `null` once its live marker came. */
  history: ResearchRunEvent[] | null
}

/** The payload of one SSE frame, as the desk's reader joins its data lines. */
function frameData(frame: string): string | null {
  const lines = frame.split(/\r?\n/).filter((line) => line.startsWith('data:')).map((line) => line.slice(5).trimStart())
  return lines.length > 0 ? lines.join('\n') : null
}

/** The steps of *recording*'s run, in the order the browser got them. */
export function replaySteps(recording: RunRecording): ReplayStep[] {
  const subscription = `run:${recording.run}`
  const ownStream = `/v1/runs/${recording.run}/events`
  const responses = new Map<string, Response>()
  const arrived: { t: number; history: boolean; events: ResearchRunEvent[] }[] = []
  let lastSequence = 0
  const endHistory = (response: Response, t: number) => {
    if (response.history?.length) arrived.push({ t, history: true, events: response.history })
    response.history = null
  }
  for (const part of recording.frames) {
    if (part.kind === 'open') {
      const url = part.url ?? ''
      const bundled = url.startsWith('/v1/events/stream')
      if (bundled || url.startsWith(ownStream)) responses.set(part.id, { bundled, rest: '', history: [] })
      continue
    }
    const response = responses.get(part.id)
    if (!response) continue
    if (part.kind !== 'chunk') {
      // A response that ends before its marker replayed nothing but history.
      endHistory(response, part.t)
      responses.delete(part.id)
      continue
    }
    const frames = (response.rest + (part.text ?? '')).split('\n\n')
    response.rest = frames.pop() ?? ''
    for (const frame of frames) {
      const data = frameData(frame)
      if (data === null) continue
      const { stream, ...event } = JSON.parse(data) as ResearchRunEvent & { stream?: string; scope?: unknown }
      if (response.bundled && stream !== subscription) continue
      if (event.type === LIVE_MARKER) {
        endHistory(response, part.t)
        continue
      }
      if (event.type === UNAVAILABLE || (event.type === GAP && event.scope !== 'live')) continue
      if (typeof event.sequence === 'number') {
        if (event.sequence <= lastSequence) continue
        lastSequence = event.sequence
      }
      if (response.history) response.history.push(event)
      else arrived.push({ t: part.t, history: false, events: [event] })
    }
  }
  const lags = (history: boolean) => arrived
    .filter((step) => step.history === history)
    .flatMap((step) => step.events.filter((event) => typeof event.sequence === 'number').map((event) => step.t / 1000 - event.created_at))
  const live = lags(false)
  const lag = live.length > 0 ? live : lags(true)
  const offset = lag.length > 0 ? Math.min(...lag) : 0
  return arrived.map(({ t, ...step }) => ({ ...step, at: t / 1000 - offset }))
}
