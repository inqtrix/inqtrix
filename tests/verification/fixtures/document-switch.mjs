import { appendFileSync, mkdirSync } from 'node:fs'
import { join } from 'node:path'

import { readJsonLines } from './json-lines.mjs'

/** How long the editor takes to switch to another document in the browser
 * scenarios: from the click on the document in the sidebar until the editor's
 * surface names it (`openDocument` in the collaboration scenarios). One entry
 * `{at, ms}` per switch, in the run's report directory. */
export const DOCUMENT_SWITCH_FILE = 'document-switches.jsonl'

export function recordDocumentSwitch(reportDirectory, milliseconds, now = Date.now()) {
  mkdirSync(reportDirectory, { recursive: true })
  appendFileSync(join(reportDirectory, DOCUMENT_SWITCH_FILE), `${JSON.stringify({ at: now, ms: milliseconds })}\n`)
}

/** Number, median and highest of the recorded switches and the unreadable
 * lines; null without a report directory. */
export function documentSwitches(reportDirectory) {
  if (!reportDirectory) return null
  const { entries, unreadable } = readJsonLines(join(reportDirectory, DOCUMENT_SWITCH_FILE))
  const times = entries.map((entry) => entry.ms).filter((ms) => typeof ms === 'number' && Number.isFinite(ms))
  const skipped = unreadable + entries.length - times.length
  if (times.length === 0) return { count: 0, highest: null, median: null, unreadable: skipped }
  const sorted = [...times].sort((left, right) => left - right)
  const middle = Math.floor(sorted.length / 2)
  const median = sorted.length % 2 === 1 ? sorted[middle] : Math.round((sorted[middle - 1] + sorted[middle]) / 2)
  return { count: sorted.length, highest: sorted[sorted.length - 1], median, unreadable: skipped }
}

/** One report line on the switches. It never throws: it stands in the
 * cleanup of a run. */
export function documentSwitchLine(reportDirectory) {
  const name = 'Document switches until the editor names the document'
  let result
  try {
    result = documentSwitches(reportDirectory)
  } catch (error) {
    return `${name}: record unreadable (${error?.code ?? error?.name ?? 'error'}).`
  }
  const skipped = result && result.unreadable > 0 ? ` Unreadable lines skipped: ${result.unreadable}.` : ''
  if (!result || result.count === 0) return `${name}: none recorded.${skipped}`
  return `${name}: ${result.count}, median ${result.median} ms, highest ${result.highest} ms.${skipped}`
}
