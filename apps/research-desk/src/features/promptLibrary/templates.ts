import { BookOpen, Bot, ListOrdered, Zap, type LucideIcon } from '@/components/icons'
import { agentRuleSources, ruleOwnBlock, type AgentContextItemBlock } from '@/features/agent/contextCategories'
import { chatRuleAvailability, normalizeChatRule } from '@/features/project/chatRules'
import { chatRuleOptionsFromRules } from '@/features/project/selectors'
import type { ChatRuleCategory, ChatRuleRecord } from '@/features/project/types'
import type { SkillInfo } from '@/features/skills/skillLibrary'
import type { useLocale } from '@/i18n/LocaleProvider'
import { intlLocale } from '@/lib/time'
import { fill } from '@/i18n/fill'

type Translations = ReturnType<typeof useLocale>['t']

/** What a template is: one of the three kinds of rule, or a skill. */
export type TemplateKind = ChatRuleCategory | 'skill'

/** The kinds in the order the page lists them; switch, card, sheet and the
 * choice behind "New template" all read this list. */
export const TEMPLATE_KINDS: ReadonlyArray<{
  /** What a template of this kind is for, in a few words. */
  hint: (t: Translations) => string
  icon: LucideIcon
  id: TemplateKind
  /** One template of this kind. */
  label: (t: Translations) => string
  /** The title of its tab while it holds none. */
  none: (t: Translations) => string
  /** All templates of this kind, as the switch names them. */
  plural: (t: Translations) => string
  /** How a rule of this kind counts and is called, with `{mention}` and
   * `{placeholder}`; a skill has none. */
  usage?: (t: Translations) => string
}> = [
  {
    hint: (t) => t.promptLibrary.categoryInstructionHint,
    icon: Bot,
    id: 'instruction',
    label: (t) => t.promptLibrary.categoryInstruction,
    none: (t) => t.promptLibrary.kindNoneInstructions,
    plural: (t) => t.promptLibrary.kindInstructions,
    usage: (t) => t.promptLibrary.categoryInstructionUsage,
  },
  {
    hint: (t) => t.promptLibrary.categoryFunctionHint,
    icon: ListOrdered,
    id: 'function',
    label: (t) => t.promptLibrary.categoryFunction,
    none: (t) => t.promptLibrary.kindNoneFunctions,
    plural: (t) => t.promptLibrary.kindFunctions,
    usage: (t) => t.promptLibrary.categoryFunctionUsage,
  },
  {
    hint: (t) => t.promptLibrary.categoryContextHint,
    icon: BookOpen,
    id: 'context',
    label: (t) => t.promptLibrary.categoryContext,
    none: (t) => t.promptLibrary.kindNoneContexts,
    plural: (t) => t.promptLibrary.kindContexts,
    usage: (t) => t.promptLibrary.categoryContextUsage,
  },
  {
    hint: (t) => t.promptLibrary.kindSkillHint,
    icon: Zap,
    id: 'skill',
    label: (t) => t.promptLibrary.kindSkill,
    none: (t) => t.promptLibrary.kindNoneSkills,
    plural: (t) => t.promptLibrary.kindSkills,
  },
]

export function templateKind(id: TemplateKind) {
  return TEMPLATE_KINDS.find((kind) => kind.id === id) ?? TEMPLATE_KINDS[0]
}

/** What the Agent Desk needs to know to say whether it takes a rule. */
export type AgentDeskTerms = {
  /** The server's ceiling for a rule's composed block; null when it names none. */
  ceiling: number | null
  /** The demo resolves a rule by its local id; a server only by its own. */
  localIds: boolean
}

/** Why the Agent Desk does not take a rule as it stands, by the Agent
 * Desk's own check; null when it takes it. */
export function agentDeskBlock(rule: ChatRuleRecord, terms: AgentDeskTerms): AgentContextItemBlock | null {
  const [source] = agentRuleSources(chatRuleOptionsFromRules([rule]), { localIds: terms.localIds })
  return source ? ruleOwnBlock(source, terms.ceiling) : null
}

/** The reason in the words the Agent Desk uses for it. */
export function agentDeskBlockText(block: AgentContextItemBlock | null, locale: string, t: Translations): string | null {
  if (block?.kind === 'notSynced') return t.agent.composer.ruleNotSynced
  if (block?.kind === 'linkedFiles') return t.agent.composer.ruleLinkedFiles
  if (block?.kind === 'tooLong') {
    const count = (value: number) => new Intl.NumberFormat(intlLocale(locale)).format(value)
    return fill(t.agent.composer.ruleTooLong, { chars: count(block.chars), max: count(block.max) })
  }
  return null
}

/** One card of the gallery: a rule or a skill, told the same way. */
export type TemplateItem = {
  /** Can be attached to a task in the Agent Desk. */
  agentDesk: boolean
  /** Switched on for the Agent Desk, which does not take it as it stands. */
  agentDeskBlock: AgentContextItemBlock | null
  /** How a person calls it: `@rules:label` for a rule, `/label` for a skill. */
  callName: string
  /** Can be attached to an instruction in the Editor. */
  editor: boolean
  /** Files a context pack brings along. */
  files: number
  /** Unique in the gallery: `rule:<id>` or `skill:<id>`. */
  key: string
  kind: TemplateKind
  /** Shared with this person by someone else. */
  shared: boolean
  /** What the card says about it in two lines. */
  text: string
  title: string
  /** When it last changed, in milliseconds; 0 when unknown. */
  updatedAt: number
} & ({ rule: ChatRuleRecord; skill?: undefined } | { rule?: undefined; skill: SkillInfo })

/**
 * What a card says of a rule: its text as one run of words. A rule is
 * written in Markdown; its marks for headings, lists, quotes, emphasis,
 * code and links say nothing in two lines of a card.
 */
export function plainCardText(markdown: string): string {
  return markdown
    .replace(/^\s*(```|~~~).*$/gm, ' ')
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+[.)])\s+/gm, '')
    .replace(/\*\*|__|~~|`/g, '')
    .replace(/\*(?=\S)|(?<=\S)\*/g, '')
    .replace(/\s+/g, ' ')
    .trim()
}

export function ruleCallName(label: string): string {
  return `@rules:${label}`
}

export function skillCallName(label: string): string {
  return `/${label}`
}

function ruleItem(record: ChatRuleRecord, terms: AgentDeskTerms): TemplateItem {
  const rule = normalizeChatRule(record)
  const changed = Date.parse(rule.updatedAt)
  const available = chatRuleAvailability(rule)
  return {
    ...available,
    agentDeskBlock: available.agentDesk ? agentDeskBlock(rule, terms) : null,
    callName: ruleCallName(rule.label),
    files: rule.linkedContextRefs?.length ?? 0,
    key: `rule:${rule.id}`,
    kind: rule.category ?? 'instruction',
    rule: record,
    shared: rule.access?.mode === 'shared',
    text: plainCardText(rule.contentMarkdown),
    title: rule.title,
    updatedAt: Number.isFinite(changed) ? changed : 0,
  }
}

function skillItem(skill: SkillInfo): TemplateItem {
  return {
    // A skill is called in the Agent Desk's field; the Editor has no call for it.
    agentDesk: skill.include_in_autocomplete,
    agentDeskBlock: null,
    callName: skillCallName(skill.label),
    editor: false,
    files: 0,
    key: `skill:${skill.id}`,
    kind: 'skill',
    shared: skill.access.mode === 'shared',
    skill,
    text: skill.description || skill.when_to_use,
    title: skill.title || skill.label,
    updatedAt: skill.updated_at * 1000,
  }
}

/** Rules and skills as one list, in the order of the kinds and by title. */
export function templateItems(
  rules: readonly ChatRuleRecord[],
  skills: readonly SkillInfo[],
  terms: AgentDeskTerms,
): TemplateItem[] {
  const order = new Map(TEMPLATE_KINDS.map((kind, index) => [kind.id, index]))
  return [...rules.map((rule) => ruleItem(rule, terms)), ...skills.map(skillItem)].sort((first, second) => (
    (order.get(first.kind) ?? 0) - (order.get(second.kind) ?? 0)
    || first.title.localeCompare(second.title)
    || first.callName.localeCompare(second.callName)
  ))
}

/** The items of one kind (or all) that a query finds in title, call name,
 * text or the kind's own name. */
export function matchingTemplates(
  items: readonly TemplateItem[],
  kind: TemplateKind | 'all',
  query: string,
  t: Translations,
): TemplateItem[] {
  const needle = query.trim().toLowerCase()
  return items.filter((item) => {
    if (kind !== 'all' && item.kind !== kind) return false
    if (!needle) return true
    return [item.title, item.callName, item.text, templateKind(item.kind).label(t)].join(' ').toLowerCase().includes(needle)
  })
}

/** Which empty page the gallery shows, if any: no template at all yet; none
 * of the chosen kind while nobody searches (the kind is a tab, not a
 * filter that found nothing); or nothing that matches a search. */
export function emptyGallery(input: {
  /** How many templates there are of every kind. */
  all: number
  kind: TemplateKind | 'all'
  query: string
  /** How many the gallery would show. */
  shown: number
}): 'empty' | 'kind' | 'none' | null {
  if (input.shown > 0) return null
  if (input.all === 0) return 'empty'
  if (input.kind !== 'all' && input.query.trim() === '') return 'kind'
  return 'none'
}

/** How many items each kind holds, and all together. */
export function templateCounts(items: readonly TemplateItem[]): Record<TemplateKind | 'all', number> {
  const counts: Record<TemplateKind | 'all', number> = { all: items.length, context: 0, function: 0, instruction: 0, skill: 0 }
  for (const item of items) counts[item.kind] += 1
  return counts
}

/** The day a template last changed, as a card's foot tells it: today,
 * yesterday, or the date (with the year once it is another one). */
export function changedLabel(updatedAt: number, now: number, locale: string, t: Translations): string {
  if (updatedAt <= 0) return ''
  const day = (time: number) => {
    const date = new Date(time)
    return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime()
  }
  const days = Math.round((day(now) - day(updatedAt)) / 86_400_000)
  if (days <= 0) return t.promptLibrary.changedToday
  if (days === 1) return t.promptLibrary.changedYesterday
  const sameYear = new Date(updatedAt).getFullYear() === new Date(now).getFullYear()
  return new Intl.DateTimeFormat(intlLocale(locale), {
    day: 'numeric',
    month: 'short',
    ...(sameYear ? {} : { year: 'numeric' }),
  }).format(new Date(updatedAt))
}
