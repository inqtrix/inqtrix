import assert from 'node:assert/strict'
import { test } from 'node:test'

import { cancelOwnedRuns, finishRecoveryRun, verifyConversationOriginal } from './agent-recovery.mjs'

/** Cleanup steps that record which ones failed instead of writing to stderr. */
function recordingAttempt(failed) {
  return async (label, step) => {
    try {
      await step()
      return true
    } catch {
      failed.push(label)
      return false
    }
  }
}

test('a failed cancel leaves the other runs and the cleanup after it standing', async () => {
  const handled = []
  const failed = []

  await cancelOwnedRuns(['run_a', 'run_b', 'run_c'], {
    cancel: async (id) => {
      handled.push(`cancel ${id}`)
      if (id === 'run_a') throw new Error('HTTP 500')
    },
    read: async (id) => ({ status: id === 'run_c' ? 'completed' : 'running' }),
    terminal: async (id) => {
      handled.push(`terminal ${id}`)
    },
  }, recordingAttempt(failed))

  assert.deepEqual(handled, ['cancel run_a', 'cancel run_b', 'terminal run_b'])
  assert.deepEqual(failed, ['run cancel'])
})

test('a run whose state cannot be read is not cancelled blind', async () => {
  const handled = []
  const failed = []

  await cancelOwnedRuns(['run_a'], {
    cancel: async (id) => {
      handled.push(`cancel ${id}`)
    },
    read: async () => {
      throw new Error('HTTP 503')
    },
    terminal: async () => undefined,
  }, recordingAttempt(failed))

  assert.deepEqual(handled, [])
  assert.deepEqual(failed, ['run state'])
})

test('the end of a recovery run hands over its results and closes the browser when a cancel fails', async () => {
  // A cancel that throws must not cost the result file or leave the browser
  // open.
  const steps = []
  const results = [
    { id: 'agent.recovery.reload', status: 'passed' },
    { id: 'agent.recovery.webkit', status: null },
  ]
  await assert.rejects(finishRecoveryRun({
    actor: {},
    browser: { close: async () => { steps.push('close') } },
    ownedRuns: ['run_a'],
    results,
  }, {
    cancelRuns: async () => {
      steps.push('cancel')
      throw new Error('HTTP 500')
    },
    writeScenarioSidecar: async (written) => { steps.push(`write ${written.map((item) => item.id).join(',')}`) },
  }), /HTTP 500/)
  assert.deepEqual(steps, ['cancel', 'write agent.recovery.reload', 'close'])
})

test('a recovery run without an actor cancels nothing and still closes the browser after a failed write', async () => {
  const steps = []
  await assert.rejects(finishRecoveryRun({
    actor: null,
    browser: { close: async () => { steps.push('close') } },
    ownedRuns: ['run_a'],
    results: [],
  }, {
    cancelRuns: async () => { steps.push('cancel') },
    writeScenarioSidecar: async () => {
      steps.push('write')
      throw new Error('disk full')
    },
  }), /disk full/)
  assert.deepEqual(steps, ['write', 'close'])
})

test('a known conversation original must be read in full from the requested turn', () => {
  const source = (kind, run) => 'src_' + Buffer.from(JSON.stringify([kind, run, '', 'request'])).toString('base64url')
  const row = {
    kind: 'conversation_source', source_id: source('question', 'first'), version: 'request',
    total: 120, read_units: 120, complete: true, continuation_open: false,
  }
  const read = { type: 'inqtrix.agent.tool.finished', data: { tool: 'read_context', outcome: 'ok' } }
  const answer = 'EU, 180 Millisekunden, 1.250 Euro'
  const verify = (fields = {}, event = read, text = answer) => verifyConversationOriginal(
    'first', { source_coverage: [{ ...row, ...fields }] }, [event], text,
  )
  verify()
  verify({}, read, 'EU, **180 ms**, 1250 EUR')
  assert.throws(() => verify({ source_id: source('question', 'other') }), /original/)
  assert.throws(() => verify({ source_id: source('answer', 'first') }), /original/)
  assert.throws(() => verify({ complete: false, read_units: 60 }), /original/)
  assert.throws(() => verify({ continuation_open: true }), /original/)
  assert.throws(() => verify({ total: 0, read_units: 0 }), /original/)
  assert.throws(() => verify({}, { ...read, data: { tool: 'search_context', outcome: 'ok' } }), /read_context/)
  assert.throws(() => verify({}, { ...read, data: { tool: 'read_context', outcome: 'error' } }), /read_context/)
  for (const wrong of [
    'USA, 180 ms, 1250 Euro', 'EU, 1800 ms, 1250 Euro', 'EU, 180 ms, 12500 Euro',
    'EU, 180 Euro, 1.250 Millisekunden',
  ]) {
    assert.throws(() => verify({}, read, wrong), /requirements/)
  }
})
