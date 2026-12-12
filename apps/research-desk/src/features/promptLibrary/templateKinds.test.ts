import { describe, expect, it } from 'vitest'

import { buildMentionOptions } from '@/features/composer/mention'
import { chatRuleCategories, chatRuleCategoryOrDefault } from '@/features/project/chatRules'
import type { ChatRuleOption } from '@/features/project/selectors'
import { translations } from '@/i18n/translations'
import { TEMPLATE_KINDS } from './templates'
import { ruleUsage, type RuleDraft } from './useRuleEditor'

const t = translations.de

const draft = (category: RuleDraft['category']): RuleDraft => ({
  agentDesk: true,
  baseRevision: null,
  category,
  contentMarkdown: '',
  editor: true,
  error: null,
  isDirty: false,
  label: 'brief',
  linkedContextRefs: [],
  selectedRuleId: null,
  sourceTemplateId: null,
  title: 'Brief',
})

const rule = (label: string, category: ChatRuleOption['category']): ChatRuleOption => ({
  category,
  includeInAutocomplete: true,
  label,
  linkedContextRefs: [],
  markdown: '',
  ruleId: label,
  title: label,
  visibility: { agent: true, chat: true, editor: true },
})

// The question: do the rules, the mention list and the sheet of a rule read
// the kinds from the one list, in its order and with its words, as each did
// with a copy of its own?
describe('the kinds of templates', () => {
  it('list the kinds of rule in their order, then the skill', () => {
    expect(TEMPLATE_KINDS.map((kind) => kind.id)).toEqual([...chatRuleCategories, 'skill'])
  })

  it('take a stored kind of rule only when the list names it', () => {
    expect(chatRuleCategories.map((category) => chatRuleCategoryOrDefault(category))).toEqual([...chatRuleCategories])
    expect([chatRuleCategoryOrDefault('skill'), chatRuleCategoryOrDefault(undefined)]).toEqual(['instruction', 'instruction'])
  })

  it('say how a rule of each kind is called', () => {
    expect(chatRuleCategories.map((category) => ruleUsage(draft(category), t))).toEqual([
      t.promptLibrary.categoryInstructionUsage.replace('{mention}', '@rules:brief'),
      t.promptLibrary.categoryFunctionUsage.replace('{mention}', '@rules:brief'),
      t.promptLibrary.categoryContextUsage.replace('{mention}', '@rules:brief').replace('{placeholder}', '{{context}}'),
    ])
  })

  it('offer the rules of the mention list in the order of the kinds', () => {
    const options = buildMentionOptions(
      { end: 7, kind: 'rules', query: '', start: 0 },
      { fileGroupOptions: [], fileOptions: [], reportOptions: [], ruleOptions: [rule('c', 'context'), rule('f', 'function'), rule('i', 'instruction')] },
      { filegroups: '', files: '', research: '', rules: '' },
    )
    expect(options.map((option) => option.category)).toEqual(['instruction', 'function', 'context'])
  })
})
