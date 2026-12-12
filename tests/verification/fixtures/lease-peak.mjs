import { existsSync } from 'node:fs'
import { join } from 'node:path'

import { readJsonLines } from './json-lines.mjs'

/** The ledger of collaboration session leases the scenarios keep
 * (`e2e/fixtures.ts`), one per verification run: a lease as
 * `{account, at, status}`, a wait of the pacing before a case as `{at, paced}`. */
export const LEASE_LEDGER_FILE = 'collaboration-leases.jsonl'
/** The service issues at most this many leases per account and minute. */
export const LEASE_SERVICE_LIMIT = 30
export const LEASE_WINDOW_MS = 60_000
/** The scenarios keep a visible distance to the service's limit. */
export const LEASE_TARGET_PER_MINUTE = 20
// Measured on 28 cases of the fault scenarios: a case takes at most about
// four leases of an account.
export const LEASE_CASE_HEADROOM = 4
/** Before a case starts, each account has at most this many leases in the
 * last minute, which leaves LEASE_CASE_HEADROOM for the case itself. */
export const LEASE_START_CEILING = LEASE_TARGET_PER_MINUTE - LEASE_CASE_HEADROOM
export const LEASE_MAX_WAIT_MS = 70_000

/** The entries of a ledger and the number of its lines that were no entry. */
export function readLeaseLedger(ledger) {
  const { entries, unreadable } = readJsonLines(ledger)
  const valid = entries.filter((entry) => typeof entry.at === 'number')
  return { entries: valid, unreadable: unreadable + entries.length - valid.length }
}

function isLease(entry) {
  return typeof entry.account === 'string' && typeof entry.status === 'number'
}

/** How long to wait before a case until no account has more than
 * LEASE_START_CEILING leases in the last minute; 0 when none has. */
export function leaseWait(entries, now) {
  const recent = new Map()
  for (const entry of entries) {
    // The service counts a lease issued exactly one minute ago as well.
    if (!isLease(entry) || entry.status >= 400 || entry.at < now - LEASE_WINDOW_MS) continue
    recent.set(entry.account, [...(recent.get(entry.account) ?? []), entry.at])
  }
  let wait = 0
  for (const times of recent.values()) {
    if (times.length <= LEASE_START_CEILING) continue
    const sorted = [...times].sort((left, right) => left - right)
    // Once this lease has left the minute, LEASE_START_CEILING remain.
    const leaving = sorted[times.length - LEASE_START_CEILING - 1]
    wait = Math.max(wait, leaving + LEASE_WINDOW_MS - now + 250)
  }
  return wait
}

/** The most leases each account got within one minute of the run, the number
 * of leases the service refused with 429, how long the run waited before
 * cases to keep its distance, and the unreadable lines. Null without a
 * ledger, for a run in which no scenario opened a document. */
export function leasePeaks(reportDirectory) {
  if (!reportDirectory) return null
  const ledger = join(reportDirectory, LEASE_LEDGER_FILE)
  if (!existsSync(ledger)) return null
  const { entries, unreadable } = readLeaseLedger(ledger)
  const issued = new Map()
  let refused = 0
  let pacedCases = 0
  let pacedMs = 0
  for (const entry of entries) {
    // A wait of the pacing before a case, no lease.
    if (typeof entry.paced === 'number') {
      pacedCases += 1
      pacedMs += entry.paced
      continue
    }
    if (!isLease(entry)) continue
    if (entry.status === 429) refused += 1
    if (entry.status >= 400) continue
    issued.set(entry.account, [...(issued.get(entry.account) ?? []), entry.at])
  }
  const peaks = {}
  for (const [account, times] of issued) {
    const sorted = [...times].sort((left, right) => left - right)
    let peak = 0
    let first = 0
    for (let last = 0; last < sorted.length; last += 1) {
      // The service counts a lease issued exactly one minute ago as well.
      while (sorted[last] - sorted[first] > LEASE_WINDOW_MS) first += 1
      peak = Math.max(peak, last - first + 1)
    }
    peaks[account] = peak
  }
  return { paced: { cases: pacedCases, ms: pacedMs }, peaks, refused, unreadable }
}

/** One report line with the measured peaks against the service's limit. It
 * never throws: it stands in the cleanup of a run. */
export function leasePeakLine(reportDirectory) {
  let result
  try {
    result = leasePeaks(reportDirectory)
  } catch (error) {
    return `Collaboration leases per account and minute: ledger unreadable (${error?.code ?? error?.name ?? 'error'}).`
  }
  if (!result) return 'Collaboration leases per account and minute: no ledger.'
  const parts = Object.entries(result.peaks)
    .sort(([left], [right]) => left.localeCompare(right))
    .map(([account, peak]) => `${account} ${peak}`)
  return `Collaboration leases per account and minute, highest: ${parts.join(', ') || 'none'} `
    + `(service limit ${LEASE_SERVICE_LIMIT}, target at most ${LEASE_TARGET_PER_MINUTE}); `
    + `refused with 429: ${result.refused}; `
    + `waited before ${result.paced.cases} cases, ${Math.round(result.paced.ms / 1000)} s in all.`
    + (result.unreadable > 0 ? ` Unreadable ledger lines skipped: ${result.unreadable}.` : '')
}
