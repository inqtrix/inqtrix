import type {
  ChatContextReferenceRecord,
  ChatRuleCategory,
  ChatRuleRecord,
  ChatRuleVisibility,
} from './types'

export type DatabaseContextReferenceRecord =
  | { fileId: string; kind: 'file-asset' }
  | { groupId: string; kind: 'file-group' }

/** The kinds of rule, in the order every list of rules shows them. */
export const chatRuleCategories = ['instruction', 'function', 'context'] as const

export const defaultChatRuleCategory: ChatRuleCategory = 'instruction'

export const defaultChatRuleVisibility: ChatRuleVisibility = {
  // What a record without these fields is read as. `chat` stands for the
  // surface the Agent Desk replaced: a rule made for it counts in the Agent
  // Desk (chatRuleAvailability), so a rule that says nothing counts there
  // and in the Editor.
  agent: false,
  chat: true,
  editor: true,
}

export function chatRuleCategoryOrDefault(value: unknown): ChatRuleCategory {
  return typeof value === 'string' && (chatRuleCategories as readonly string[]).includes(value)
    ? value as ChatRuleCategory
    : defaultChatRuleCategory
}

export function chatRuleVisibilityOrDefault(value: unknown): ChatRuleVisibility {
  const record = value && typeof value === 'object' && !Array.isArray(value)
    ? value as Record<string, unknown>
    : {}
  return {
    agent: typeof record.agent === 'boolean' ? record.agent : defaultChatRuleVisibility.agent,
    chat: typeof record.chat === 'boolean' ? record.chat : defaultChatRuleVisibility.chat,
    editor: typeof record.editor === 'boolean' ? record.editor : defaultChatRuleVisibility.editor,
  }
}

export function chatRuleAutocompleteOrDefault(value: unknown): boolean {
  return typeof value === 'boolean' ? value : true
}

export function isDatabaseContextRef(
  ref: ChatContextReferenceRecord,
): ref is DatabaseContextReferenceRecord {
  return ref.kind === 'file-asset' || ref.kind === 'file-group'
}

export function normalizeLinkedContextRefs(
  refs: readonly ChatContextReferenceRecord[] | undefined,
): DatabaseContextReferenceRecord[] {
  if (!refs) return []
  const seen = new Set<string>()
  return refs.flatMap<DatabaseContextReferenceRecord>((ref) => {
    if (!isDatabaseContextRef(ref)) return []
    const key = ref.kind === 'file-asset'
      ? `file-asset:${ref.fileId}`
      : `file-group:${ref.groupId}`
    if (seen.has(key)) return []
    seen.add(key)
    return [ref]
  })
}

export function normalizeChatRule(rule: ChatRuleRecord): ChatRuleRecord {
  const category = chatRuleCategoryOrDefault(rule.category)
  return {
    ...rule,
    category,
    includeInAutocomplete: chatRuleAutocompleteOrDefault(rule.includeInAutocomplete),
    linkedContextRefs: category === 'context'
      ? normalizeLinkedContextRefs(rule.linkedContextRefs)
      : [],
    visibility: chatRuleVisibilityOrDefault(rule.visibility),
  }
}

/**
 * Where a rule can be attached. The Agent Desk takes a rule its owner
 * switched on for it and a rule made for the chat, whose place the Agent
 * Desk took; a rule taken out of the suggestions counts nowhere.
 */
export function chatRuleAvailability(rule: ChatRuleRecord): { agentDesk: boolean; editor: boolean } {
  const visibility = chatRuleVisibilityOrDefault(rule.visibility)
  const listed = chatRuleAutocompleteOrDefault(rule.includeInAutocomplete)
  return {
    agentDesk: listed && (visibility.agent || visibility.chat),
    editor: listed && visibility.editor,
  }
}
