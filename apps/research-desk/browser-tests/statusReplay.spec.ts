import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { expect, test, type Page } from '@playwright/test'

// The question: does the status replay hand the desk's reducer every frame and
// every event of a recorded run, once and in its order, at the server time the
// browser got it, at either speed? The page's probe counts what it handed on;
// this test reads the same recording another way, line by line, and holds the
// two equal. The recordings are synthetic copies of real runs.

const FIXTURE = '/browser-tests/fixtures/status-replay.html'
const COPIES = fileURLToPath(new URL('./fixtures/status-replay/', import.meta.url))
const NAMES = readdirSync(COPIES).filter((file) => file.endsWith('.json')).map((file) => file.slice(0, -'.json'.length)).sort()
const PAGE_CLOCK = 1_800_000_000_000

type Copy = {
  run: string
  frames: { id: string; t: number; kind: string; url?: string; text?: string }[]
  events: Record<string, { type: string; sequence: number; created_at: number }[]>
}

/** One frame or event as the replay handed it on: its type, the server time,
 * and for a stored event its sequence and creation time. */
type Handed = { type: string; at: number; sequence?: number; createdAt?: number }

type Probe = {
  state: 'loading' | 'playing' | 'done'
  applied: Handed[]
  counts: Record<string, number>
  unknownEvents?: number
  rows?: [kind: string, labelKey: string][]
}

declare global {
  interface Window {
    __statusReplay?: Probe
  }
}

function readCopy(name: string): Copy {
  return JSON.parse(readFileSync(`${COPIES}${name}.json`, 'utf-8')) as Copy
}

/**
 * What the replay must hand on, read from the recording line by line: each
 * data line of the run's stream is one frame. What the response sent before
 * its live marker arrives with the marker, and the marker itself is the
 * transport's. The times are the server's: the arrival, less the smallest lag
 * of a stored event that came after the marker.
 */
function expectedFrames(copy: Copy): Handed[] {
  const subscription = `run:${copy.run}`
  const responses = new Set(copy.frames
    .filter((frame) => frame.kind === 'open'
      && (frame.url?.startsWith('/v1/events/stream') || frame.url?.startsWith(`/v1/runs/${copy.run}/events`)))
    .map((frame) => frame.id))
  const lines = copy.frames
    .filter((frame) => frame.kind === 'chunk' && responses.has(frame.id))
    .flatMap((frame) => [...(frame.text ?? '').matchAll(/^data: (.*)$/gm)]
      .map((match) => ({ t: frame.t, payload: JSON.parse(match[1]) as Record<string, unknown> })))
    .filter(({ payload }) => payload.stream === undefined || payload.stream === subscription)
  const markers = lines.flatMap((line, index) => (line.payload.type === 'inqtrix.stream.live' ? [index] : []))
  expect(markers, 'one live marker in the recorded stream').toHaveLength(1)
  const [marker] = markers
  const offset = Math.min(...lines.slice(marker + 1)
    .filter(({ payload }) => typeof payload.sequence === 'number')
    .map(({ t, payload }) => t / 1000 - (payload.created_at as number)))
  return lines.flatMap(({ t, payload }, index) => (index === marker ? [] : [{
    type: String(payload.type),
    at: (index < marker ? lines[marker].t : t) / 1000 - offset,
    ...(typeof payload.sequence === 'number' ? { sequence: payload.sequence, createdAt: payload.created_at as number } : {}),
  }]))
}

function countByType(frames: readonly Handed[]): Record<string, number> {
  const counts: Record<string, number> = {}
  for (const { type } of frames) counts[type] = (counts[type] ?? 0) + 1
  return counts
}

/** Plays *name* at *speed* on a stopped page clock, moving it on by the
 * recording's own length at that speed: the replay ends within that time. */
async function replay(page: Page, name: string, speed: number, expected: readonly Handed[]): Promise<Probe> {
  await page.clock.install({ time: PAGE_CLOCK })
  await page.clock.pauseAt(PAGE_CLOCK + 1_000)
  await page.goto(`${FIXTURE}?case=${name}&speed=${speed}`)
  await expect.poll(() => page.evaluate(() => window.__statusReplay?.state)).toBe('playing')
  const length = (expected.at(-1)!.at - expected[0].at) * 1000
  await page.clock.runFor(Math.ceil(length / speed) + 1)
  await expect(page.getByTestId('status-replay')).toHaveAttribute('data-replay-state', 'done')
  return page.evaluate(() => window.__statusReplay!)
}

/** The probe against the recording: the same frames and events in the same
 * order, counted by type, each at the recording's server time within half a
 * millisecond of the page's timers, stretched by the speed (and a float's
 * last digits at this size of a timestamp). */
function expectHandedAsRecorded(probe: Probe, expected: readonly Handed[], speed: number) {
  const without = ({ createdAt, sequence, type }: Handed) => ({ createdAt, sequence, type })
  expect(probe.counts).toEqual(countByType(expected))
  expect(probe.applied.map(without)).toEqual(expected.map(without))
  const drift = Math.max(...probe.applied.map((frame, index) => Math.abs(frame.at - expected[index].at)))
  expect(drift).toBeLessThanOrEqual(0.000_5 * speed + 0.000_001)
}

const messages: string[] = []

test.beforeEach(async ({ page }) => {
  messages.length = 0
  await page.addInitScript(() => window.localStorage.setItem('inqtrix.researchDesk.locale', 'de'))
  page.on('pageerror', (error) => {
    throw error
  })
  page.on('console', (message) => {
    if (message.type() === 'error' || message.type() === 'warning') messages.push(`${message.type()}: ${message.text()}`)
  })
})

for (const name of NAMES) {
  test(`replays ${name} through the reducer: every frame and event once, in order, at the server time the browser got it`, async ({ page }) => {
    const copy = readCopy(name)
    const expected = expectedFrames(copy)
    // The stored events the stream brought are the run's stored events.
    expect(expected.filter((frame) => frame.sequence !== undefined).map(({ sequence, type, createdAt }) => [sequence, type, createdAt]))
      .toEqual(copy.events[copy.run].map((event) => [event.sequence, event.type, event.created_at]))

    const probe = await replay(page, name, 1, expected)

    expectHandedAsRecorded(probe, expected, 1)
    // A run of the earlier format carries the parts of its published answer
    // as stored events of a type the catalog no longer names: counted, never
    // applied, and said once.
    const retired = expected.filter((frame) => frame.type === 'inqtrix.output_text.delta').length
    expect(probe.unknownEvents).toBe(retired)
    expect(messages).toEqual(retired > 0
      ? [expect.stringContaining('Run event type inqtrix.output_text.delta is neither handled by this page nor named by the server')]
      : [])
  })
}

test('replays a run ten times faster and keeps the server time of each frame', async ({ page }) => {
  const expected = expectedFrames(readCopy('child-run'))

  const probe = await replay(page, 'child-run', 10, expected)

  expectHandedAsRecorded(probe, expected, 10)
})

test('shows the stored activity of a run of the earlier format as the rows its catalog entry presents', async ({ page }) => {
  const expected = expectedFrames(readCopy('legacy-no-tools'))

  const probe = await replay(page, 'legacy-no-tools', 1, expected)

  // Three stored activities: the start and the end of one model turn share
  // their activity id and are one row, the review's findings are the second.
  expect(expected.filter((frame) => frame.type === 'inqtrix.agent.activity')).toHaveLength(3)
  expect(probe.rows?.filter(([kind, labelKey]) => kind === 'presented' && labelKey === 'agent.timeline.storedActivity'))
    .toHaveLength(2)
})
