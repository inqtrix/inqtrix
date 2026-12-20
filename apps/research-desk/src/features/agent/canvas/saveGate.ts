import type { ArtifactSaveResult } from '../useAgentControlApi'

/** How long the canvas waits after the last change before it saves. */
export const CANVAS_SAVE_DEBOUNCE_MS = 900

/**
 * The body the server holds for one canvas once every submitted save has
 * landed: the loaded body until a save is submitted, then the last
 * submitted one. A change back to it is no change.
 *
 * A server body that arrives while a save is pending or in flight says
 * nothing about that save (the reload may predate it), so it is ignored; a
 * save that did not land leaves the held body unknown, and every change
 * counts again until the next server body arrives.
 */
export type CanvasSaveGate = {
  /** Whether *markdown* is the body the server holds or is about to hold. */
  holds: (markdown: string) => boolean
  /** A body the server delivered; `savePending` when an edit waits unsent. */
  observeServerBody: (markdown: string, savePending: boolean) => void
  /** The save of *markdown* ended; `landed` when the server stored it. */
  settle: (markdown: string, landed: boolean) => void
  /** A save of *markdown* is submitted. */
  submit: (markdown: string) => void
}

export function createCanvasSaveGate(): CanvasSaveGate {
  let held: string | null = null
  let inFlight = 0
  return {
    holds: (markdown) => held !== null && markdown === held,
    observeServerBody(markdown, savePending) {
      if (savePending || inFlight > 0) return
      held = markdown
    },
    settle(markdown, landed) {
      inFlight -= 1
      if (!landed && held === markdown) held = null
    },
    submit(markdown) {
      held = markdown
      inFlight += 1
    },
  }
}

export type CanvasWriter = (markdown: string, revision: number) => Promise<ArtifactSaveResult>
type Draft = {
  markdown: string
  issue?: 'locked' | 'conflict' | 'failed'
  conflictRevision?: number | null
}

/** One editable document across view changes. The draft stays authoritative
 * until its own write lands, including while the host reloads a foreign body. */
export function createCanvasDraft(changed: (confirmed?: number) => void) {
  const saveGate = createCanvasSaveGate()
  let draft: Draft | null = null
  let baseRevision = 0
  let observed: { markdown: string; revision: number } | undefined
  let saving: Promise<void> | null = null
  const listeners = new Set<() => void>()

  function publish(value: Draft | null) {
    draft = value
    if (!draft && observed && observed.revision > baseRevision) {
      baseRevision = observed.revision
      saveGate.observeServerBody(observed.markdown, false)
    }
    changed(draft ? undefined : baseRevision)
    for (const listener of listeners) listener()
  }

  async function save(write: CanvasWriter, markdown: string) {
    saveGate.submit(markdown)
    let result: ArtifactSaveResult
    try {
      result = await write(markdown, baseRevision)
    } catch {
      saveGate.settle(markdown, false)
      if (draft) publish({ ...draft, issue: 'failed' })
      return
    }
    saveGate.settle(markdown, result.kind === 'saved')
    if (!draft) return
    if (result.kind !== 'saved') {
      publish({ ...draft, issue: result.kind, conflictRevision: result.kind === 'conflict' ? result.currentRevision : null })
      return
    }
    baseRevision = result.revision
    if (draft.markdown === markdown) publish(null)
  }

  async function flush(write: CanvasWriter, drain = true) {
    const due = draft
    // A debounce timer owns just its edit. Later typing has its own
    // deadline. A deliberate submit or navigation drains the whole queue.
    while (draft && !draft.issue && (drain || due === draft)) {
      saving ??= save(write, draft.markdown).finally(() => { saving = null })
      await saving
    }
    return draft ? undefined : baseRevision
  }

  return {
    snapshot: () => draft,
    subscribe(listener: () => void) {
      listeners.add(listener)
      return () => { listeners.delete(listener) }
    },
    observe(markdown: string, revision: number) {
      if (revision < baseRevision || (observed && revision < observed.revision)) return
      observed = { markdown, revision }
      if (draft) return
      baseRevision = revision
      saveGate.observeServerBody(markdown, false)
    },
    edit(markdown: string) {
      if (!saving && !draft?.issue && saveGate.holds(markdown)) {
        publish(null)
        return
      }
      publish({ ...draft, markdown })
    },
    flush,
    async resolve(write: CanvasWriter, comparedRevision?: number) {
      if (!draft?.issue || saving) return
      if (draft.issue === 'conflict') {
        if (comparedRevision === undefined) return
        baseRevision = comparedRevision
      }
      publish({ markdown: draft.markdown })
      await flush(write)
    },
    discard(markdown: string, revision: number) {
      if (saving) return
      baseRevision = revision
      saveGate.observeServerBody(markdown, false)
      publish(null)
    },
  }
}
