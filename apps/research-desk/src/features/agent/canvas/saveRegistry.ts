import { createCanvasDraft } from './saveGate'

type Flush = () => Promise<number | void>

/**
 * Pending canvas saves, keyed by artifact.
 *
 * The previous single-slot ref had a deregistration race: during a tab
 * transition AnimatePresence unmounts the OLD document view after the
 * new one mounted, so the old cleanup nulled the slot the new view had
 * just claimed — and the submit flush silently protected nothing. A Map
 * keyed by artifactId with own-entry-only deregistration closes that
 * race and, as a side effect, keeps every transiently co-mounted editor
 * flushable.
 */
export type CanvasSaveRegistry = {
  /**
   * Register one artifact's flush. Returns the deregister function; it
   * removes ONLY its own registration — a newer flush for the same
   * artifact survives an older mount's late cleanup.
   */
  register: (artifactId: string, flush: Flush) => () => void
  document: (artifactId: string) => ReturnType<typeof createCanvasDraft>
  hasDrafts: () => boolean
  hasDraft: (id: string) => boolean
  subscribe: (listener: () => void) => () => void
  /** Await every registered flush (each flush handles its own errors). */
  flushAll: () => Promise<Map<string, number>>
  size: () => number
}

export function createCanvasSaveRegistry(): CanvasSaveRegistry {
  const entries = new Map<string, Flush>()
  // A comment can still be queued after its view closes. Retain the
  // revision number, never a saved document body, for that attachment.
  const confirmed = new Map<string, number>()
  const documents = new Map<string, ReturnType<typeof createCanvasDraft>>()
  const listeners = new Set<() => void>()
  const dirty = new Set<string>()
  const hasDraft = (id: string) => Boolean(documents.get(id)?.snapshot())
  function release(id: string) {
    if (!entries.has(id) && !hasDraft(id)) documents.delete(id)
  }
  return {
    hasDraft,
    hasDrafts: () => dirty.size > 0,
    subscribe(listener) {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    document(id) {
      let entry = documents.get(id)
      if (!entry) {
        entry = createCanvasDraft((revision) => {
          if (revision !== undefined) confirmed.set(id, revision)
          if (entry?.snapshot()) documents.set(id, entry)
          else release(id)
          if (hasDraft(id) === dirty.has(id)) return
          if (hasDraft(id)) dirty.add(id)
          else dirty.delete(id)
          for (const listener of listeners) listener()
        })
        documents.set(id, entry)
      }
      return entry
    },
    register(artifactId, flush) {
      entries.set(artifactId, flush)
      return () => {
        if (entries.get(artifactId) === flush) {
          entries.delete(artifactId)
          release(artifactId)
        }
      }
    },
    async flushAll() {
      const revisions = new Map(confirmed)
      for (const [id, flush] of [...entries]) {
        const revision = await flush()
        if (typeof revision === 'number') revisions.set(id, Math.max(revisions.get(id) ?? 0, revision))
      }
      return revisions
    },
    size: () => entries.size,
  }
}
