import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import {
  LEASE_LEDGER_FILE,
  LEASE_START_CEILING,
  LEASE_WINDOW_MS,
  leasePeakLine,
  leasePeaks,
  leaseWait,
  readLeaseLedger,
} from './lease-peak.mjs'

function ledgerDirectory(entries) {
  const directory = mkdtempSync(join(tmpdir(), 'lease-peak-'))
  writeFileSync(
    join(directory, 'collaboration-leases.jsonl'),
    entries.map((entry) => JSON.stringify(entry)).join('\n') + '\n',
  )
  return directory
}

test('the peak is the most leases an account got within one minute', () => {
  const directory = ledgerDirectory([
    { account: 'collaborator', at: 0, status: 200 },
    { account: 'collaborator', at: 10_000, status: 200 },
    { account: 'collaborator', at: 59_999, status: 200 },
    { account: 'collaborator', at: 60_000, status: 200 },
    { account: 'collaborator', at: 70_000, status: 200 },
    { account: 'owner', at: 5_000, status: 201 },
  ])
  try {
    // 0, 10 000 and 59 999 lie within one minute; 60 000 starts the next one,
    // where 10 000, 59 999, 60 000 and 70 000 lie within one minute.
    assert.deepEqual(leasePeaks(directory), {
      paced: { cases: 0, ms: 0 },
      peaks: { collaborator: 4, owner: 1 },
      refused: 0,
      unreadable: 0,
    })
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('refused leases are counted apart and never raise the peak', () => {
  const directory = ledgerDirectory([
    { account: 'collaborator', at: 0, status: 200 },
    { account: 'collaborator', at: 1_000, status: 429 },
    { account: 'collaborator', at: 2_000, status: 429 },
    { account: 'collaborator', at: 3_000, status: 403 },
  ])
  try {
    assert.deepEqual(leasePeaks(directory), {
      paced: { cases: 0, ms: 0 },
      peaks: { collaborator: 1 },
      refused: 2,
      unreadable: 0,
    })
    assert.equal(
      leasePeakLine(directory),
      'Collaboration leases per account and minute, highest: collaborator 1 '
        + '(service limit 30, target at most 20); refused with 429: 2; waited before 0 cases, 0 s in all.',
    )
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('a run without a ledger says so instead of reporting zero', () => {
  const directory = mkdtempSync(join(tmpdir(), 'lease-peak-'))
  try {
    assert.equal(leasePeaks(directory), null)
    assert.equal(leasePeakLine(directory), 'Collaboration leases per account and minute: no ledger.')
    assert.equal(leasePeaks(undefined), null)
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('waits of the pacing are summed and never count as leases', () => {
  const directory = ledgerDirectory([
    { account: 'collaborator', at: 0, status: 200 },
    { at: 1_000, paced: 12_400 },
    { at: 30_000, paced: 7_700 },
    { account: 'collaborator', at: 31_000, status: 200 },
  ])
  try {
    const result = leasePeaks(directory)
    assert.deepEqual(result, { paced: { cases: 2, ms: 20_100 }, peaks: { collaborator: 2 }, refused: 0, unreadable: 0 })
    assert.match(leasePeakLine(directory), /waited before 2 cases, 20 s in all\.$/)
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('unreadable lines of the ledger are skipped and named, never thrown', () => {
  const directory = mkdtempSync(join(tmpdir(), 'lease-peak-'))
  writeFileSync(
    join(directory, LEASE_LEDGER_FILE),
    `${JSON.stringify({ account: 'owner', at: 0, status: 200 })}\n{"account":"owner","at":\n[1]\n{"account":"owner"}\n`,
  )
  try {
    assert.equal(readLeaseLedger(join(directory, LEASE_LEDGER_FILE)).unreadable, 3)
    assert.deepEqual(leasePeaks(directory)?.peaks, { owner: 1 })
    assert.match(leasePeakLine(directory), / Unreadable ledger lines skipped: 3\.$/)
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('a ledger that cannot be read gives a line instead of an error', () => {
  const directory = mkdtempSync(join(tmpdir(), 'lease-peak-'))
  // A directory where the ledger should be: reading it fails.
  mkdirSync(join(directory, LEASE_LEDGER_FILE))
  try {
    assert.equal(leasePeakLine(directory), 'Collaboration leases per account and minute: ledger unreadable (EISDIR).')
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('the pacing waits until the leases over the ceiling have left the minute', () => {
  const now = 100_000
  const entries = Array.from({ length: LEASE_START_CEILING + 2 }, (_, index) => (
    { account: 'collaborator', at: now - 30_000 + index, status: 200 }
  ))
  // Two leases too many: once the second oldest has left the minute, the
  // ceiling holds; a lease of exactly one minute ago still counts.
  assert.equal(leaseWait(entries, now), now - 30_000 + 1 + LEASE_WINDOW_MS - now + 250)
  assert.equal(leaseWait(entries.slice(0, LEASE_START_CEILING), now), 0)
  assert.equal(
    leaseWait([...entries.slice(0, LEASE_START_CEILING), { account: 'collaborator', at: now - LEASE_WINDOW_MS, status: 200 }], now),
    250,
  )
})

test('the pacing counts neither refused leases, waits nor other accounts', () => {
  const now = 100_000
  const own = Array.from({ length: LEASE_START_CEILING }, (_, index) => (
    { account: 'owner', at: now - 1_000 - index, status: 200 }
  ))
  assert.equal(leaseWait([
    ...own,
    { account: 'owner', at: now - 500, status: 429 },
    { at: now - 400, paced: 5_000 },
    { account: 'collaborator', at: now - 300, status: 200 },
  ], now), 0)
})
