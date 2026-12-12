import type { ResourceAccess } from '@/features/sharing/types'
import { fill } from '@/i18n/fill'
import type { TranslationDictionary } from '@/i18n/translations'

/**
 * Skill library domain logic: the wire types of
 * `/v1/skills` and the pure helpers behind the editor — placeholder
 * extraction (the FE twin of the server's `extract_placeholders`,
 * same regex, so scaffolding and the save validation can never
 * disagree) and the point scaffolding that keeps declared points
 * coupled to the `{{name}}` slots in the instructions.
 */

export type SkillAccess = ResourceAccess

/** One clarification point as stored/served (sanitized ids server-side). */
export type SkillPointInfo = {
  id?: string
  name: string
  question: string
  options: { id?: string; label: string; description?: string }[]
  required: boolean
  default_assumption: string
}

/** Who saved the version in force, as the server tells the owner: the owner,
 * another user, or not recorded (saved before the server recorded it, or by
 * an account since deleted). A recipient gets no field. */
export type SkillLastEditor = 'owner' | 'other_user' | 'unknown'

/** The `/v1/skills` wire record. */
export type SkillInfo = {
  id: string
  label: string
  title: string
  description: string
  when_to_use: string
  instructions_markdown: string
  clarification_points: SkillPointInfo[]
  deliverable: '' | 'chat' | 'canvas' | 'email' | 'talking_points'
  allowed_tools: string[]
  requires_plan: 'always' | 'auto'
  invocation: 'user_only' | 'model_allowed'
  argument_hint: string
  model_tier: '' | 'high' | 'mid' | 'fast'
  effort: string
  include_in_autocomplete: boolean
  revision: number
  created_at: number
  updated_at: number
  access: SkillAccess
  last_editor?: SkillLastEditor
}

/** A part of an imported SKILL.md the skill does not carry: a pre-approval (`allowed-tools`), never
 * taken over, a field Inqtrix does not know, or a file the instructions refer to (a SKILL.md
 * carries no files). */
export type SkillNotTaken = {
  field: string
  reason: 'pre_approval' | 'not_supported' | 'file_reference'
  value: string
}

/** The import response: the new skill, and what the import did not take over. */
export type ImportedSkill = SkillInfo & { not_taken: SkillNotTaken[] }

/** The skill an import made, apart from the report of what it did not take over. */
export function splitImport(imported: ImportedSkill): { skill: SkillInfo; notTaken: SkillNotTaken[] } {
  const { not_taken: notTaken, ...skill } = imported
  return { skill, notTaken }
}

/** What the sheet says after an import that left parts of the file out; empty when it took everything. */
export function importNotice(
  notTaken: readonly SkillNotTaken[],
  s: { importPreApproval: string; importNotSupported: string; importFileReferences: string },
): string {
  const lines = notTaken
    .filter((item) => item.reason === 'pre_approval')
    .map((item) => fill(s.importPreApproval, { value: item.value }))
  const unknown = notTaken.filter((item) => item.reason === 'not_supported').map((item) => item.field)
  if (unknown.length) lines.push(fill(s.importNotSupported, { fields: unknown.join(', ') }))
  const files = notTaken.filter((item) => item.reason === 'file_reference').map((item) => item.value)
  if (files.length) lines.push(fill(s.importFileReferences, { files: files.join(', ') }))
  return lines.join(' ')
}

/** The writable fields (create/update body). */
export type SkillPayload = Omit<
  SkillInfo,
  'id' | 'created_at' | 'updated_at' | 'revision' | 'access' | 'last_editor'
>

/** Server twins of content/skills.py MAX_CLARIFICATION_POINTS /
 * MAX_POINT_OPTIONS — the editor caps VISIBLY at the same numbers the
 * validator enforces. */
export const MAX_SKILL_POINTS = 5
export const MAX_POINT_OPTIONS = 4

const PLACEHOLDER_PATTERN = /\{\{\s*([a-zA-Z0-9_-]+)\s*\}\}/g

/** The ordered, de-duplicated `{{name}}` tokens of a skill body. */
export function extractPlaceholders(instructionsMarkdown: string): string[] {
  const seen: string[] = []
  for (const match of instructionsMarkdown.matchAll(PLACEHOLDER_PATTERN)) {
    if (!seen.includes(match[1])) seen.push(match[1])
  }
  return seen
}

export function emptySkillPoint(name = ''): SkillPointInfo {
  return {
    name,
    question: '',
    options: [],
    required: false,
    default_assumption: '',
  }
}

/**
 * Keep the point list coupled to the instructions (plan `3.4`): every
 * placeholder gets a row (existing rows keep their content), rows for
 * REMOVED placeholders stay — they may be intentional context-only
 * points, deleting authored content on a text edit would be data loss.
 * Order: placeholder rows in text order first, then the free rows.
 */
export function scaffoldPoints(
  instructionsMarkdown: string,
  points: SkillPointInfo[],
): SkillPointInfo[] {
  const placeholders = extractPlaceholders(instructionsMarkdown)
  const byName = new Map(
    points.filter((point) => point.name).map((point) => [point.name, point]),
  )
  const placeholderRows = placeholders.map(
    (name) => byName.get(name) ?? emptySkillPoint(name),
  )
  const freeRows = points.filter(
    (point) => !point.name || !placeholders.includes(point.name),
  )
  return [...placeholderRows, ...freeRows]
}

/** Placeholders that would fail the server's coupling rule (400). */
export function uncoveredPlaceholders(
  instructionsMarkdown: string,
  points: SkillPointInfo[],
): string[] {
  const names = new Set(
    points
      .filter((point) => point.name && point.question.trim())
      .map((point) => point.name),
  )
  return extractPlaceholders(instructionsMarkdown).filter(
    (name) => !names.has(name),
  )
}

export function emptySkillPayload(): SkillPayload {
  return {
    label: '',
    title: '',
    description: '',
    when_to_use: '',
    instructions_markdown: '',
    clarification_points: [],
    deliverable: '',
    allowed_tools: [],
    requires_plan: 'auto',
    invocation: 'user_only',
    argument_hint: '',
    model_tier: '',
    effort: '',
    include_in_autocomplete: true,
  }
}

export function payloadFromSkill(skill: SkillInfo): SkillPayload {
  return {
    label: skill.label,
    title: skill.title,
    description: skill.description,
    when_to_use: skill.when_to_use,
    instructions_markdown: skill.instructions_markdown,
    clarification_points: skill.clarification_points.map((point) => ({
      name: point.name,
      question: point.question,
      options: point.options.map((option) => ({
        label: option.label,
        description: option.description ?? '',
      })),
      required: point.required,
      default_assumption: point.default_assumption,
    })),
    deliverable: skill.deliverable,
    allowed_tools: [...skill.allowed_tools],
    requires_plan: skill.requires_plan,
    invocation: skill.invocation,
    argument_hint: skill.argument_hint,
    model_tier: skill.model_tier,
    effort: skill.effort,
    include_in_autocomplete: skill.include_in_autocomplete,
  }
}

/** Owner or edit-grant may save; view-grant and unknown stay read-only. */
export function canEditSkill(skill: SkillInfo | null): boolean {
  if (!skill) return true
  return skill.access.mode !== 'shared' || skill.access.permission !== 'view'
}

/**
 * Who may activate a skill, whether its run must show a plan and which
 * tools it may use stay the owner's choice: the owner's model activates a
 * `model_allowed` skill on its own, so a recipient who edits the text must
 * not be the one who widens what it does. The server refuses a recipient's
 * change of `invocation`, `requires_plan` and `allowed_tools`; the editor
 * does not offer it.
 */
export function canChangeOwnerSettings(skill: SkillInfo | null): boolean {
  return skill == null || skill.access.mode !== 'shared'
}

type SkillTexts = TranslationDictionary['skills']

/** What the owner is told of a version someone else saved, or whose editor
 * is not recorded: the badge in the library, the head of the notice, the
 * note in the slash menu and on the capsule. Null for the owner's own
 * version and wherever the server names no editor. */
export function lastEditorNote(skill: Pick<SkillInfo, 'last_editor'>, texts: SkillTexts): string | null {
  if (skill.last_editor === 'other_user') return texts.lastEditorOther
  if (skill.last_editor === 'unknown') return texts.lastEditorUnknown
  return null
}

/**
 * Whether a newer version of the open skill may replace a draft nobody has
 * changed, without asking. Not a version of an own skill someone else
 * saved: every save of the owner adopts the version it was opened with, so
 * a version loaded unseen would be adopted by the next ordinary save.
 */
export function reloadsSilently(skill: SkillInfo): boolean {
  return skill.access.mode === 'shared' || skill.last_editor === undefined || skill.last_editor === 'owner'
}

/** A skill as the slash menu of the Agent Desk lists it. */
export type SlashSkill = Pick<SkillInfo, 'argument_hint' | 'description' | 'id' | 'label' | 'last_editor'>

export function slashSkill(skill: SkillInfo): SlashSkill {
  return {
    argument_hint: skill.argument_hint,
    description: skill.description,
    id: skill.id,
    label: skill.label,
    last_editor: skill.last_editor,
  }
}

/** The second line of a skill in the slash menu: who saved it last, when
 * that is not the owner, before its argument hint or its description. */
export function slashSkillHint(skill: SlashSkill, texts: SkillTexts): string {
  const note = lastEditorNote(skill, texts)
  const hint = skill.argument_hint || skill.description
  return note && hint ? `${note} · ${hint}` : note ?? hint
}

/** Deletion stays owner-only (shares never delete). */
export function canDeleteSkill(skill: SkillInfo | null): boolean {
  return skill != null && skill.access.mode !== 'shared'
}
