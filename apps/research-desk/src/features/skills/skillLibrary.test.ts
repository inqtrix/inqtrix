import { describe, expect, it } from 'vitest'

import { translations } from '@/i18n/translations'

import {
  canChangeOwnerSettings,
  canDeleteSkill,
  canEditSkill,
  importNotice,
  lastEditorNote,
  payloadFromSkill,
  reloadsSilently,
  slashSkill,
  slashSkillHint,
  splitImport,
  type SkillInfo,
} from './skillLibrary'

const s = translations.de.skills
const OWNER = { mode: 'owner' } as SkillInfo['access']
const UNSCOPED = { mode: 'unscoped' } as SkillInfo['access']
const EDITOR = { mode: 'shared', permission: 'edit' } as SkillInfo['access']

function skill(access: SkillInfo['access'], last_editor?: SkillInfo['last_editor']): SkillInfo {
  return {
    ...(last_editor ? { last_editor } : {}),
    id: 'skill_1',
    label: 'mail',
    title: 'Mail',
    description: '',
    when_to_use: '',
    instructions_markdown: 'Write.',
    clarification_points: [],
    deliverable: '',
    allowed_tools: [],
    requires_plan: 'auto',
    invocation: 'user_only',
    argument_hint: '',
    model_tier: '',
    effort: '',
    include_in_autocomplete: true,
    revision: 1,
    created_at: 0,
    updated_at: 0,
    access,
  }
}

describe('what a viewer may do with a skill', () => {
  it('lets only the owner choose who may activate it, its plan policy and its tools', () => {
    // An editor rewrites the text; the owner's model would activate a
    // `model_allowed` skill unasked, so that choice is not the editor's.
    expect(canChangeOwnerSettings(null)).toBe(true)
    expect(canChangeOwnerSettings(skill(OWNER))).toBe(true)
    expect(canChangeOwnerSettings(skill(UNSCOPED))).toBe(true)
    const editor = skill(EDITOR)
    expect(canEditSkill(editor)).toBe(true)
    expect(canChangeOwnerSettings(editor)).toBe(false)
    expect(canDeleteSkill(editor)).toBe(false)
  })
})

describe('who saved a skill last', () => {
  it('names a version someone else saved, and one whose editor is not recorded', () => {
    expect(lastEditorNote(skill(OWNER, 'other_user'), s)).toBe(s.lastEditorOther)
    expect(lastEditorNote(skill(OWNER, 'unknown'), s)).toBe(s.lastEditorUnknown)
  })

  it('says nothing of the owner\'s own version, nor where the server names no editor', () => {
    // Only the last writer counts; a recipient gets no field at all.
    expect(lastEditorNote(skill(OWNER, 'owner'), s)).toBeNull()
    expect(lastEditorNote(skill(EDITOR), s)).toBeNull()
    expect(lastEditorNote(skill(UNSCOPED), s)).toBeNull()
  })

  it('never replaces an unchanged draft of an own skill with a version someone else saved', () => {
    // Every save of the owner adopts the version it was opened with: a
    // version loaded unseen would be adopted by the next ordinary save.
    expect(reloadsSilently(skill(OWNER, 'other_user'))).toBe(false)
    expect(reloadsSilently(skill(OWNER, 'unknown'))).toBe(false)
    expect(reloadsSilently(skill(OWNER, 'owner'))).toBe(true)
    expect(reloadsSilently(skill(EDITOR))).toBe(true)
    expect(reloadsSilently(skill(UNSCOPED))).toBe(true)
  })
})

describe('a skill in the slash menu', () => {
  const described = (subject: SkillInfo) => ({ ...subject, argument_hint: '', description: 'Schreibt eine Mail.' })

  it('carries who saved it last into the list the menu reads', () => {
    expect(slashSkill(skill(OWNER, 'other_user')).last_editor).toBe('other_user')
    expect(slashSkill(skill(OWNER, 'owner'))).toEqual({
      argument_hint: '', description: '', id: 'skill_1', label: 'mail', last_editor: 'owner',
    })
  })

  it('puts the note before the argument hint, or before the description', () => {
    const hinted = { ...skill(OWNER, 'other_user'), argument_hint: '<empfänger>' }
    expect(slashSkillHint(slashSkill(hinted), s)).toBe(`${s.lastEditorOther} · <empfänger>`)
    expect(slashSkillHint(slashSkill(described(skill(OWNER, 'unknown'))), s)).toBe(`${s.lastEditorUnknown} · Schreibt eine Mail.`)
  })

  it('shows the argument hint or the description alone for every other skill', () => {
    for (const subject of [skill(OWNER, 'owner'), skill(EDITOR), skill(UNSCOPED)]) {
      expect(slashSkillHint(slashSkill(described(subject)), s)).toBe('Schreibt eine Mail.')
    }
  })
})

describe('what goes back to the server', () => {
  it('sends the stored approvals and tools as stored, and never who saved last', () => {
    // An unchanged save of a co-editor is refused when a value differs:
    // `always` stays `always`, the tools keep their stored order.
    const stored = { ...skill(OWNER, 'other_user'), allowed_tools: ['web_instant', 'read_context'], requires_plan: 'always' as const }
    const payload = payloadFromSkill(stored)
    expect(payload.requires_plan).toBe('always')
    expect(payload.allowed_tools).toEqual(['web_instant', 'read_context'])
    expect('last_editor' in payload).toBe(false)
  })
})

describe('importNotice', () => {
  it('names a pre-approval with its value and the fields Inqtrix does not know, and nothing when all was taken', () => {
    const s = translations.de.skills
    expect(importNotice([], s)).toBe('')
    expect(
      importNotice(
        [
          { field: 'allowed-tools', reason: 'pre_approval', value: 'Bash(git:*) Read' },
          { field: 'license', reason: 'not_supported', value: '' },
          { field: 'x-inqtrix.colour', reason: 'not_supported', value: '' },
        ],
        s,
      ),
    ).toBe(
      'Nicht übernommen: „allowed-tools: Bash(git:*) Read“ gibt Werkzeuge vorab frei. Inqtrix übernimmt keine '
        + 'Vorabfreigaben, alle Freigaben bleiben. Nicht übernommen, weil Inqtrix sie nicht kennt: license, '
        + 'x-inqtrix.colour.',
    )
  })

  it('shows a value and a field name as the file wrote them, a $ in them included', () => {
    const s = translations.de.skills
    const notice = importNotice(
      [
        { field: 'allowed-tools', reason: 'pre_approval', value: 'Bash($&)' },
        { field: "x-$'", reason: 'not_supported', value: '' },
      ],
      s,
    )
    expect(notice).toContain('„allowed-tools: Bash($&)“')
    expect(notice).toContain("kennt: x-$'.")
  })

  it('names the files the instructions refer to, which a SKILL.md does not carry', () => {
    const s = translations.de.skills
    const notice = importNotice(
      [
        { field: 'x-inqtrix.clarification_points[0].colour', reason: 'not_supported', value: '' },
        { field: 'instructions', reason: 'file_reference', value: 'scripts/extract.py' },
        { field: 'instructions', reason: 'file_reference', value: 'references/REFERENCE.md' },
      ],
      s,
    )
    expect(notice).toBe(
      'Nicht übernommen, weil Inqtrix sie nicht kennt: x-inqtrix.clarification_points[0].colour. '
        + 'Nicht übernommen: Die Anleitung verweist auf Dateien, die eine SKILL.md nicht mitbringt: '
        + 'scripts/extract.py, references/REFERENCE.md.',
    )
  })

  it('splits an import into the skill the list keeps and the report the sheet shows', () => {
    const report = [{ field: 'license', reason: 'not_supported' as const, value: '' }]
    const { skill: made, notTaken } = splitImport({ ...skill(OWNER), not_taken: report })
    expect(made).toEqual(skill(OWNER))
    expect('not_taken' in made).toBe(false)
    expect(notTaken).toEqual(report)
  })
})
