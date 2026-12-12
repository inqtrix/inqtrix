import { existsSync, readFileSync } from 'node:fs'

/** The objects of a file with one JSON object per line, and the number of
 * lines that were none; a missing file has neither. A run's report names the
 * unreadable lines instead of failing on them. */
export function readJsonLines(file) {
  const entries = []
  let unreadable = 0
  if (!existsSync(file)) return { entries, unreadable }
  for (const line of readFileSync(file, 'utf8').split('\n')) {
    if (!line) continue
    try {
      const entry = JSON.parse(line)
      if (entry !== null && typeof entry === 'object' && !Array.isArray(entry)) entries.push(entry)
      else unreadable += 1
    } catch {
      unreadable += 1
    }
  }
  return { entries, unreadable }
}
