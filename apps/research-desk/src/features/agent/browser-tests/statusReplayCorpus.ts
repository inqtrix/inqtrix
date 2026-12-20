/**
 * Synthetic copies of recorded agent runs: the data the status replay plays
 * (`StatusReplayFixture.tsx`).
 *
 * A recording holds what a person asked and what the model wrote, so it stays
 * outside the repository. Its copy keeps what the replay and the status display
 * read: every frame and event with its type, order, times, counters and sizes,
 * and the words the server publishes (event types, codes, ids of phases and
 * tools, template keys). Every text becomes a neutral placeholder of the same
 * UTF-8 size that keeps its spaces and line breaks; every identifier becomes a
 * stand-in of the same shape, the same one wherever it recurs, also inside a
 * longer value such as a subscription or a path.
 *
 * From `apps/research-desk`, with the recordings to copy, each under the name of
 * its copy:
 *
 *   node src/features/agent/browser-tests/statusReplayCorpus.ts <out dir> <name>=<recording> ...
 *
 * A recording is a file of the current format, or the folder of a run in the
 * earlier one (`sse.jsonl` with the page's responses, `db-<run>.json` with the
 * stored events in `run_events`). `statusReplayCorpus.test.ts` checks the
 * copies against their recordings when `INQTRIX_STATUS_RECORDINGS` names them.
 */
import { mkdirSync, readFileSync, statSync, writeFileSync } from 'node:fs'
import { basename, join, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

import type { RecordedFrame, RunRecording } from './statusReplay'

/** The fields that hold what a person or a model wrote, whatever their shape. */
const TEXT_FIELDS: ReadonlySet<string> = new Set([
  'answer', 'args_preview', 'body', 'caption', 'claim', 'comment', 'content', 'delta', 'description',
  'detail', 'details', 'error', 'excerpt', 'file_name', 'filename', 'finding', 'heading', 'label',
  'last_message', 'markdown', 'message', 'missing', 'name', 'note', 'prompt', 'query', 'question',
  'question_full', 'quote', 'quote_preview', 'snippet', 'summary', 'text', 'title', 'url',
])

/** A word the server publishes, or a path of its API, once the identifiers in it are out. */
const PUBLISHED = /^[a-z0-9_.:/?=&,+-]*$/
/** A run of four or more letters and digits; one that holds a digit is an
 * identifier, or part of one (a run id may end in digits only). */
const IDENTIFIER = /[A-Za-z0-9]{4,}/g
const TIMESTAMP = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/
const PLACEHOLDER = 'loremipsumdolorsitametconsecteturadipiscingelitseddoeiusmodtemporincididuntutlaboreetdoloremagnaaliqua'

const isIdentifier = (token: string) => /[0-9]/.test(token)

/** The stand-ins of one copy: each identifier gets one, derived from the
 * identifier itself, so a recording always gets the same copy. A stand-in
 * keeps the kind of each character (digit, small or capital letter, hex
 * staying hex) and differs from the identifier at every place, so no part of
 * it, together with the words around it, reads as in the recording. */
function standIns(): (token: string) => string {
  const given = new Map<string, string>()
  const taken = new Set<string>()
  return (token) => {
    const known = given.get(token)
    if (known !== undefined) return known
    const hex = /^[0-9a-f]+$/.test(token)
    for (let round = 0; ; round += 1) {
      let state = 0x811c9dc5
      for (const char of `${round}:${token}`) state = Math.imul(state ^ char.charCodeAt(0), 0x01000193) >>> 0
      const standIn = [...token].map((char) => {
        state ^= state << 13
        state ^= state >>> 17
        state ^= state << 5
        state >>>= 0
        const alphabet = (/[0-9]/.test(char) ? '0123456789'
          : hex ? 'abcdef'
            : /[a-z]/.test(char) ? 'abcdefghijklmnopqrstuvwxyz' : 'ABCDEFGHIJKLMNOPQRSTUVWXYZ').replace(char, '')
        return alphabet[state % alphabet.length]
      }).join('')
      if (!taken.has(standIn)) {
        given.set(token, standIn)
        taken.add(standIn)
        return standIn
      }
    }
  }
}

/** A neutral text of the same UTF-8 size as *text*, with its spaces and line breaks. */
function placeholder(text: string): string {
  let written = 0
  let out = ''
  for (const char of text) {
    if (/\s/.test(char)) {
      out += char
      continue
    }
    const code = char.codePointAt(0) ?? 0
    for (let bytes = code < 0x80 ? 1 : code < 0x800 ? 2 : code < 0x10000 ? 3 : 4; bytes > 0; bytes -= 1) {
      out += PLACEHOLDER[written % PLACEHOLDER.length]
      written += 1
    }
  }
  return out
}

type Copier = {
  string: (value: string, field: string) => string
  value: (value: unknown, field: string) => unknown
}

function copier(): Copier {
  const standIn = standIns()
  const string = (value: string, field: string): string => {
    if (TIMESTAMP.test(value)) return value
    if (!TEXT_FIELDS.has(field) && !value.includes('://')) {
      const word = value.replace(IDENTIFIER, (token) => (isIdentifier(token) ? '' : token))
      if (PUBLISHED.test(word)) return value.replace(IDENTIFIER, (token) => (isIdentifier(token) ? standIn(token) : token))
    }
    return placeholder(value)
  }
  const value = (item: unknown, field: string): unknown => {
    if (typeof item === 'string') return string(item, field)
    if (Array.isArray(item)) return item.map((entry) => value(entry, field))
    if (item && typeof item === 'object') {
      return Object.fromEntries(Object.entries(item).map(([key, entry]) => [string(key, ''), value(entry, key)]))
    }
    return item
  }
  return { string, value }
}

/** A JSON text as the server writes the payload of a run event: a space after each separator. */
function spaced(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(spaced).join(', ')}]`
  if (value && typeof value === 'object') {
    return `{${Object.entries(value).map(([key, item]) => `${JSON.stringify(key)}: ${spaced(item)}`).join(', ')}}`
  }
  return JSON.stringify(value)
}

/** The text of a chunk of a stream, field by field: a frame's payload as JSON
 * in the style it came in, its name, its id and a comment as words. */
function copyStream(text: string, copy: Copier): string {
  return text.split('\n').map((line) => {
    const field = /^([a-z]*):( ?)(.*)$/.exec(line)
    if (!field) return line === '' ? line : copy.string(line, 'text')
    const [, name, space, content] = field
    if (name !== 'data') return `${name}:${space}${copy.string(content, name)}`
    const payload = copy.value(JSON.parse(content), '')
    return `data:${space}${content.includes('": ') ? spaced(payload) : JSON.stringify(payload)}`
  }).join('\n')
}

/** The synthetic copy of *recording*, under *name*. */
export function copyRecording(recording: RunRecording, name: string): RunRecording {
  const copy = copier()
  const { frames, ...rest } = recording
  return {
    ...(copy.value(rest, '') as Omit<RunRecording, 'frames'>),
    fall: name,
    // A part's request is a path of the API; its text is the stream it carried.
    frames: frames.map((frame) => Object.fromEntries(Object.entries(frame).map(([key, item]) => [
      key,
      key === 'url' ? copy.string(String(item), 'path')
        : key === 'text' && frame.kind === 'chunk' ? copyStream(String(item), copy)
          : copy.value(item, key),
    ])) as RecordedFrame),
  }
}

/** A copy as its file holds it: one frame and one event per line. */
export function serializeCopy(copy: RunRecording): string {
  const { frames, events, ...head } = copy
  return [
    `${JSON.stringify(head).slice(0, -1)},"frames":[`,
    frames.map((frame) => JSON.stringify(frame)).join(',\n'),
    '],"events":{',
    Object.entries(events)
      .map(([run, rows]) => `${JSON.stringify(run)}:[\n${rows.map((row) => JSON.stringify(row)).join(',\n')}\n]`)
      .join(',\n'),
    '}}\n',
  ].join('\n')
}

/** A recording from a file of the current format or the folder of a run in the earlier one. */
export function loadRecording(source: string): RunRecording {
  if (statSync(source).isFile()) return JSON.parse(readFileSync(source, 'utf-8')) as RunRecording
  const frames = readFileSync(join(source, 'sse.jsonl'), 'utf-8')
    .split('\n').filter(Boolean).map((line) => JSON.parse(line) as RecordedFrame)
  const run = frames.map((frame) => /^\/v1\/runs\/([^/?]+)\/events/.exec(frame.url ?? '')?.[1]).find(Boolean)
  if (!run) throw new Error(`${source}: sse.jsonl holds no stream of a run.`)
  const rows = (JSON.parse(readFileSync(join(source, `db-${run}.json`), 'utf-8')) as {
    run_events: RunRecording['events'][string]
  }).run_events
  const events: RunRecording['events'] = {}
  for (const row of rows) (events[row.run_id] ??= []).push(row)
  return { fall: basename(source), run, kinder: Object.keys(events).filter((id) => id !== run), frames, events }
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  const [out, ...pairs] = process.argv.slice(2)
  if (!out || pairs.length === 0) throw new Error('Usage: statusReplayCorpus.ts <out dir> <name>=<recording> ...')
  mkdirSync(out, { recursive: true })
  for (const pair of pairs) {
    const at = pair.indexOf('=')
    const name = pair.slice(0, at)
    writeFileSync(join(out, `${name}.json`), serializeCopy(copyRecording(loadRecording(pair.slice(at + 1)), name)))
    console.log(`${name}: copied`)
  }
}
