import { describe, expect, it, vi } from 'vitest'
import type { CanvasWriter } from './saveGate'

import { createCanvasSaveRegistry } from './saveRegistry'

describe('createCanvasSaveRegistry', () => {
  it('serializes a deferred save and never rebases a conflicting draft', async () => {
    const registry = createCanvasSaveRegistry()
    const entry = registry.document('memo')
    const put = vi.fn<CanvasWriter>()
    let reject!: () => void
    put.mockImplementationOnce(() => new Promise(resolve => {
      reject = () => resolve({ kind: 'conflict', currentRevision: 2 })
    }))
    entry.observe('before', 1)
    entry.edit('first')
    const saving = entry.flush(put)
    entry.edit('second')
    const waiting = entry.flush(put)
    entry.observe('other', 2)
    reject()
    await Promise.all([saving, waiting])
    expect(put).toHaveBeenCalledTimes(1)
    expect(registry.document('memo').snapshot()).toMatchObject({ markdown: 'second', issue: 'conflict' })
    expect(registry.hasDrafts()).toBe(true)
    await entry.flush(put)
    expect(put).toHaveBeenCalledTimes(1)
    put.mockResolvedValueOnce({ kind: 'saved', revision: 3 })
    await entry.resolve(put, 2)
    expect(put).toHaveBeenLastCalledWith('second', 2)
    expect(registry.hasDrafts()).toBe(false)
  })

  it('holds a rejected edit for retry and reverts a pending edit before dispatch', async () => {
    const registry = createCanvasSaveRegistry()
    const entry = registry.document('memo')
    const put = vi.fn<CanvasWriter>().mockRejectedValueOnce(new Error('offline'))
    entry.observe('base', 4)
    entry.edit('first')
    entry.edit('base')
    await entry.flush(put)
    expect(put).not.toHaveBeenCalled()
    entry.edit('second')
    await entry.flush(put)
    expect(entry.snapshot()).toMatchObject({ markdown: 'second', issue: 'failed' })
    await entry.flush(put)
    expect(put).toHaveBeenCalledTimes(1)
    put.mockResolvedValueOnce({ kind: 'saved', revision: 5 })
    await entry.resolve(put, 4)
    expect(entry.snapshot()).toBeNull()
  })

  it('keeps the confirmed revision for a closed canvas and the server body after undo', async () => {
    const registry = createCanvasSaveRegistry()
    const entry = registry.document('closed')
    const put = vi.fn<CanvasWriter>().mockResolvedValue({ kind: 'saved', revision: 6 })
    const remove = registry.register('closed', () => entry.flush(put))
    entry.observe('before', 4)
    entry.edit('first')
    entry.observe('other', 5)
    entry.edit('before')
    expect(entry.snapshot()).toBeNull()
    entry.edit('after')
    await registry.flushAll()
    expect(put).toHaveBeenCalledWith('after', 5)
    remove()
    expect((await registry.flushAll()).get('closed')).toBe(6)
  })

  it('flushes every registered entry', async () => {
    const registry = createCanvasSaveRegistry()
    const flushed: string[] = []
    registry.register('art_a', async () => {
      flushed.push('a')
    })
    registry.register('art_b', async () => {
      flushed.push('b')
    })
    await registry.flushAll()
    expect(flushed.sort()).toEqual(['a', 'b'])
  })

  it('survives the tab-transition race: a late cleanup removes only its OWN entry', async () => {
    // AnimatePresence unmounts the OLD document view AFTER the new one
    // mounted; with the previous single slot the old cleanup nulled the
    // new view's registration and the submit flush protected nothing.
    const registry = createCanvasSaveRegistry()
    const flushed: string[] = []
    const oldFlush = async () => {
      flushed.push('old')
    }
    const newFlush = async () => {
      flushed.push('new')
    }
    const deregisterOld = registry.register('art_x', oldFlush)
    registry.register('art_x', newFlush)
    // The old mount's cleanup fires LAST — it must not evict newFlush.
    deregisterOld()
    expect(registry.size()).toBe(1)
    await registry.flushAll()
    expect(flushed).toEqual(['new'])
  })

  it('deregisters its own live entry normally', async () => {
    const registry = createCanvasSaveRegistry()
    const deregister = registry.register('art_y', async () => {
      throw new Error('must not run')
    })
    deregister()
    expect(registry.size()).toBe(0)
    await registry.flushAll()
  })
})
