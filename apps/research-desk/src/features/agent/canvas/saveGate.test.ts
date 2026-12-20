import { describe, expect, it } from 'vitest'

import { createCanvasDraft, createCanvasSaveGate } from './saveGate'

describe('canvas save gate', () => {
  it('holds the loaded body, so an edit reverted before its save is no change', () => {
    const gate = createCanvasSaveGate()
    gate.observeServerBody('loaded', false)

    expect(gate.holds('loaded')).toBe(true)
    expect(gate.holds('edited')).toBe(false)
  })

  it('holds the submitted body while its save is in flight, not the stale server body', () => {
    const gate = createCanvasSaveGate()
    gate.observeServerBody('loaded', false)
    gate.submit('first edit')
    // The reload of the old body arrives before the save's own result.
    gate.observeServerBody('loaded', false)

    expect(gate.holds('first edit')).toBe(true)
    expect(gate.holds('loaded')).toBe(false)

    gate.settle('first edit', true)
    expect(gate.holds('first edit')).toBe(true)
  })

  it('ignores a server body that arrives while an edit waits unsent', () => {
    const gate = createCanvasSaveGate()
    gate.observeServerBody('loaded', false)
    gate.observeServerBody('agent rewrite', true)

    expect(gate.holds('loaded')).toBe(true)
    expect(gate.holds('agent rewrite')).toBe(false)
  })

  it('knows nothing after a save that did not land, until the server speaks again', () => {
    const gate = createCanvasSaveGate()
    gate.observeServerBody('loaded', false)
    gate.submit('rejected edit')
    gate.settle('rejected edit', false)

    expect(gate.holds('rejected edit')).toBe(false)
    expect(gate.holds('loaded')).toBe(false)

    gate.observeServerBody('current', false)
    expect(gate.holds('current')).toBe(true)
  })

  it('holds nothing before any body is known', () => {
    expect(createCanvasSaveGate().holds('')).toBe(false)
  })
})

describe('canvas edit queue', () => {
  it('cancels the queued write when the user returns to the held body', async () => {
    const draft = createCanvasDraft(() => {})
    draft.observe('original', 1)
    draft.edit('modified')
    expect(draft.snapshot()?.markdown).toBe('modified')
    draft.edit('original')
    expect(draft.snapshot()).toBeNull()
    await draft.flush(async () => { throw new Error('unexpected save') })
    expect(draft.snapshot()).toBeNull()
  })
})
