import { describe, expect, it } from 'vitest'

import { replaySteps, type RecordedFrame, type RunRecording } from './statusReplay'

// The steps of a replay: the frames of a recorded run's stream as the desk's
// reader and channel hand them to the reducer, each at the server time the
// browser got it.

const RUN = 'run_aaaa'
const OTHER = 'run_bbbb'

/** A frame of the bundled stream, as the server writes it. */
function sse(payload: Record<string, unknown>, stream = `run:${RUN}`): string {
  return `event: ${String(payload.type ?? 'ready')}\ndata: ${JSON.stringify({ ...payload, stream })}\n\n`
}

function stored(sequence: number, type: string, createdAt: number, extra: Record<string, unknown> = {}) {
  return { type, run_id: RUN, sequence, created_at: createdAt, data: {}, ...extra }
}

const MARKER = { type: 'inqtrix.stream.live', run_id: RUN, event_contract_version: 3 }
const PROGRESS = { type: 'inqtrix.operation.progress', run_id: RUN, data: { scope: 'run', scope_id: 'model_turn', seq: 1 } }

function recording(frames: Omit<RecordedFrame, 'id'>[], url = `/v1/events/stream?runs=${RUN}:0`): RunRecording {
  return {
    fall: 'case',
    run: RUN,
    kinder: [],
    frames: [{ kind: 'open', t: 999_000, url }, ...frames].map((frame) => ({ id: 'r-1', ...frame })),
    events: {},
  }
}

/** The steps as types, whether each is history, and its server time in ms. */
function described(steps: ReturnType<typeof replaySteps>) {
  return steps.map((step) => [Math.round(step.at * 1000), step.history, step.events.map((event) => event.type)])
}

describe('the steps of a status replay', () => {
  it('reads the frames of the run as the desk reads its stream: a frame split across two parts, no other subscription', () => {
    const split = sse(stored(3, 'inqtrix.agent.tool.started', 1_000.2))
    const steps = replaySteps(recording([
      { kind: 'chunk', t: 1_000_000, text: sse({ user_id: 'u', cursor: '1' }, 'user') + sse(stored(1, 'inqtrix.run.queued', 999.9)) + sse(MARKER) },
      { kind: 'chunk', t: 1_000_300, text: split.slice(0, 40) },
      { kind: 'chunk', t: 1_000_310, text: split.slice(40) + sse({ ...PROGRESS, run_id: OTHER }, `run:${OTHER}`) },
      { kind: 'chunk', t: 1_000_320, text: ': keepalive\n\n' },
      { kind: 'close', t: 1_000_400 },
    ]))

    expect(described(steps)).toEqual([
      [999_890, true, ['inqtrix.run.queued']],
      [1_000_200, false, ['inqtrix.agent.tool.started']],
    ])
    // The desk takes the subscription's name off each frame.
    expect(steps.flatMap((step) => step.events).some((event) => 'stream' in event)).toBe(false)
  })

  it('applies what a response replays before its live marker as one batch at the marker, every later frame alone, at the server time the browser got it', () => {
    // The browser's clock runs 2.5 s ahead of the server's; the fastest stored
    // event that came live took 20 ms to arrive.
    const steps = replaySteps(recording([
      { kind: 'chunk', t: 1_002_500, text: sse(stored(1, 'inqtrix.run.queued', 999.9)) + sse(stored(2, 'inqtrix.run.started', 999.95)) },
      { kind: 'chunk', t: 1_002_530, text: sse(MARKER) },
      { kind: 'chunk', t: 1_003_100, text: sse(PROGRESS) },
      { kind: 'chunk', t: 1_003_600, text: sse(stored(3, 'inqtrix.agent.tool.started', 1_001.08)) + sse(stored(4, 'inqtrix.agent.tool.finished', 1_001.05)) },
    ], `/v1/runs/${RUN}/events`))

    expect(described(steps)).toEqual([
      [1_000_010, true, ['inqtrix.run.queued', 'inqtrix.run.started']],
      [1_000_580, false, ['inqtrix.operation.progress']],
      [1_001_080, false, ['inqtrix.agent.tool.started']],
      [1_001_080, false, ['inqtrix.agent.tool.finished']],
    ])
  })

  it('leaves the frames of the transport and a stored event the run holds out, and hands a gap of live text and a degraded stream on', () => {
    const steps = replaySteps(recording([
      {
        kind: 'chunk',
        t: 1_000_000,
        text: sse(stored(1, 'inqtrix.run.started', 999.99)) + sse(MARKER) + sse(stored(2, 'inqtrix.agent.phase.changed', 999.99))
          + sse(stored(2, 'inqtrix.agent.phase.changed', 999.99))
          + sse({ type: 'inqtrix.stream.gap', run_id: RUN, scope: 'durable', last_event_sequence: 2 })
          + sse({ type: 'inqtrix.stream.unavailable' })
          + sse({ type: 'inqtrix.stream.gap', run_id: RUN, scope: 'live', message: { message_id: 'm', attempt: 1 } })
          + sse({ type: 'inqtrix.stream.degraded', run_id: RUN }),
      },
    ]))

    expect(described(steps).map(([, history, types]) => [history, types])).toEqual([
      [true, ['inqtrix.run.started']],
      [false, ['inqtrix.agent.phase.changed']],
      [false, ['inqtrix.stream.gap']],
      [false, ['inqtrix.stream.degraded']],
    ])
  })
})
