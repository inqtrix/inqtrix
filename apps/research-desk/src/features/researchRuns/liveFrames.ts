/**
 * The live text of a run: the transient `inqtrix.answer.delta` frames of its
 * model turns, put together per message and attempt.
 *
 * A message is one model turn; a turn that runs again after a broken stream is
 * the next attempt of the same message, whose frames take the place of the
 * earlier attempt's. Each frame names its place in the attempt (`ordinal`,
 * from 0 without a gap) and the UTF-8 bytes of the attempt's text before it
 * (`offset`). A stream that connects while the run writes gets the newest
 * attempt from its first frame on, so a frame the run already holds comes again
 * and is dropped here; a frame that does not follow what the run holds means a
 * frame never arrived, and the attempt's live text breaks off visibly instead
 * of showing a text with a hole.
 *
 * What the answer area shows follows the publication states of the run:
 * - the newest message while the model writes, labelled as a draft until the
 *   run publishes its answer (`answer.ready`);
 * - nothing of a message whose turn ended with tool calls (`turn_outcome`
 *   `tool_call`): its text was a note on the way, which the run keeps as its
 *   intent line;
 * - a notice where the live text of an attempt broke off (a live gap, or a
 *   frame that does not follow): the published answer follows whole;
 * - nothing of the live text once the run ended without publishing it: a stop
 *   keeps its partial text as a revision of the answer, never as live text.
 *
 * None of this waits for `answer.started`: an agent run's frames come while
 * its model writes, before the publication of its answer begins.
 */

import type { ResearchRunEvent } from './types'

/** The type of a live text frame. */
export const ANSWER_DELTA_TYPE = 'inqtrix.answer.delta'

/** The type of a gap frame: of stored events, or of live text. */
export const STREAM_GAP_TYPE = 'inqtrix.stream.gap'

/** A gap of live text (`scope` `live`): one attempt of a message lost its
 * live text for this viewer, and the stream goes on. A gap of stored events
 * ends the stream. */
export function isLiveGap(frame: { type?: unknown; scope?: unknown }): boolean {
  return frame.type === STREAM_GAP_TYPE && frame.scope === 'live'
}

/** How a model turn ended, on the last frame of its attempt. */
export type LiveTurnOutcome = 'tool_call' | 'answer'

/** The attempt of a message the live text holds. */
export type LiveAnswerMessage = {
  messageId: string
  attempt: number
  /** The ordinal of the attempt's next frame. */
  nextOrdinal: number
  /** The UTF-8 bytes of `text`. */
  bytes: number
  text: string
  /** How the turn ended; absent while the model writes. */
  outcome?: LiveTurnOutcome
}

/** The live text of one run. */
export type LiveAnswer = {
  /** The newest message the run's frames brought, whole from its first frame. */
  message?: LiveAnswerMessage
  /** The attempt whose live text broke off; none of its frames is applied. */
  brokenOff?: { messageId: string; attempt: number }
  /** The stream cannot read the live channel: the answer comes once it is published. */
  degraded?: boolean
  /** The run published its answer: the live text stands until the published text replaces it. */
  published?: boolean
  /** The run ended: no frame is applied any more. */
  ended?: boolean
}

/** One frame as the live text reads it. A frame the desk merged from several
 * (`deltaCoalescer`) names the ordinal of its last part in `last_ordinal`. */
type Frame = {
  messageId: string
  attempt: number
  ordinal: number
  lastOrdinal: number
  offset: number
  delta: string
  outcome?: LiveTurnOutcome
}

const encoder = new TextEncoder()
const decoder = new TextDecoder()

const RUN_END_TYPES: ReadonlySet<string> = new Set([
  'inqtrix.run.completed',
  'inqtrix.run.failed',
  'inqtrix.run.cancelled',
])

function wholeNumber(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : undefined
}

/** The message a frame or a gap names; none where it names none. */
function messageRef(value: unknown): { messageId: string; attempt: number } | undefined {
  if (typeof value !== 'object' || value === null) return undefined
  const { attempt, message_id: messageId } = value as Record<string, unknown>
  const counted = wholeNumber(attempt)
  return typeof messageId === 'string' && messageId && counted !== undefined && counted >= 1
    ? { attempt: counted, messageId }
    : undefined
}

function frameOf(data: Record<string, unknown>): Frame | undefined {
  const message = messageRef(data.message)
  const ordinal = wholeNumber(data.ordinal)
  const offset = wholeNumber(data.offset)
  if (!message || ordinal === undefined || offset === undefined || typeof data.delta !== 'string') {
    return undefined
  }
  const lastOrdinal = wholeNumber(data.last_ordinal) ?? ordinal
  const outcome = data.turn_outcome === 'tool_call' || data.turn_outcome === 'answer'
    ? data.turn_outcome
    : undefined
  return {
    ...message,
    delta: data.delta,
    lastOrdinal: Math.max(lastOrdinal, ordinal),
    offset,
    ordinal,
    ...(outcome ? { outcome } : {}),
  }
}

function byteLength(text: string): number {
  return encoder.encode(text).byteLength
}

/** The part of *text* after its first *bytes* UTF-8 bytes; *bytes* ends on a
 * character, as it is the sum of whole frames of the same attempt. */
function afterBytes(text: string, bytes: number): string {
  return bytes === 0 ? text : decoder.decode(encoder.encode(text).subarray(bytes))
}

/** *live* without its message, with the attempt of *ref* broken off. */
function brokenOff(
  live: LiveAnswer | undefined,
  ref: { messageId: string; attempt: number },
): LiveAnswer {
  return {
    ...live,
    message: undefined,
    brokenOff: { attempt: ref.attempt, messageId: ref.messageId },
  }
}

/** An attempt the run holds nothing of: it begins at its first frame, or it
 * broke off before it reached the run. */
function begin(live: LiveAnswer | undefined, frame: Frame): LiveAnswer {
  if (frame.ordinal !== 0 || frame.offset !== 0) return brokenOff(live, frame)
  return {
    ...live,
    brokenOff: undefined,
    degraded: undefined,
    message: {
      attempt: frame.attempt,
      bytes: byteLength(frame.delta),
      messageId: frame.messageId,
      nextOrdinal: frame.lastOrdinal + 1,
      text: frame.delta,
      ...(frame.outcome ? { outcome: frame.outcome } : {}),
    },
  }
}

/** A frame of the attempt the run holds: dropped where the run holds all of
 * it, the new part appended where it follows, broken off where it does not.
 * The next frame starts where the text held ends; a replayed frame that
 * starts earlier overlaps it and brings the rest. */
function extend(live: LiveAnswer, current: LiveAnswerMessage, frame: Frame): LiveAnswer {
  if (frame.lastOrdinal < current.nextOrdinal) return live
  const frameBytes = byteLength(frame.delta)
  const held = current.bytes - frame.offset
  const follows = frame.ordinal === current.nextOrdinal
    ? held === 0
    : frame.ordinal < current.nextOrdinal && held > 0 && held <= frameBytes
  if (!follows) return brokenOff(live, frame)
  return {
    ...live,
    degraded: undefined,
    message: {
      ...current,
      bytes: current.bytes + frameBytes - held,
      nextOrdinal: frame.lastOrdinal + 1,
      text: current.text + afterBytes(frame.delta, held),
      ...(frame.outcome ? { outcome: frame.outcome } : {}),
    },
  }
}

/**
 * The live text after one `inqtrix.answer.delta` frame; the same object where
 * the frame changes nothing. A frame of an older attempt, of an attempt that
 * broke off, or one that comes after the run ended is dropped.
 */
export function applyAnswerFrame(
  live: LiveAnswer | undefined,
  data: Record<string, unknown>,
): LiveAnswer | undefined {
  const frame = frameOf(data)
  if (!frame || live?.ended) return live
  const off = live?.brokenOff
  if (off && off.messageId === frame.messageId && frame.attempt <= off.attempt) return live
  const current = live?.message
  if (current && current.messageId === frame.messageId) {
    if (frame.attempt < current.attempt) return live
    if (frame.attempt === current.attempt) return extend(live as LiveAnswer, current, frame)
  }
  return begin(live, frame)
}

/**
 * The live text after a live gap (`inqtrix.stream.gap` with `scope` `live`):
 * the live text of the attempt it names stops for this viewer, and its frames
 * so far leave the answer area. A gap of an attempt older than the one the run
 * holds changes nothing.
 */
export function applyLiveGap(
  live: LiveAnswer | undefined,
  gap: Record<string, unknown>,
): LiveAnswer | undefined {
  const ref = messageRef(gap.message)
  if (!ref || live?.ended) return live
  const current = live?.message
  if (current && current.messageId === ref.messageId && current.attempt > ref.attempt) return live
  return brokenOff(live, ref)
}

/** The live text after `inqtrix.stream.degraded`: the stream cannot read the
 * live channel, until a frame arrives again. */
export function liveDegraded(live: LiveAnswer | undefined): LiveAnswer {
  return { ...live, degraded: true }
}

/**
 * The live text after a stored event of its run: the published answer
 * (`answer.ready`) keeps it standing until its text replaces it; the end of
 * the run discards a live text the run never published.
 */
export function liveAfterRow(live: LiveAnswer, type: string): LiveAnswer {
  if (type === 'inqtrix.answer.ready') return { ...live, brokenOff: undefined, published: true }
  if (RUN_END_TYPES.has(type)) {
    return live.published
      ? { ...live, degraded: undefined, ended: true }
      : { ended: true }
  }
  return live
}

/** What the answer area shows of a run's live text. */
export type LiveAnswerView =
  | {
    kind: 'text'
    text: string
    /** The draft's label: until the run publishes its answer, `reviewing`
     * while a review is owed and the run goes on, else `unreviewed`; none
     * once it is published. */
    label: 'reviewing' | 'unreviewed' | null
    /** The model still writes this text. */
    streaming: boolean
  }
  | { kind: 'broken_off' }

/**
 * The live text the answer area shows: the newest message while it is not a
 * note before tool calls, or the notice of an attempt that broke off while
 * the run goes on. A run that ended without publishing holds no message any
 * more (`liveAfterRow`), so nothing of it shows.
 */
export function liveAnswerView(
  live: LiveAnswer | undefined,
  { active, reviewed }: { active: boolean; reviewed: boolean },
): LiveAnswerView | null {
  if (!live) return null
  const message = live.message
  if (message && message.outcome !== 'tool_call' && message.text.trim() !== '') {
    return {
      kind: 'text',
      label: live.published ? null : reviewed && active ? 'reviewing' : 'unreviewed',
      streaming: active && !live.published && message.outcome === undefined,
      text: message.text,
    }
  }
  return active && live.brokenOff && !live.published ? { kind: 'broken_off' } : null
}

/** Whether the stream said it carries no live text of the run while it runs. */
export function liveTextDegraded(live: LiveAnswer | undefined): boolean {
  return live?.degraded === true && !live.ended
}

/** A frame of the live text as the event stream hands it on. */
export function isAnswerFrame(event: Pick<ResearchRunEvent, 'type'>): boolean {
  return event.type === ANSWER_DELTA_TYPE
}
