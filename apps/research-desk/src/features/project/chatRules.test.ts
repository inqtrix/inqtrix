import { describe, expect, it } from 'vitest'
import {
  normalizeChatRule,
} from './chatRules'
import type { ChatRuleRecord } from './types'

function makeRule(id: string, label: string, overrides: Partial<ChatRuleRecord> = {}): ChatRuleRecord {
  return {
    contentMarkdown: `${label} prompt`,
    createdAt: '2026-01-01T00:00:00.000Z',
    id,
    label,
    title: `${label} prompt`,
    updatedAt: '2026-01-01T00:00:00.000Z',
    ...overrides,
  }
}

describe('normalizeChatRule', () => {
  it('applies prompt-library defaults to legacy rules', () => {
    expect(normalizeChatRule(makeRule('r1', 'legacy'))).toMatchObject({
      category: 'instruction',
      includeInAutocomplete: true,
      linkedContextRefs: [],
      visibility: { agent: false, chat: true, editor: true },
    })
  })
})

