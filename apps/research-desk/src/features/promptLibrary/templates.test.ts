import { describe, expect, it } from 'vitest'

import type { ChatRuleRecord } from '@/features/project/types'
import type { SkillInfo } from '@/features/skills/skillLibrary'
import { translations } from '@/i18n/translations'
import {
  TEMPLATE_KINDS,
  agentDeskBlock,
  agentDeskBlockText,
  changedLabel,
  emptyGallery,
  matchingTemplates,
  plainCardText,
  templateCounts,
  templateItems,
} from './templates'

// The question: do rules and skills read as one list of templates, each with
// its kind, its call name and where it counts, and does a rule say in the
// Agent Desk's own words why it is not taken there?

const t = translations.de
const SERVER = { ceiling: 8_000, localIds: false }
const DEMO = { ceiling: null, localIds: true }

function rule(id: string, patch: Partial<ChatRuleRecord> = {}): ChatRuleRecord {
  return {
    contentMarkdown: `Text of ${id}`,
    createdAt: '2026-11-01T08:00:00.000Z',
    id,
    label: id,
    serverTemplateId: `pt_${id}`,
    title: id,
    updatedAt: '2026-11-20T08:00:00.000Z',
    ...patch,
  }
}

function skill(label: string, patch: Partial<SkillInfo> = {}): SkillInfo {
  return {
    access: { mode: 'owner' } as SkillInfo['access'],
    allowed_tools: [],
    argument_hint: '',
    clarification_points: [],
    created_at: 1_795_000_000,
    deliverable: '',
    description: `What ${label} does`,
    effort: '',
    id: `sk_${label}`,
    include_in_autocomplete: true,
    instructions_markdown: 'Do it.',
    invocation: 'user_only',
    label,
    model_tier: '',
    requires_plan: 'auto',
    revision: 1,
    title: label,
    updated_at: 1_795_000_000,
    when_to_use: '',
    ...patch,
  }
}

describe('templateItems', () => {
  it('tells rules and skills the same way, in the order of the kinds and by title', () => {
    const items = templateItems(
      [
        rule('pack', { category: 'context', linkedContextRefs: [{ fileId: 'f1', kind: 'file-asset' }, { groupId: 'g1', kind: 'file-group' }] }),
        rule('zeta'),
        rule('alpha', { access: { mode: 'shared', permission: 'view' } as ChatRuleRecord['access'] }),
        rule('translate', { category: 'function' }),
      ],
      [skill('notes')],
      SERVER,
    )
    expect(items.map((item) => [item.kind, item.title, item.callName])).toEqual([
      ['instruction', 'alpha', '@rules:alpha'],
      ['instruction', 'zeta', '@rules:zeta'],
      ['function', 'translate', '@rules:translate'],
      ['context', 'pack', '@rules:pack'],
      ['skill', 'notes', '/notes'],
    ])
    expect(items.map((item) => item.key)).toEqual(['rule:alpha', 'rule:zeta', 'rule:translate', 'rule:pack', 'skill:sk_notes'])
    expect(items.map((item) => item.shared)).toEqual([true, false, false, false, false])
    expect(items.map((item) => item.files)).toEqual([0, 0, 0, 2, 0])
    expect(items[4].text).toBe('What notes does')
    expect(items[4].updatedAt).toBe(1_795_000_000_000)
    expect(items[0].updatedAt).toBe(Date.parse('2026-11-20T08:00:00.000Z'))
  })

  it('says where a template counts: a rule made for the chat counts in the Agent Desk, a skill never in the Editor', () => {
    const items = templateItems(
      [
        rule('a-chat', { visibility: { agent: false, chat: true, editor: false } }),
        rule('b-editor', { visibility: { agent: false, chat: false, editor: true } }),
        rule('c-agent', { visibility: { agent: true, chat: false, editor: true } }),
        rule('d-unlisted', { includeInAutocomplete: false }),
      ],
      [skill('listed'), skill('unlisted', { include_in_autocomplete: false })],
      SERVER,
    )
    expect(items.map((item) => [item.title, item.agentDesk, item.editor])).toEqual([
      ['a-chat', true, false],
      ['b-editor', false, true],
      ['c-agent', true, true],
      ['d-unlisted', false, false],
      ['listed', true, false],
      ['unlisted', false, false],
    ])
  })

  it('carries the reason the Agent Desk has against a rule that is switched on for it', () => {
    const items = templateItems(
      [
        rule('a-fits', { serverComposedChars: 8_000 }),
        rule('b-long', { serverComposedChars: 8_001 }),
        rule('c-files', { category: 'context', linkedContextRefs: [{ fileId: 'f1', kind: 'file-asset' }] }),
        rule('d-local', { serverTemplateId: undefined }),
        rule('e-off', { serverTemplateId: undefined, visibility: { agent: false, chat: false, editor: true } }),
      ],
      [],
      SERVER,
    )
    expect(items.map((item) => [item.title, item.agentDeskBlock?.kind ?? null])).toEqual([
      ['a-fits', null],
      ['b-long', 'tooLong'],
      ['d-local', 'notSynced'],
      // Off for the Agent Desk: no reason to give.
      ['e-off', null],
      ['c-files', 'linkedFiles'],
    ])
  })
})

describe('agentDeskBlock', () => {
  it('takes a rule by its local id in the demo and names no ceiling there', () => {
    const local = rule('local', { serverComposedChars: 50_000, serverTemplateId: undefined })
    expect(agentDeskBlock(local, DEMO)).toBeNull()
    expect(agentDeskBlock(local, SERVER)).toEqual({ kind: 'notSynced' })
  })

  it('says the reason in the words of the Agent Desk', () => {
    const composer = t.agent.composer
    expect(agentDeskBlockText(null, 'de', t)).toBeNull()
    expect(agentDeskBlockText({ kind: 'notSynced' }, 'de', t)).toBe(composer.ruleNotSynced)
    expect(agentDeskBlockText({ kind: 'linkedFiles' }, 'de', t)).toBe(composer.ruleLinkedFiles)
    const tooLong = agentDeskBlockText({ chars: 9_200, kind: 'tooLong', max: 8_000 }, 'de', t)
    expect(tooLong).toBe(composer.ruleTooLong.replace('{chars}', '9.200').replace('{max}', '8.000'))
    expect(tooLong).toContain('9.200')
  })
})

describe('matchingTemplates and templateCounts', () => {
  const items = templateItems(
    [
      rule('briefing', { contentMarkdown: 'Sum up for the board', title: 'Executive Briefing' }),
      rule('translate', { category: 'function', title: 'Translator' }),
      rule('pack', { category: 'context', title: 'Product facts' }),
    ],
    [skill('notes', { title: 'Talking points' })],
    SERVER,
  )

  it('finds a query in title, call name, text and the name of the kind', () => {
    const titles = (query: string, kind: Parameters<typeof matchingTemplates>[1] = 'all') => (
      matchingTemplates(items, kind, query, t).map((item) => item.title)
    )
    expect(titles('')).toHaveLength(4)
    expect(titles('  EXECUTIVE ')).toEqual(['Executive Briefing'])
    expect(titles('@rules:trans')).toEqual(['Translator'])
    expect(titles('/notes')).toEqual(['Talking points'])
    expect(titles('board')).toEqual(['Executive Briefing'])
    expect(titles(t.promptLibrary.categoryContext)).toEqual(['Product facts'])
    expect(titles('', 'skill')).toEqual(['Talking points'])
    expect(titles('trans', 'instruction')).toEqual([])
  })

  it('counts every kind and all together', () => {
    expect(templateCounts(items)).toEqual({ all: 4, context: 1, function: 1, instruction: 1, skill: 1 })
    expect(templateCounts([])).toEqual({ all: 0, context: 0, function: 0, instruction: 0, skill: 0 })
  })

  it('names every kind in one place: an icon, one, many and what it is for', () => {
    expect(TEMPLATE_KINDS.map((kind) => kind.id)).toEqual(['instruction', 'function', 'context', 'skill'])
    for (const kind of TEMPLATE_KINDS) {
      expect(kind.label(t), kind.id).not.toBe('')
      expect(kind.plural(t), kind.id).not.toBe(kind.label(t))
      expect(kind.hint(t), kind.id).not.toBe('')
    }
  })
})

describe('emptyGallery', () => {
  // A tab of a kind that holds none said "nothing found" and offered to clear
  // a filter, though nobody searched.
  it('names an empty tab of a kind as such while nobody searches', () => {
    expect(emptyGallery({ all: 5, kind: 'skill', query: '', shown: 0 })).toBe('kind')
    expect(emptyGallery({ all: 5, kind: 'skill', query: '  ', shown: 0 })).toBe('kind')
  })

  it('says nothing was found only for a search', () => {
    expect(emptyGallery({ all: 5, kind: 'skill', query: 'stil', shown: 0 })).toBe('none')
    expect(emptyGallery({ all: 5, kind: 'all', query: 'stil', shown: 0 })).toBe('none')
  })

  it('shows the first empty page while there is no template at all, and none while it shows some', () => {
    expect(emptyGallery({ all: 0, kind: 'skill', query: 'stil', shown: 0 })).toBe('empty')
    expect(emptyGallery({ all: 5, kind: 'skill', query: '', shown: 2 })).toBeNull()
  })

  it('gives every kind a title for its empty tab', () => {
    expect(TEMPLATE_KINDS.map((kind) => kind.none(t))).toEqual([
      'Noch keine Anweisungen', 'Noch keine Funktionen', 'Noch keine Kontextpakete', 'Noch keine Skills',
    ])
  })
})

describe('changedLabel', () => {
  const now = new Date(2026, 10, 22, 9, 30).getTime()
  const at = (year: number, month: number, day: number, hour = 12) => new Date(year, month, day, hour).getTime()

  it('says today and yesterday by the calendar day, then the date, with the year once it is another', () => {
    expect(changedLabel(at(2026, 10, 22, 0), now, 'de', t)).toBe('heute')
    expect(changedLabel(at(2026, 10, 21, 23), now, 'de', t)).toBe('gestern')
    expect(changedLabel(at(2026, 10, 14), now, 'de', t)).toBe('14. Nov.')
    expect(changedLabel(at(2025, 6, 1), now, 'de', t)).toBe('1. Juli 2025')
    // American English like every other date of the desk (intlLocale).
    expect(changedLabel(at(2026, 10, 14), now, 'en', translations.en)).toBe('Nov 14')
    expect(changedLabel(0, now, 'de', t)).toBe('')
  })
})

// The question: does a card say what a rule is about, in words, where the
// rule itself is written in Markdown?
describe('plainCardText', () => {
  it('leaves the marks of headings, lists, quotes and emphasis out', () => {
    expect(plainCardText('# Basis-Prompt: Recherche\n\nDu bist **gründlich** und *knapp*.\n\n- Erstens\n- Zweitens\n1. Drittens\n> Zitat'))
      .toBe('Basis-Prompt: Recherche Du bist gründlich und knapp. Erstens Zweitens Drittens Zitat')
  })

  it('keeps the words of a link and of code, without their marks', () => {
    expect(plainCardText('Siehe [die Regeln](https://example.org/regeln) und nutze `grep`.\n\n```sh\nls -la\n```'))
      .toBe('Siehe die Regeln und nutze grep. ls -la')
  })

  it('leaves alone what only looks like a mark', () => {
    expect(plainCardText('Rechne 2 * 3 und nenne file_name sowie #1.')).toBe('Rechne 2 * 3 und nenne file_name sowie #1.')
  })

  it('is what the card of a rule shows', () => {
    const [item] = templateItems([rule('r1', { contentMarkdown: '## Ton\n\nSchreibe **klar**.' })], [], SERVER)
    expect(item.text).toBe('Ton Schreibe klar.')
  })
})
