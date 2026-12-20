import { describe, expect, it } from 'vitest'

import { applyRunEnvelope } from '@/features/agent/events'
import { agentRunFromSummary, type AgentRunRecord } from '@/features/agent/model'
import {
  applyAnswerFrame,
  applyLiveGap,
  liveAfterRow,
  liveAnswerView,
  liveDegraded,
  liveTextDegraded,
  type LiveAnswer,
} from './liveFrames'
import type { ResearchRunEvent } from './types'

/** One frame's data as the server sends it, for message *messageId* in its *attempt*. */
function frame(
  ordinal: number,
  offset: number,
  delta: string,
  { attempt = 1, messageId = 'msg_a_1_3', outcome }: {
    attempt?: number
    messageId?: string
    outcome?: 'tool_call' | 'answer'
  } = {},
): Record<string, unknown> {
  return {
    message: { message_id: messageId, attempt },
    ordinal,
    offset,
    delta,
    after_sequence: 7,
    ...(outcome ? { turn_outcome: outcome } : {}),
    received_at: 1_700_000_000,
  }
}

/** The frames of *texts* as one attempt sends them, in order. */
function frames(texts: string[], options: Parameters<typeof frame>[3] = {}): Record<string, unknown>[] {
  let offset = 0
  return texts.map((text, ordinal) => {
    const data = frame(ordinal, offset, text, ordinal === texts.length - 1 ? options : { ...options, outcome: undefined })
    offset += new TextEncoder().encode(text).byteLength
    return data
  })
}

function applyAll(data: Record<string, unknown>[], live?: LiveAnswer): LiveAnswer | undefined {
  return data.reduce<LiveAnswer | undefined>((current, item) => applyAnswerFrame(current, item), live)
}

const RUNNING = { active: true, reviewed: false }

function shownText(live: LiveAnswer | undefined, options = RUNNING): string | null {
  const view = liveAnswerView(live, options)
  return view?.kind === 'text' ? view.text : null
}

describe('the live text of a run', () => {
  it('puts the frames of an attempt together in order', () => {
    const live = applyAll(frames(['Die Wärme', 'pumpe ', 'läuft.']))
    expect(shownText(live)).toBe('Die Wärmepumpe läuft.')
    expect(live?.message?.bytes).toBe(new TextEncoder().encode('Die Wärmepumpe läuft.').byteLength)
  })

  it('takes the text of a turn that ended with tool calls out of the answer area', () => {
    const note = applyAll(frames(['Ich suche ', 'die Quellen.'], { outcome: 'tool_call' }))
    expect(shownText(note)).toBeNull()
    expect(liveAnswerView(note, RUNNING)).toBeNull()

    const answer = applyAll(frames(['Die Antwort.'], { messageId: 'msg_a_1_5', outcome: 'answer' }), note)
    expect(shownText(answer)).toBe('Die Antwort.')
  })

  it('lets a new attempt of a message take the place of the earlier one', () => {
    const first = applyAll(frames(['Der erste ', 'Versuch']))
    const second = applyAll(frames(['Der zweite Versuch.'], { attempt: 2 }), first)
    expect(shownText(second)).toBe('Der zweite Versuch.')

    // A late frame of the earlier attempt changes nothing.
    expect(applyAnswerFrame(second, frame(2, 18, ' bricht ab'))).toBe(second)
    expect(shownText(second)).toBe('Der zweite Versuch.')
  })

  it('drops what a reconnect replays and appends only what is new', () => {
    const live = applyAll(frames(['Eins, ', 'zwei, ', 'drei']).slice(0, 2))
    // The replay brings the attempt from its first frame on; merged by the
    // desk, one frame covers all three parts.
    const replayed = applyAnswerFrame(live, { ...frame(0, 0, 'Eins, zwei, drei'), last_ordinal: 2 })
    expect(shownText(replayed)).toBe('Eins, zwei, drei')
    expect(replayed?.message?.nextOrdinal).toBe(3)
    // Each part again, one by one: nothing is new.
    let again = replayed
    for (const data of frames(['Eins, ', 'zwei, ', 'drei'])) again = applyAnswerFrame(again, data)
    expect(again).toBe(replayed)
  })

  it('counts the offsets of a frame in UTF-8 bytes', () => {
    const live = applyAll([frame(0, 0, 'Grüße'), frame(1, 7, ' aus Köln')])
    expect(shownText(live)).toBe('Grüße aus Köln')
    // An offset counted in characters (5) does not follow the seven bytes held.
    expect(liveAnswerView(applyAll([frame(0, 0, 'Grüße'), frame(1, 5, ' aus Köln')]), RUNNING))
      .toEqual({ kind: 'broken_off' })
  })

  it('breaks an attempt off where a frame never arrived, instead of showing a text with a hole', () => {
    const live = applyAll([frame(0, 0, 'Anfang '), frame(2, 14, 'Ende')])
    expect(liveAnswerView(live, RUNNING)).toEqual({ kind: 'broken_off' })
    // A message whose first frames never reached the desk shows no text either.
    expect(liveAnswerView(applyAnswerFrame(undefined, frame(3, 40, 'mitten')), RUNNING))
      .toEqual({ kind: 'broken_off' })
  })

  it('labels the live text as a draft from its first frame until the run publishes its answer', () => {
    const first = applyAnswerFrame(undefined, frame(0, 0, 'Die '))
    expect(liveAnswerView(first, { active: true, reviewed: true }))
      .toEqual({ kind: 'text', label: 'reviewing', streaming: true, text: 'Die ' })
    // A Stufe that owes no review shows its text as unreviewed.
    expect(liveAnswerView(first, { active: true, reviewed: false }))
      .toMatchObject({ label: 'unreviewed' })
    const written = applyAll([frame(1, 4, 'Antwort.', { outcome: 'answer' })], first)
    expect(liveAnswerView(written, { active: true, reviewed: true }))
      .toEqual({ kind: 'text', label: 'reviewing', streaming: false, text: 'Die Antwort.' })

    // The draft event names the draft: the live text keeps its label.
    const drafted = liveAfterRow(written as LiveAnswer, 'inqtrix.answer.draft')
    expect(liveAnswerView(drafted, { active: true, reviewed: true })).toMatchObject({ label: 'reviewing' })
    // The publication starts: still the draft.
    const started = liveAfterRow(drafted, 'inqtrix.answer.started')
    expect(liveAnswerView(started, { active: true, reviewed: true })).toMatchObject({ label: 'reviewing' })
    // Published: the text stands without a label until the published text replaces it.
    const published = liveAfterRow(started, 'inqtrix.answer.ready')
    expect(liveAnswerView(published, { active: true, reviewed: true }))
      .toEqual({ kind: 'text', label: null, streaming: false, text: 'Die Antwort.' })
    expect(liveAnswerView(liveAfterRow(published, 'inqtrix.run.completed'), { active: false, reviewed: true }))
      .toMatchObject({ label: null, text: 'Die Antwort.' })
  })

  it('discards the live text of an attempt at a live gap and says the answer follows', () => {
    const live = applyAll(frames(['Die Antwort ', 'läuft']))
    const gapped = applyLiveGap(live, {
      earliest_ordinal: 2,
      message: { attempt: 1, message_id: 'msg_a_1_3' },
      requested_ordinal: 2,
      run_id: 'run-1',
      scope: 'live',
      type: 'inqtrix.stream.gap',
    })
    expect(liveAnswerView(gapped, RUNNING)).toEqual({ kind: 'broken_off' })
    // No further frame of that attempt is applied.
    expect(applyAnswerFrame(gapped, frame(2, 17, ' weiter'))).toBe(gapped)
    // The next message shows again, whole.
    expect(shownText(applyAll(frames(['Neu.'], { messageId: 'msg_a_1_7' }), gapped))).toBe('Neu.')
    // A gap of an older attempt leaves the newer one standing.
    const newer = applyAll(frames(['Zweiter.'], { attempt: 2 }), live)
    expect(applyLiveGap(newer, { message: { attempt: 1, message_id: 'msg_a_1_3' }, scope: 'live' })).toBe(newer)
  })

  it('discards a live text the run never published when the run ends', () => {
    const live = applyAll(frames(['Halb geschrie']))
    for (const end of ['inqtrix.run.cancelled', 'inqtrix.run.failed', 'inqtrix.run.completed']) {
      const ended = liveAfterRow(live as LiveAnswer, end)
      expect(liveAnswerView(ended, { active: false, reviewed: true })).toBeNull()
      // A frame that comes after the end is no live text any more.
      expect(applyAnswerFrame(ended, frame(0, 0, 'Nachzügler', { messageId: 'msg_a_1_9' }))).toBe(ended)
    }
  })

  it('says that the stream carries no live text until a frame arrives again', () => {
    const degraded = liveDegraded(undefined)
    expect(liveTextDegraded(degraded)).toBe(true)
    expect(liveTextDegraded(applyAnswerFrame(degraded, frame(0, 0, 'Wieder da')))).toBe(false)
    expect(liveTextDegraded(liveAfterRow(degraded, 'inqtrix.run.completed'))).toBe(false)
  })
})

function agentRun(): AgentRunRecord {
  return agentRunFromSummary({
    access: { mode: 'owner' },
    run_id: 'run-1', status: 'running', queue_position: null, question: 'Frage', stack: 'default',
    mode: 'agent_kernel', kind: 'agent', agent_overrides: {}, created_at: 1_700_000_000,
    started_at: 1_700_000_001, finished_at: null, elapsed_seconds: null, snapshot: {}, error: null,
    events_url: '/v1/runs/run-1/events',
  })
}

function answerFrame(data: Record<string, unknown>): ResearchRunEvent {
  return { type: 'inqtrix.answer.delta', run_id: 'run-1', segment_id: 'seg_1', attempt: 1, data } as unknown as ResearchRunEvent
}

function row(sequence: number, type: string, data: Record<string, unknown> = {}): ResearchRunEvent {
  return { type, run_id: 'run-1', sequence, created_at: 1_700_000_000 + sequence, data }
}

describe('the live text in the run record', () => {
  it('applies the frames that come before the publication of the answer begins', () => {
    let record = applyRunEnvelope(agentRun(), row(1, 'inqtrix.run.started'))
    for (const data of frames(['Bevor die ', 'Antwort erscheint.'], { outcome: 'answer' })) {
      record = applyRunEnvelope(record, answerFrame(data), { arrivedLive: true })
    }
    expect(record.lastSequence).toBe(1)
    expect(shownText(record.liveAnswer)).toBe('Bevor die Antwort erscheint.')

    record = applyRunEnvelope(record, row(2, 'inqtrix.answer.started', {
      artifact_id: 'answer-1', publication_id: 'pub-1', status: 'writing',
    }))
    expect(shownText(record.liveAnswer)).toBe('Bevor die Antwort erscheint.')
    record = applyRunEnvelope(record, row(3, 'inqtrix.answer.ready', { artifact_id: 'answer-1', publication_id: 'pub-1' }))
    expect(liveAnswerView(record.liveAnswer, RUNNING)).toMatchObject({ label: null, text: 'Bevor die Antwort erscheint.' })
  })

  it('takes a live gap and a degraded stream from the frames themselves', () => {
    let record = applyRunEnvelope(agentRun(), answerFrame(frame(0, 0, 'Teil')))
    record = applyRunEnvelope(record, {
      type: 'inqtrix.stream.gap', run_id: 'run-1', scope: 'live',
      message: { message_id: 'msg_a_1_3', attempt: 1 }, requested_ordinal: 1, earliest_ordinal: 1,
    } as unknown as ResearchRunEvent)
    expect(liveAnswerView(record.liveAnswer, RUNNING)).toEqual({ kind: 'broken_off' })
    record = applyRunEnvelope(record, {
      type: 'inqtrix.stream.degraded', run_id: 'run-1', reason: 'live_channel_unavailable',
    } as unknown as ResearchRunEvent)
    expect(liveTextDegraded(record.liveAnswer)).toBe(true)
    expect(record.unknownEvents).toBeUndefined()
  })

  it('ends the live text with the run', () => {
    let record = applyRunEnvelope(agentRun(), answerFrame(frame(0, 0, 'Abgebrochen mitten im')))
    expect(shownText(record.liveAnswer)).toBe('Abgebrochen mitten im')
    record = applyRunEnvelope(record, row(4, 'inqtrix.run.cancelled', { reason: 'client_requested_cancel' }))
    expect(liveAnswerView(record.liveAnswer, { active: false, reviewed: false })).toBeNull()
  })
})
