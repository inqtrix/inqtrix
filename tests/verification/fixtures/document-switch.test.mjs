import assert from 'node:assert/strict'
import { appendFileSync, mkdirSync, mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'

import {
  DOCUMENT_SWITCH_FILE,
  documentSwitchLine,
  documentSwitches,
  recordDocumentSwitch,
} from './document-switch.mjs'

function reportDirectory() {
  return mkdtempSync(join(tmpdir(), 'document-switch-'))
}

test('the line names the number, the median and the highest switch', () => {
  const directory = reportDirectory()
  try {
    for (const ms of [900, 300, 1_400, 500]) recordDocumentSwitch(directory, ms, 1)
    assert.deepEqual(documentSwitches(directory), { count: 4, highest: 1_400, median: 700, unreadable: 0 })
    assert.equal(
      documentSwitchLine(directory),
      'Document switches until the editor names the document: 4, median 700 ms, highest 1400 ms.',
    )
    recordDocumentSwitch(directory, 2_000, 2)
    assert.equal(documentSwitches(directory)?.median, 900)
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('a run without switches says so', () => {
  const directory = reportDirectory()
  try {
    assert.equal(documentSwitchLine(directory), 'Document switches until the editor names the document: none recorded.')
    assert.equal(documentSwitches(undefined), null)
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('unreadable lines are skipped and named, never thrown', () => {
  const directory = reportDirectory()
  try {
    recordDocumentSwitch(directory, 600, 1)
    appendFileSync(join(directory, DOCUMENT_SWITCH_FILE), '{"at":2,"ms":\n{"at":3}\n')
    assert.equal(
      documentSwitchLine(directory),
      'Document switches until the editor names the document: 1, median 600 ms, highest 600 ms. Unreadable lines skipped: 2.',
    )
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})

test('a record that cannot be read gives a line instead of an error', () => {
  const directory = reportDirectory()
  mkdirSync(join(directory, DOCUMENT_SWITCH_FILE))
  try {
    assert.equal(
      documentSwitchLine(directory),
      'Document switches until the editor names the document: record unreadable (EISDIR).',
    )
  } finally {
    rmSync(directory, { recursive: true, force: true })
  }
})
