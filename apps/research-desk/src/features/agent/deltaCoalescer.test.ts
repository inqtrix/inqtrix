import { afterEach, describe, expect, it, vi } from 'vitest'

import { ANSWER_DELTA_TYPE, applyAnswerFrame, type LiveAnswer } from '@/features/researchRuns/liveFrames'
import type { ResearchRunEvent } from '@/features/researchRuns/types'
import { COALESCE_BACKSTOP_MS, createRunEventCoalescer } from './deltaCoalescer'

/** A live text frame of part *ordinal* of message *messageId* in its *attempt*. */
function frame(
  ordinal: number,
  offset: number,
  text: string,
  { attempt = 1, messageId = 'msg_1', outcome, runId = 'run-1' }: {
    attempt?: number
    messageId?: string
    outcome?: 'tool_call' | 'answer'
    runId?: string
  } = {},
): ResearchRunEvent {
  return {
    type: ANSWER_DELTA_TYPE,
    run_id: runId,
    segment_id: 'seg_1',
    attempt: 1,
    data: {
      message: { message_id: messageId, attempt },
      ordinal,
      offset,
      delta: text,
      after_sequence: 3,
      ...(outcome ? { turn_outcome: outcome } : {}),
      received_at: 1_700_000_000 + ordinal,
    },
  } as unknown as ResearchRunEvent
}

/** The frames of *texts*, in order, as one attempt sends them. */
function frames(texts: string[], options: Parameters<typeof frame>[3] = {}): ResearchRunEvent[] {
  let offset = 0
  return texts.map((text, ordinal) => {
    const event = frame(ordinal, offset, text, ordinal === texts.length - 1 ? options : { ...options, outcome: undefined })
    offset += new TextEncoder().encode(text).byteLength
    return event
  })
}

function harness() {
  const sunk: ResearchRunEvent[] = []
  const flushes: Array<() => void> = []
  const coalescer = createRunEventCoalescer(
    ANSWER_DELTA_TYPE,
    (event) => sunk.push(event),
    (flush) => flushes.push(flush),
  )
  return { coalescer, sunk, flushes, runFrame: () => flushes.splice(0).forEach((flush) => flush()) }
}

describe('createRunEventCoalescer', () => {
  it('merges a burst of the frames of one attempt into one event per frame', () => {
    const { coalescer, sunk, flushes, runFrame } = harness()
    const texts = Array.from({ length: 50 }, (_, index) => `w${index} `)
    for (const event of frames(texts, { outcome: 'answer' })) coalescer.push(event)
    expect(sunk).toHaveLength(0)
    expect(flushes).toHaveLength(1)
    runFrame()
    expect(sunk).toHaveLength(1)
    // The merged frame starts at the first part and names its last one.
    expect(sunk[0].data).toMatchObject({
      delta: texts.join(''),
      last_ordinal: 49,
      offset: 0,
      ordinal: 0,
      turn_outcome: 'answer',
    })
  })

  it('gives the live text the same text, merged or one by one', () => {
    const texts = ['Grüße ', 'aus ', 'Köln', ' und Bonn.']
    const { coalescer, sunk, runFrame } = harness()
    for (const event of frames(texts, { outcome: 'answer' })) coalescer.push(event)
    runFrame()
    const merged = sunk.reduce<LiveAnswer | undefined>((live, event) => applyAnswerFrame(live, event.data), undefined)
    const single = frames(texts, { outcome: 'answer' })
      .reduce<LiveAnswer | undefined>((live, event) => applyAnswerFrame(live, event.data), undefined)
    expect(merged?.message).toEqual(single?.message)
    expect(merged?.message?.text).toBe('Grüße aus Köln und Bonn.')
    // The frame after a merged one follows it.
    const next = applyAnswerFrame(merged, frame(4, single?.message?.bytes ?? 0, '!').data)
    expect(next?.message?.text).toBe('Grüße aus Köln und Bonn.!')
  })

  it('flushes the pending frame before any other event, keeping order', () => {
    const { coalescer, sunk } = harness()
    coalescer.push(frame(0, 0, 'Hallo '))
    coalescer.push({ type: 'inqtrix.agent.tool.started', run_id: 'run-1', sequence: 4, created_at: 4, data: {} })
    expect(sunk.map((event) => event.type)).toEqual([ANSWER_DELTA_TYPE, 'inqtrix.agent.tool.started'])
  })

  it('never bridges a frame that does not follow', () => {
    const { coalescer, sunk, runFrame } = harness()
    coalescer.push(frame(0, 0, 'ab'))
    coalescer.push(frame(1, 5, 'cd'))
    coalescer.push(frame(3, 7, 'ef'))
    runFrame()
    expect(sunk.map((event) => [event.data.ordinal, event.data.offset])).toEqual([[0, 0], [1, 5], [3, 7]])
  })

  it('counts UTF-8 bytes, not characters, when it chains offsets', () => {
    const { coalescer, sunk, runFrame } = harness()
    coalescer.push(frame(0, 0, 'ä')) // 2 bytes
    coalescer.push(frame(1, 2, 'b'))
    runFrame()
    expect(sunk).toHaveLength(1)
    expect(sunk[0].data.delta).toBe('äb')
  })

  it('keeps frames of different messages, attempts and runs apart', () => {
    const { coalescer, sunk, runFrame } = harness()
    coalescer.push(frame(0, 0, 'a'))
    coalescer.push(frame(0, 0, 'b', { attempt: 2 }))
    coalescer.push(frame(1, 1, 'c', { attempt: 2, messageId: 'msg_2' }))
    coalescer.push(frame(1, 1, 'd', { attempt: 2, runId: 'run-2' }))
    runFrame()
    expect(sunk.map((event) => event.data.delta)).toEqual(['a', 'b', 'c', 'd'])
  })

  it('merges nothing past the last frame of an attempt', () => {
    const { coalescer, sunk, runFrame } = harness()
    coalescer.push(frame(0, 0, 'Ende', { outcome: 'tool_call' }))
    coalescer.push(frame(1, 4, '?'))
    runFrame()
    expect(sunk.map((event) => event.data.delta)).toEqual(['Ende', '?'])
  })

  it('flushes on the timer backstop when no animation frame runs (hidden tab)', () => {
    vi.useFakeTimers()
    const sunk: ResearchRunEvent[] = []
    const coalescer = createRunEventCoalescer(ANSWER_DELTA_TYPE, (event) => sunk.push(event))
    coalescer.push(frame(0, 0, 'a'))
    expect(sunk).toHaveLength(0)
    vi.advanceTimersByTime(COALESCE_BACKSTOP_MS + 1)
    expect(sunk).toHaveLength(1)
  })

  it('exposes flush so a history batch on another path can drain it first', () => {
    const { coalescer, sunk } = harness()
    coalescer.push(frame(0, 0, 'a'))
    coalescer.flush()
    expect(sunk).toHaveLength(1)
    coalescer.flush()
    expect(sunk).toHaveLength(1)
  })

  it('hands a frame without a payload on unchanged, after the frame it holds', () => {
    // A live gap and a stream without live text carry their fields in the
    // frame itself; a live text frame may come without its payload too.
    const { coalescer, sunk } = harness()
    const gap = {
      type: 'inqtrix.stream.gap', run_id: 'run-1', scope: 'live',
      message: { message_id: 'msg_1', attempt: 1 }, requested_ordinal: 1, earliest_ordinal: 1,
    } as unknown as ResearchRunEvent
    const degraded = {
      type: 'inqtrix.stream.degraded', run_id: 'run-1', reason: 'live_channel_unavailable',
    } as unknown as ResearchRunEvent
    const bare = { type: ANSWER_DELTA_TYPE, run_id: 'run-1' } as unknown as ResearchRunEvent
    coalescer.push(frame(0, 0, 'Hallo '))
    for (const event of [gap, degraded, bare]) coalescer.push(event)
    coalescer.push(frame(1, 6, 'Welt'))
    coalescer.flush()
    expect(sunk.map((event) => event.type)).toEqual([
      ANSWER_DELTA_TYPE, 'inqtrix.stream.gap', 'inqtrix.stream.degraded', ANSWER_DELTA_TYPE, ANSWER_DELTA_TYPE,
    ])
    expect(sunk.slice(1, 4).every((event, index) => event === [gap, degraded, bare][index])).toBe(true)
    expect(sunk[4].data.delta).toBe('Welt')
  })
})

afterEach(() => {
  vi.useRealTimers()
})
