/**
 * The run event contract between this client and its server.
 *
 * The server names the version of the contract it speaks in
 * `/v1/capabilities`, compared before any run is replayed, and on the
 * `inqtrix.stream.live` marker of a run's stream, compared again for a server
 * rolled out while the page was open. A frame of another contract would
 * render wrong, so from the first difference on the desk applies no run
 * event frames and shows its runs from their summaries, and it reloads
 * itself only while no unsent agent draft would be lost: at once, or as soon
 * as the draft is empty. A view change reloads nothing, since the draft lives
 * on across it. Quietly, without a banner, and at most once per server
 * version: a page whose bundle and server do not fit together yet (the web
 * container not rolled out) would otherwise reload without end. A server
 * that names no version, an older one or a test double, is not compared.
 */

/** The version this client is built against. `eventContract.test.ts` holds it
 * equal to the server's, pinned with its event catalog in
 * `tests/fixtures/registry_manifest.json`. Version 2 retired the activity rows
 * and the research nodes' events: their stored rows show as the catalog
 * presents them. Version 3 ended the stored parts of a published answer's
 * text: the answer comes with its artifact or its result, and its text as the
 * model writes it in transient frames. */
export const EVENT_CONTRACT_VERSION = 3

/** Where a tab remembers the server version it reloaded for. */
export const RELOADED_FOR_KEY = 'inqtrix.event-contract.reloaded-for'

export type EventContractGate = {
  /** Whether run event frames may be applied: no server named another version. */
  appliesFrames: () => boolean
  /** Compare the version a server names; anything but a number compares nothing. */
  compare: (serverVersion: unknown) => void
  /** The draft changed: a reload that waited for it happens once it is empty. */
  draftChanged: () => void
}

export function createEventContractGate({
  hasUnsentDraft,
  reload,
  storage,
}: {
  /** Whether a reload would lose a draft the user has not sent. */
  hasUnsentDraft: () => boolean
  reload: () => void
  /** The tab's session storage. Where it refuses to work the page never
   * reloads, since nothing would remember that it already did. */
  storage: () => Pick<Storage, 'getItem' | 'setItem'>
}): EventContractGate {
  let serverVersion: number | null = null
  const reloadOnce = () => {
    if (serverVersion === null) return
    const version = String(serverVersion)
    try {
      const memory = storage()
      if (memory.getItem(RELOADED_FOR_KEY) === version) return
      memory.setItem(RELOADED_FOR_KEY, version)
    } catch {
      return
    }
    reload()
  }
  return {
    appliesFrames: () => serverVersion === null,
    compare: (version) => {
      if (serverVersion !== null || typeof version !== 'number' || version === EVENT_CONTRACT_VERSION) return
      serverVersion = version
      console.warn(
        `Inqtrix server speaks run event contract ${version}, this page ${EVENT_CONTRACT_VERSION};`
          + ' applying no more run events until the page reloads.',
      )
      if (!hasUnsentDraft()) reloadOnce()
    },
    draftChanged: () => {
      if (!hasUnsentDraft()) reloadOnce()
    },
  }
}
