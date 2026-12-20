import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { createEventContractGate, EVENT_CONTRACT_VERSION, RELOADED_FOR_KEY } from './eventContract'

const PIN = fileURLToPath(
  new URL('../../../../../tests/fixtures/registry_manifest.json', import.meta.url),
)

/** The version a server names once its contract was raised. */
const RAISED = EVENT_CONTRACT_VERSION + 1

function memoryStorage() {
  const items = new Map<string, string>()
  return {
    getItem: (key: string) => items.get(key) ?? null,
    setItem: (key: string, value: string) => {
      items.set(key, value)
    },
  }
}

/** One page: its gate, the reloads it asked for, and the user's draft. */
function page({ draftOpen = false, storage = memoryStorage() } = {}) {
  let draft = draftOpen
  let reloads = 0
  const gate = createEventContractGate({
    hasUnsentDraft: () => draft,
    reload: () => {
      reloads += 1
    },
    storage: () => storage,
  })
  return {
    gate,
    reloads: () => reloads,
    setDraftOpen: (open: boolean) => {
      draft = open
      gate.draftChanged()
    },
  }
}

describe('the event contract this client is built against', () => {
  it('is the version the server pins with its event catalog', () => {
    const pin = JSON.parse(readFileSync(PIN, 'utf-8')) as { event_contract_version?: unknown }
    expect(EVENT_CONTRACT_VERSION).toBe(pin.event_contract_version)
  })
})

describe('a server that speaks another event contract', () => {
  beforeEach(() => {
    vi.spyOn(console, 'warn').mockImplementation(() => undefined)
  })
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('gets none of its frames applied, and the page reloads at once without a draft', () => {
    const { gate, reloads } = page()
    gate.compare(RAISED)
    expect(gate.appliesFrames()).toBe(false)
    expect(reloads()).toBe(1)
  })

  it('leaves an open draft alone and reloads as soon as the draft is empty', () => {
    const { gate, reloads, setDraftOpen } = page({ draftOpen: true })
    gate.compare(RAISED)
    expect(gate.appliesFrames()).toBe(false)
    expect(reloads()).toBe(0)
    setDraftOpen(true)
    expect(reloads()).toBe(0)
    setDraftOpen(false)
    expect(reloads()).toBe(1)
  })

  it('reloads once per server version, also on the page the reload opened', () => {
    // The reloaded page meets the same server: its own bundle is not rolled
    // out yet. Another reload would follow without end.
    const storage = memoryStorage()
    const first = page({ storage })
    first.gate.compare(RAISED)
    const second = page({ storage })
    second.gate.compare(RAISED)
    second.setDraftOpen(false)
    expect(first.reloads() + second.reloads()).toBe(1)
    expect(second.gate.appliesFrames()).toBe(false)
    // The next version is a new difference and reloads once more.
    const third = page({ storage })
    third.gate.compare(RAISED + 1)
    expect(third.reloads()).toBe(1)
  })

  it('does not reload where the tab cannot remember that it did', () => {
    let reloads = 0
    const gate = createEventContractGate({
      hasUnsentDraft: () => false,
      reload: () => {
        reloads += 1
      },
      storage: () => {
        throw new DOMException('Site data is blocked.', 'SecurityError')
      },
    })
    gate.compare(RAISED)
    gate.draftChanged()
    expect(reloads).toBe(0)
    expect(gate.appliesFrames()).toBe(false)
  })
})

describe('a server that names its own version or none', () => {
  it('compares nothing and never reloads', () => {
    for (const version of [undefined, null, '2', EVENT_CONTRACT_VERSION]) {
      const storage = memoryStorage()
      const { gate, reloads } = page({ storage })
      gate.compare(version)
      gate.draftChanged()
      expect(gate.appliesFrames()).toBe(true)
      expect(reloads()).toBe(0)
      expect(storage.getItem(RELOADED_FOR_KEY)).toBeNull()
    }
  })
})
