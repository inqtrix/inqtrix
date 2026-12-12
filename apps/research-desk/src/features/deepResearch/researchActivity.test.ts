import { beforeEach, describe, expect, it, vi } from 'vitest'

import type { AgentRunRecord, AgentSessionRecord } from '@/features/agent/model'
import type { ResearchEntry } from './researchLibrary'

// The questions: does the sidebar name a research while it runs, does it keep
// one that finished while this browser watched it until its report is
// opened, and does it leave alone what finished before it was ever seen?

const entry = (id: string, end: ResearchEntry['end']) => ({ end, id })

/** The browser's storage, kept in memory: the tests run without a page. */
const stored = new Map<string, string>()
const storage = {
  clear: () => stored.clear(),
  getItem: (key: string) => stored.get(key) ?? null,
  removeItem: (key: string) => void stored.delete(key),
  setItem: (key: string, value: string) => void stored.set(key, value),
}
vi.stubGlobal('window', { localStorage: storage })

async function fresh() {
  vi.resetModules()
  storage.removeItem('inqtrix.deepResearch.unseen')
  return import('./researchActivity')
}

describe('what the sidebar says about the researches', () => {
  beforeEach(() => {
    storage.clear()
  })

  it('keeps a research it saw running and then finish, until it is opened; it stays across a reload', async () => {
    const activity = await fresh()
    activity.noteResearchStates([entry('agent:a', 'running')])
    activity.noteResearchStates([entry('agent:a', 'done')])
    expect(JSON.parse(storage.getItem('inqtrix.deepResearch.unseen') ?? '[]')).toEqual(['agent:a'])
    // A reload reads it back.
    vi.resetModules()
    const reloaded = await import('./researchActivity')
    reloaded.markResearchSeen('agent:a')
    expect(JSON.parse(storage.getItem('inqtrix.deepResearch.unseen') ?? '[]')).toEqual([])
  })

  it('leaves alone a research that finishes while its page is on the screen: it is seen there', async () => {
    const activity = await fresh()
    activity.noteResearchStates([entry('agent:a', 'running'), entry('agent:b', 'running')], 'agent:a')
    activity.noteResearchStates([entry('agent:a', 'done'), entry('agent:b', 'done')], 'agent:a')
    expect(JSON.parse(storage.getItem('inqtrix.deepResearch.unseen') ?? '[]')).toEqual(['agent:b'])
  })

  it('takes a research whose runs have not arrived for neither running nor news: after a load it is no finish', async () => {
    const activity = await fresh()
    activity.noteResearchStates([{ end: 'running', id: 'agent:old', pending: true }])
    activity.noteResearchStates([{ end: 'done', id: 'agent:old', pending: false }])
    expect(storage.getItem('inqtrix.deepResearch.unseen')).toBeNull()
  })

  it('leaves alone a research that ended before it was seen running, and one that failed', async () => {
    const activity = await fresh()
    activity.noteResearchStates([entry('agent:old', 'done')])
    activity.noteResearchStates([entry('agent:f', 'running')])
    activity.noteResearchStates([entry('agent:f', 'failed')])
    expect(storage.getItem('inqtrix.deepResearch.unseen')).toBeNull()
  })

  it('names the running ones with what they do, then the finished unseen ones', async () => {
    const { researchActivityItems } = await fresh()
    const session = (id: string): AgentSessionRecord => ({
      createdAt: '2026-11-25T08:00:00.000Z', groupId: null, id, kind: 'deep-research', runIds: [`run-${id}`],
      sourcePolicy: { knowledge: 'available', web: 'available' }, title: `T ${id}`, updatedAt: '2026-11-25T08:00:00.000Z',
    })
    const runs = { 'run-a': { children: {}, createdAt: '2026-11-25T08:00:01.000Z', runId: 'run-a', status: 'running' } as unknown as AgentRunRecord }
    const entries = [
      { end: 'done', id: 'agent:b', sessionId: 'b', title: 'T b' },
      { end: 'running', id: 'agent:a', sessionId: 'a', title: 'T a' },
      { end: 'done', id: 'agent:c', sessionId: 'c', title: 'T c' },
      // Its runs have not arrived: it is not named as running.
      { end: 'running', id: 'agent:d', pending: true, sessionId: 'd', title: 'T d' },
    ] as ResearchEntry[]
    const items = researchActivityItems(entries, { a: session('a'), b: session('b'), c: session('c'), d: session('d') }, runs, ['agent:b'])
    expect(items.map((item) => [item.id, item.state])).toEqual([['agent:a', 'running'], ['agent:b', 'finished']])
    expect(items[0].state === 'running' && items[0].now.activity).toBe('begins')
  })
})
