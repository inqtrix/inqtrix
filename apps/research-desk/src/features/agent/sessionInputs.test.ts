import { expect, it } from 'vitest'

import { inputIssue, matchesTarget, restoreInput, saveInput } from './sessionInputs'
import type { SendAgentInput } from './types'

const limits = { max_messages: 2, max_message_bytes: 8, max_total_bytes: 12, max_sources: 1, max_followup_characters: 3 }
const available = { messages: 1, bytes: 6 }

it('bounds messages by UTF-8 bytes and the independent follow-up question length', () => {
  const hint = { text: 'äöü', delivery: 'next_step' as const }
  expect(inputIssue(hint, limits, available)).toBeNull()
  expect(inputIssue({ ...hint, text: 'äöüa' }, limits, available)).toBe('bytes')
  expect(inputIssue({ ...hint, text: '😀😀😀' }, limits, { ...available, bytes: 10 })).toBe('bytes')
  expect(inputIssue({ ...hint, text: 'Test', delivery: 'next_turn' }, limits, available)).toBe('characters')
  expect(inputIssue(hint, limits, { ...available, messages: 0 })).toBe('count')
})

it('a draft cannot change its destination with an arriving question or a new turn', () => {
  const hint = { kind: 'next_step' as const, run: 'a' }
  expect(matchesTarget(hint, 'a', 'q')).toBe(true)
  expect(matchesTarget(hint, 'b')).toBe(false)
  expect(matchesTarget(hint, undefined)).toBe(false)
  expect(matchesTarget({ kind: 'answer', run: 'a', question: 'q' }, 'a', 'other')).toBe(false)
  expect(matchesTarget({ kind: 'manual' }, 'a')).toBe(false)
})

it('preserves the original send only within its tab, owner, workspace and session', () => {
  const entries = new Map<string, string>()
  const storage = {
    getItem: (key: string) => entries.get(key) ?? null,
    setItem: (key: string, value: string) => { entries.set(key, value) },
    removeItem: (key: string) => { entries.delete(key) },
  }
  const scope = ['owner', 'workspace', 'session'] as const
  const send: SendAgentInput = {
    client_key: '12345678-1111-4444-8111-111111111111', target_run_id: 'a', delivery: 'next_step', text: 'Draft',
    source_refs: [],
  }
  expect(saveInput(storage, scope, send)).toBe(true)
  expect(restoreInput(storage, scope)).toEqual(send)
  expect(restoreInput(storage, ['other', 'workspace', 'session'])).toBeNull()
  expect(restoreInput(storage, ['owner', 'other', 'session'])).toBeNull()
  expect(restoreInput(storage, ['owner', 'workspace', 'other'])).toBeNull()
  const key = [...entries.keys()][0]
  entries.set(key, '{"text":"orphan"}')
  expect(restoreInput(storage, scope)).toBeNull()
  expect(saveInput({ ...storage, setItem() { throw new Error('full') } }, scope, send)).toBe(false)
  expect(saveInput(storage, scope, null)).toBe(true)
  expect(entries.size).toBe(0)
})
