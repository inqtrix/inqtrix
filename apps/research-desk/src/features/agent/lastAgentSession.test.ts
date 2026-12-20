import { describe, expect, it } from 'vitest'

import { readLastAgentSession, rememberLastAgentSession } from './lastAgentSession'

function memoryStorage() {
  const values = new Map<string, string>()
  return {
    getItem: (key: string) => values.get(key) ?? null,
    keys: () => [...values.keys()],
    setItem: (key: string, value: string) => {
      values.set(key, value)
    },
  }
}

describe('the session opened last', () => {
  it('is remembered for each user and workspace in its own key', () => {
    const storage = memoryStorage()
    rememberLastAgentSession(storage, { userId: 'user-ada', workspaceId: 'ws-1' }, 'session-a')
    rememberLastAgentSession(storage, { userId: 'user-bert', workspaceId: 'ws-1' }, 'session-b')
    rememberLastAgentSession(storage, { userId: 'user-ada', workspaceId: 'ws-2' }, 'session-c')

    expect(readLastAgentSession(storage, { userId: 'user-ada', workspaceId: 'ws-1' })).toBe('session-a')
    expect(readLastAgentSession(storage, { userId: 'user-bert', workspaceId: 'ws-1' })).toBe('session-b')
    expect(readLastAgentSession(storage, { userId: 'user-ada', workspaceId: 'ws-2' })).toBe('session-c')
    expect(readLastAgentSession(storage, { userId: 'user-carl', workspaceId: 'ws-1' })).toBeNull()
    expect(storage.keys()).toContain('inqtrix.researchDesk.lastAgentSession.ws-1.user-ada')
  })

  it('reads as no choice from a storage that refuses to work', () => {
    const refusing = {
      getItem: () => {
        throw new DOMException('The site data is blocked.', 'SecurityError')
      },
      setItem: () => {
        throw new DOMException('The quota is full.', 'QuotaExceededError')
      },
    }
    const scope = { userId: 'user-ada', workspaceId: 'ws-1' }

    expect(() => rememberLastAgentSession(refusing, scope, 'session-a')).not.toThrow()
    expect(readLastAgentSession(refusing, scope)).toBeNull()
    expect(readLastAgentSession(null, scope)).toBeNull()
  })
})
