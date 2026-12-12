import { readFileSync } from 'node:fs'
import path from 'node:path'

import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { DEMO_OPERATION_DESCRIPTORS } from '@/features/agent/demoOperationDescriptors'
import { registerOperationDescriptors, translationAt } from '@/features/agent/presentation/operationDescriptors'

import { translations } from '@/i18n/translations'
import type { SkillInfo } from '@/features/skills/skillLibrary'
import {
  SkillAdoptButton,
  SkillInvocationField,
  SkillLastEditorBadge,
  SkillLastEditorNotice,
  SkillPlanField,
  SkillToolsField,
  skillApprovalChoices,
} from './SkillSheet'

vi.mock('@/i18n/LocaleProvider', () => ({
  useLocale: () => ({ locale: 'de', t: translations.de }),
}))

const s = translations.de.skills

function skill(access: SkillInfo['access'], changes: Partial<SkillInfo> = {}): SkillInfo {
  return {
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
    ...changes,
  }
}

const OWNER = { mode: 'owner' } as SkillInfo['access']
const EDITOR = { mode: 'shared', permission: 'edit' } as SkillInfo['access']

function invocationField(props: { editable: boolean; skill: SkillInfo | null }) {
  return renderToStaticMarkup(
    <SkillInvocationField
      editable={props.editable}
      id="invocation"
      onChange={() => {}}
      skill={props.skill}
      value="user_only"
    />,
  )
}

/** The opening tag of the control that opens the list of choices. */
function trigger(html: string): string {
  const tag = html.match(/<button\b[^>]*\bid="invocation"[^>]*>/)?.[0]
  if (!tag) throw new Error('the field draws no control with its id')
  return tag
}

function isDisabled(openingTag: string): boolean {
  return /\sdisabled(=""|\s|>)/.test(openingTag)
}

// The desk shows every tool through the descriptors the server publishes.
beforeEach(() => registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS))
afterEach(() => registerOperationDescriptors([]))

describe('the field that says who may activate a skill', () => {
  it('is locked for someone who edits a shared skill, and says why', () => {
    // The edit permission covers the text. Who may activate the skill is
    // the owner's choice, so the form must not offer it to an editor.
    const html = invocationField({ editable: true, skill: skill(EDITOR) })
    expect(isDisabled(trigger(html))).toBe(true)
    expect(html).toContain(s.fieldInvocationOwnerOnlyHint)
    expect(html).not.toContain(s.fieldInvocationHint)
  })

  it('stays open for the owner and for a new skill', () => {
    for (const subject of [skill(OWNER), null]) {
      const html = invocationField({ editable: true, skill: subject })
      expect(isDisabled(trigger(html))).toBe(false)
      expect(html).toContain(s.fieldInvocationHint)
      expect(html).not.toContain(s.fieldInvocationOwnerOnlyHint)
    }
  })

  it('is locked with the rest of the form when the form is read-only', () => {
    const html = invocationField({ editable: false, skill: skill(OWNER) })
    expect(isDisabled(trigger(html))).toBe(true)
    // The owner sees the lock of the whole form, not the owner-only reason.
    expect(html).toContain(s.fieldInvocationHint)
  })

  it('is named by its label, which is bound to the control', () => {
    const html = invocationField({ editable: true, skill: null })
    expect(html).toMatch(new RegExp(`<label[^>]*for="invocation"[^>]*>${s.fieldInvocation}</label>`))
  })
})

describe('a version someone else saved, as its owner sees it', () => {
  const notice = (subject: SkillInfo | null) => renderToStaticMarkup(<SkillLastEditorNotice skill={subject} />)

  it('heads the notice by what is known of the last editor', () => {
    const other = notice(skill(OWNER, { last_editor: 'other_user' }))
    expect(other).toContain(s.lastEditorOther)
    expect(other).toContain(s.lastEditorOtherNotice)
    const unknown = notice(skill(OWNER, { last_editor: 'unknown' }))
    expect(unknown).toContain(s.lastEditorUnknown)
    expect(unknown).toContain(s.lastEditorUnknownNotice)
    expect(unknown).not.toContain(s.lastEditorOtherNotice)
  })

  it('says the model waits only for a skill the model may activate', () => {
    expect(notice(skill(OWNER, { invocation: 'model_allowed', last_editor: 'unknown' }))).toContain(s.lastEditorModelWaits)
    expect(notice(skill(OWNER, { invocation: 'user_only', last_editor: 'unknown' }))).not.toContain(s.lastEditorModelWaits)
  })

  it('says the agent is told only of a version another user saved', () => {
    expect(notice(skill(OWNER, { last_editor: 'other_user' }))).toContain(s.lastEditorAgentTold)
    expect(notice(skill(OWNER, { last_editor: 'unknown' }))).not.toContain(s.lastEditorAgentTold)
  })

  it('waits while a newer version waits on the server, since the fields still show the one before', () => {
    // The notice speaks of the newest version; shown beside the older fields
    // it told the owner the fields were someone else's.
    const waiting = renderToStaticMarkup(<SkillLastEditorNotice skill={skill(OWNER, { last_editor: 'other_user' })} waiting />)
    expect(waiting).toBe('')
    const sheetSource = readFileSync(path.join(import.meta.dirname, 'SkillSheet.tsx'), 'utf8')
    expect(sheetSource).toContain('waiting={editor.newerVersionWaits || editor.remoteConflict}')
  })

  it('always asks to check the version, naming the two fields only the owner sets', () => {
    for (const lastEditor of ['other_user', 'unknown'] as const) {
      expect(notice(skill(OWNER, { last_editor: lastEditor })))
        .toContain(s.lastEditorReview(s.fieldRequiresPlan, s.fieldAllowedTools))
    }
  })

  it('shows nothing for the owner\'s own version, for a recipient and for a new skill', () => {
    for (const subject of [skill(OWNER, { last_editor: 'owner' }), skill(EDITOR), null]) {
      expect(notice(subject)).toBe('')
    }
  })

  it('marks the skill in the library by the same words', () => {
    const badge = (subject: SkillInfo) => renderToStaticMarkup(<SkillLastEditorBadge skill={subject} />)
    expect(badge(skill(OWNER, { last_editor: 'other_user' }))).toContain(s.lastEditorOther)
    expect(badge(skill(OWNER, { last_editor: 'unknown' }))).toContain(s.lastEditorUnknown)
    expect(badge(skill(OWNER, { last_editor: 'owner' }))).toBe('')
    expect(badge(skill(EDITOR))).toBe('')
  })
})

describe('adopting a version someone else saved', () => {
  const button = (props: { dirty?: boolean; disabled?: boolean; subject: SkillInfo }) => renderToStaticMarkup(
    <SkillAdoptButton dirty={props.dirty ?? false} disabled={props.disabled ?? false} onAdopt={() => {}} skill={props.subject} />,
  )
  const opening = (html: string) => html.match(/<button\b[^>]*>/)?.[0] ?? ''

  it('is offered to the owner while nothing is changed', () => {
    const html = button({ subject: skill(OWNER, { last_editor: 'other_user' }) })
    expect(html).toContain(s.adoptVersion)
    expect(isDisabled(opening(html))).toBe(false)
    expect(button({ subject: skill(OWNER, { last_editor: 'unknown' }) })).toContain(s.adoptVersion)
  })

  it('goes once a change is typed: saving it adopts the version', () => {
    expect(button({ dirty: true, subject: skill(OWNER, { last_editor: 'other_user' }) })).toBe('')
  })

  it('is locked while a newer version waits to be loaded', () => {
    expect(isDisabled(opening(button({ disabled: true, subject: skill(OWNER, { last_editor: 'other_user' }) })))).toBe(true)
  })

  it('is not offered for the owner\'s own version nor to a recipient', () => {
    expect(button({ subject: skill(OWNER, { last_editor: 'owner' }) })).toBe('')
    expect(button({ subject: skill(EDITOR) })).toBe('')
  })
})

describe('the approvals of a skill', () => {
  it('offer the two values the server keeps: the mode decides, or every approval is asked', () => {
    expect(skillApprovalChoices(s)).toEqual([
      { label: 'Modus entscheidet', value: 'auto' },
      { label: 'Immer nachfragen', value: 'always' },
    ])
    expect(s.fieldRequiresPlan).toBe('Freigaben')
  })
})

describe('the plan policy and the tools of a shared skill', () => {
  const plan = (subject: SkillInfo | null) => renderToStaticMarkup(
    <SkillPlanField editable id="plan" onChange={() => {}} skill={subject} value="always" />,
  )
  const tools = (subject: SkillInfo | null) => renderToStaticMarkup(
    <SkillToolsField editable onChange={() => {}} skill={subject} value={['web_instant']} />,
  )
  const planTrigger = (html: string) => html.match(/<button\b[^>]*\bid="plan"[^>]*>/)?.[0] ?? ''
  const chips = (html: string) => [...html.matchAll(/<button\b[^>]*>/g)].map((match) => match[0])
  /** What each chip says, its tags stripped and the escapes of the markup undone. */
  const chipTexts = (html: string) => [...html.matchAll(/<button\b[^>]*>([\s\S]*?)<\/button>/g)].map((match) =>
    match[1].replace(/<[^>]+>/g, '').replace(/&amp;/g, '&').replace(/&quot;/g, '"').replace(/&#x27;/g, "'").trim(),
  )

  it('are locked for someone who edits a shared skill, each saying why', () => {
    const planHtml = plan(skill(EDITOR))
    expect(isDisabled(planTrigger(planHtml))).toBe(true)
    expect(planHtml).toContain(s.fieldRequiresPlanOwnerOnlyHint)
    const toolsHtml = tools(skill(EDITOR))
    expect(chips(toolsHtml).length).toBeGreaterThan(0)
    expect(chips(toolsHtml).every(isDisabled)).toBe(true)
    expect(toolsHtml).toContain(s.fieldAllowedToolsOwnerOnlyHint)
  })

  it('stay open for the owner and for a new skill', () => {
    for (const subject of [skill(OWNER), null]) {
      const planHtml = plan(subject)
      expect(isDisabled(planTrigger(planHtml))).toBe(false)
      expect(planHtml).toContain(s.fieldRequiresPlanHint)
      const toolsHtml = tools(subject)
      expect(chips(toolsHtml).some(isDisabled)).toBe(false)
      expect(toolsHtml).toContain(s.fieldAllowedToolsHint)
    }
  })

  it('offer every tool the server lets a skill name, and keep a stored one visible before the descriptors arrive', () => {
    const offered = DEMO_OPERATION_DESCRIPTORS.filter((entry) => entry.skill_restrictable).length
    expect(chips(tools(skill(OWNER)))).toHaveLength(offered)
    registerOperationDescriptors([])
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const before = tools(skill(OWNER))
    warn.mockRestore()
    expect(chips(before)).toHaveLength(1)
    expect(chipTexts(before)).toEqual(['web_instant'])
  })

  it('name each tool in the reader words, not by the name the model calls it', () => {
    const offered = DEMO_OPERATION_DESCRIPTORS.filter((entry) => entry.skill_restrictable)
    const texts = chipTexts(tools(skill(OWNER)))
    expect(texts).toEqual(offered.map((entry) => translationAt(translations.de, entry.label_key)))
    expect(texts.filter((text) => offered.some((entry) => entry.tool === text))).toEqual([])
  })
})
