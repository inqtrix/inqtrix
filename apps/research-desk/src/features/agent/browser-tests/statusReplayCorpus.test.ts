import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import type { RunRecording as Recording } from './statusReplay'
import { copyRecording, loadRecording, serializeCopy } from './statusReplayCorpus'

// The copies of recorded runs the status replay plays. A recording holds what
// a person asked and what the model wrote; its copy may keep none of it.

const COPIES = fileURLToPath(new URL('../../../../browser-tests/fixtures/status-replay/', import.meta.url))

/** A window this long of a text the recording holds may stand nowhere in its copy. */
const WINDOW = 21
/** Words the server publishes (event types, codes, ids of phases and tools) and
 * timestamps: none of them is something a person wrote. */
const PUBLISHED_WORD = /^[a-z][a-z_.:-]*$/
const TIMESTAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/
/** A path of the server's API: its own endpoint names, and identifiers. */
const API_PATH = /^\/v1\/[a-z0-9_./?=&:,-]*$/
/** A run of four or more letters and digits that holds a digit: an identifier, or part of one. */
const IDENTIFIER = /[A-Za-z0-9]{4,}/g

/** Where in *text* a window must be looked for: everywhere, except in a path of
 * the API the windows that hold nothing but its endpoint names. */
function checkedWindows(text: string): number[] {
  const marked = API_PATH.test(text)
    ? text.replace(IDENTIFIER, (token) => (/[0-9]/.test(token) ? '\u0000'.repeat(token.length) : token))
    : '\u0000'.repeat(text.length)
  const starts: number[] = []
  for (let start = 0; start + WINDOW <= text.length; start += 1) {
    if (marked.slice(start, start + WINDOW).includes('\u0000')) starts.push(start)
  }
  return starts
}

/** Every string *value* holds, its keys too. */
function strings(value: unknown, into: string[] = []): string[] {
  if (typeof value === 'string') into.push(value)
  else if (Array.isArray(value)) for (const item of value) strings(item, into)
  else if (value && typeof value === 'object') {
    for (const [key, item] of Object.entries(value)) {
      into.push(key)
      strings(item, into)
    }
  }
  return into
}

/** Every string of a recording: its fields, and in the text of a stream the
 * fields of each frame, its names and its comments. */
function recordingStrings(recording: Recording): string[] {
  const { frames, ...rest } = recording
  const found = strings(rest)
  for (const { text, ...frame } of frames) {
    strings(frame, found)
    if (text === undefined) continue
    if (frame.kind !== 'chunk') {
      found.push(text)
      continue
    }
    for (const line of text.split('\n')) {
      const field = /^([a-z]*): ?(.*)$/.exec(line)
      if (!field) continue
      if (field[1] === 'data') strings(JSON.parse(field[2]), found)
      else found.push(field[2])
    }
  }
  return found
}

/** The windows of the recording's texts that stand in the copy. */
function leaks(source: Recording, copy: Recording): string[] {
  const windows = new Set<string>()
  for (const text of recordingStrings(copy)) {
    for (let start = 0; start + WINDOW <= text.length; start += 1) windows.add(text.slice(start, start + WINDOW))
  }
  const found = new Set<string>()
  for (const text of recordingStrings(source)) {
    if (text.length < WINDOW || PUBLISHED_WORD.test(text) || TIMESTAMP.test(text)) continue
    for (const start of checkedWindows(text)) {
      const window = text.slice(start, start + WINDOW)
      if (window.trim() && windows.has(window)) found.add(window)
    }
  }
  return [...found]
}

const encoder = new TextEncoder()

/** A value as a shape: every number, flag and event type as it stands, every
 * other string as its UTF-8 size. */
function shape(value: unknown): unknown {
  if (typeof value === 'string') return value.startsWith('inqtrix.') ? value : encoder.encode(value).byteLength
  if (Array.isArray(value)) return value.map(shape)
  if (value && typeof value === 'object') {
    return Object.entries(value).map(([key, item]) => [encoder.encode(key).byteLength, shape(item)])
  }
  return value
}

/** A recording as a shape but for its name, the text of its stream line by line. */
function recordingShape(recording: Recording): unknown {
  const { frames, ...rest } = { ...recording, fall: '' }
  return [shape(rest), frames.map(({ text, ...frame }) => [
    shape(frame),
    frame.kind === 'chunk'
      ? (text ?? '').split('\n').map((line) => {
        const field = /^([a-z]*): ?(.*)$/.exec(line)
        if (!field) return line
        return [field[1], shape(field[1] === 'data' ? JSON.parse(field[2]) : field[2])]
      })
      : shape(text),
  ])]
}

/** The frames of the stream of *recording* with their payloads, in order. */
function streamFrames(recording: Recording): Record<string, unknown>[] {
  return recording.frames.flatMap((frame) => (frame.kind === 'chunk'
    ? [...(frame.text ?? '').matchAll(/^data: (.*)$/gm)].map((match) => JSON.parse(match[1]) as Record<string, unknown>)
    : []))
}

// A recording in the current format, with every kind of text a run carries.
const RUN = 'run_0f1e2d3c4b5a69788796a5b4c3d2e1f0'
const CHILD = 'run_a1b2c3d4e5f60718293a4b5c6d7e8f90'
const USER = '1dfe33b6-f88d-4e77-93fa-0abf6d805c33'
const CALL = 'call_Xy7QpLm2RtVb8NcK4WzJ6HdF'
const APPROVAL = 'apr_0f1e2d3c4b5a_tool_9a8b7c6d5e4f'
/** An identifier whose part from the run id holds digits only. */
const ANSWER_ID = 'art_271828182845_answer'
const QUESTION = 'Welche Pflichten bringt die neue Verordnung für kleine Betriebe?'
const ANSWER = ['Die Pflichten gelten ab März 2027 für alle Betriebe. ', 'Kleine Betriebe erhalten Übergangsfristen.']
const NARRATION = 'Ich prüfe zuerst die amtlichen Quellen.'
const TODO = 'Amtliche Quellen und Fristen vergleichen'
const SOURCE_URL = 'https://www.example.org/verordnung/kleine-betriebe'
const QUERY = 'pflichten verordnung kleine betriebe'
/** A text of one lowercase word: its shape is a code's, its key says it is text. */
const ONE_WORD = 'zusammenfassen'
const TEXTS = [QUESTION, ...ANSWER, NARRATION, TODO, SOURCE_URL, QUERY, ONE_WORD]

/** One SSE frame as the server writes it: its type as the event name, the
 * payload with spaces after its separators. */
function frame(payload: Record<string, unknown>): string {
  const spaced = (value: unknown): string => (Array.isArray(value)
    ? `[${value.map(spaced).join(', ')}]`
    : value && typeof value === 'object'
      ? `{${Object.entries(value).map(([key, item]) => `${JSON.stringify(key)}: ${spaced(item)}`).join(', ')}}`
      : JSON.stringify(value))
  return `event: ${String(payload.type)}\ndata: ${spaced(payload)}\n\n`
}

function stored(sequence: number, type: string, data: Record<string, unknown>, extra: Record<string, unknown> = {}) {
  return { type, run_id: RUN, sequence, created_at: 1_797_000_000 + sequence / 10, schema_version: 1, segment_id: 'seg_9788796a5b4c3d2e1f0_1', attempt: 1, invocation_id: null, data, ...extra }
}

const STORED = [
  stored(1, 'inqtrix.run.queued', { status: 'queued', queue_position: 1 }),
  stored(2, 'inqtrix.run.started', { status: 'running', snapshot: { current_node: 'agent_kernel', source_quality_score: 0.5 } }),
  stored(3, 'inqtrix.agent.tool.started', { tool: 'web_instant', tool_call_id: CALL, args_preview: QUERY }, { invocation_id: CALL }),
  stored(4, 'inqtrix.agent.approval.requested', { approval_id: APPROVAL, kind: 'tool' }),
  stored(5, 'inqtrix.agent.todo.updated', { todos: [{ content: TODO, status: 'in_progress' }, { content: ONE_WORD, status: 'pending' }] }),
  stored(6, 'inqtrix.agent.narration', { narration_id: 'n-1', kind: 'intent', text: NARRATION, template_key: 'kernel_review_running', language: 'de' }, { schema_version: 2 }),
  stored(7, 'inqtrix.agent.child.progress', { child_run_id: CHILD, task_id: CALL, path: [CHILD], run_status: 'running', message: QUESTION }),
  stored(8, 'inqtrix.agent.tool.finished', { tool: 'web_instant', tool_call_id: CALL, status: 'completed', sources: [{ url: SOURCE_URL, title: NARRATION }] }, { invocation_id: CALL }),
  stored(9, 'inqtrix.answer.started', { artifact_id: ANSWER_ID, publication_id: 'pub_271828182845_answer', status: 'writing' }),
  stored(10, 'inqtrix.run.completed', { status: 'completed', result_url: `/v1/runs/${RUN}/result` }),
]

const DELTAS = ANSWER.map((delta, ordinal) => ({
  type: 'inqtrix.answer.delta', run_id: RUN, segment_id: 'seg_9788796a5b4c3d2e1f0_1', attempt: 1,
  data: {
    message: { message_id: 'msg_96a5b4c3d2e1_1_3', attempt: 1 }, ordinal,
    offset: encoder.encode(ANSWER.slice(0, ordinal).join('')).byteLength, delta, after_sequence: 8, received_at: 1_797_000_000.95 + ordinal / 100,
  },
}))

function recording(): Recording {
  const live = (payload: Record<string, unknown>) => frame({ ...payload, stream: `run:${RUN}` })
  return {
    fall: 'recorded',
    run: RUN,
    kinder: [CHILD],
    aufgenommen: '2026-12-14T11:07:47.932Z',
    posts: [{ t: 1_797_000_000_400, path: `/v1/runs/${RUN}/approvals/${APPROVAL}` }],
    frames: [
      { id: '1797000000000-1', t: 1_797_000_000_000, kind: 'open', url: `/v1/events/stream?runs=${RUN}:0&user_after=60320`, status: 200 },
      { id: '1797000000000-1', t: 1_797_000_000_010, kind: 'chunk', text: `event: ready\ndata: ${JSON.stringify({ user_id: USER, cursor: '60320', stream: 'user' })}\n\n` },
      { id: '1797000000000-1', t: 1_797_000_000_020, kind: 'chunk', text: STORED.slice(0, 2).map(live).join('') + live({ type: 'inqtrix.stream.live', run_id: RUN, event_contract_version: 3 }) },
      { id: '1797000000000-1', t: 1_797_000_000_500, kind: 'chunk', text: STORED.slice(2, 8).map(live).join('') },
      { id: '1797000000000-1', t: 1_797_000_000_960, kind: 'chunk', text: DELTAS.map(live).join('') },
      { id: '1797000000000-1', t: 1_797_000_001_000, kind: 'chunk', text: ': keepalive\n\n' },
      { id: '1797000000000-1', t: 1_797_000_001_010, kind: 'chunk', text: STORED.slice(8).map(live).join('') },
      { id: '1797000000000-1', t: 1_797_000_001_020, kind: 'error', text: 'AbortError: signal is aborted without reason' },
    ],
    events: { [RUN]: STORED, [CHILD]: [{ ...stored(1, 'inqtrix.run.queued', { status: 'queued' }), run_id: CHILD }] },
  }
}

describe('a synthetic copy of a recorded run', () => {
  it('keeps every frame and event of the recording with its types, order, times, counters and sizes', () => {
    const source = recording()
    const copy = copyRecording(source, 'synthetic')

    expect(copy.fall).toBe('synthetic')
    expect(recordingShape(copy)).toEqual(recordingShape(source))
    // What the replay and the status display read stays as the server wrote it.
    expect(streamFrames(copy).map((item) => [item.type, item.sequence, item.created_at])).toEqual(
      streamFrames(source).map((item) => [item.type, item.sequence, item.created_at]),
    )
    const words = (item: Recording) => streamFrames(item).map((payload) => {
      const data = (payload.data ?? {}) as Record<string, unknown>
      return [data.tool, data.template_key, data.status, data.kind, data.run_status]
    })
    expect(words(copy)).toEqual(words(source))
    expect(copy.aufgenommen).toBe(source.aufgenommen)
  })

  it('holds no text of the recording, and gives each identifier one stand-in of its shape wherever it recurs', () => {
    const source = recording()
    const copy = copyRecording(source, 'synthetic')
    const copied = recordingStrings(copy)

    for (const text of TEXTS) expect(copied.filter((item) => item.includes(text))).toEqual([])
    expect(leaks(source, copy)).toEqual([])
    // Every identifier is replaced, by a stand-in of its shape ...
    for (const id of [RUN, CHILD, USER, CALL, APPROVAL, ANSWER_ID]) expect(copied.filter((item) => item.includes(id))).toEqual([])
    expect(copy.run).toMatch(/^run_[0-9a-f]{32}$/)
    expect(copy.kinder[0]).toMatch(/^run_[0-9a-f]{32}$/)
    // ... the same one wherever it recurs: in the stored events, the stream's
    // frames and its subscription, the request, a path and a child's row.
    const frames = streamFrames(copy)
    const childRow = frames.find((item) => item.type === 'inqtrix.agent.child.progress')?.data as Record<string, unknown>
    expect(Object.keys(copy.events)).toEqual([copy.run, copy.kinder[0]])
    expect(new Set(copy.events[copy.run].map((row) => (row as { run_id: string }).run_id))).toEqual(new Set([copy.run]))
    expect(new Set(frames.filter((item) => item.stream !== 'user').map((item) => item.stream))).toEqual(new Set([`run:${copy.run}`]))
    const cursor = frames.find((item) => item.stream === 'user')?.cursor
    expect(copy.frames[0].url).toBe(`/v1/events/stream?runs=${copy.run}:0&user_after=${String(cursor)}`)
    expect(childRow.child_run_id).toBe(copy.kinder[0])
    expect(childRow.path).toEqual([copy.kinder[0]])
    expect(String((frames.at(-1)?.data as Record<string, unknown>).result_url)).toBe(`/v1/runs/${copy.run}/result`)
    const calls = frames
      .flatMap((item) => [item.invocation_id, (item.data as Record<string, unknown> | undefined)?.tool_call_id])
      .filter((value) => typeof value === 'string')
    expect(new Set(calls).size).toBe(1)
    expect(calls[0]).toMatch(/^call_[A-Za-z0-9]{24}$/)
    expect(childRow.task_id).toBe(calls[0])
  })

  it('keeps the live text a chain the desk accepts: each part as many UTF-8 bytes as the part it stands for', () => {
    const deltas = streamFrames(copyRecording(recording(), 'synthetic'))
      .filter((item) => item.type === 'inqtrix.answer.delta')
      .map((item) => item.data as { delta: string; offset: number })

    expect(deltas.map((item) => encoder.encode(item.delta).byteLength)).toEqual(ANSWER.map((part) => encoder.encode(part).byteLength))
    expect(deltas[1].offset).toBe(deltas[0].offset + encoder.encode(deltas[0].delta).byteLength)
  })
})

/** The recordings the committed copies were made from, by the name of their
 * copy: `INQTRIX_STATUS_RECORDINGS="<name>=<recording>,..."`. The recordings
 * stay with the operator; without them these tests show as skipped. */
const RECORDINGS = new Map(
  (process.env.INQTRIX_STATUS_RECORDINGS ?? '').split(',').filter(Boolean).map((pair) => {
    const at = pair.indexOf('=')
    return [pair.slice(0, at), pair.slice(at + 1)] as const
  }),
)

describe.runIf(RECORDINGS.size > 0)('the committed copies of recorded runs', () => {
  const names = readdirSync(COPIES).filter((file) => file.endsWith('.json')).map((file) => file.slice(0, -'.json'.length)).sort()

  it.each(names)('%s is what the tool makes of its recording and holds none of its texts', (name) => {
    expect(RECORDINGS.has(name), `${name} needs its recording`).toBe(true)
    const committed = readFileSync(`${COPIES}${name}.json`, 'utf-8')
    const source = loadRecording(RECORDINGS.get(name) ?? '')

    expect(leaks(source, JSON.parse(committed) as Recording)).toEqual([])
    expect(serializeCopy(copyRecording(source, name))).toBe(committed)
  })
})
