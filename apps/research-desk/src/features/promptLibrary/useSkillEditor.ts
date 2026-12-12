import { useEffect, useMemo, useState } from 'react'

import {
  canDeleteSkill,
  canEditSkill,
  emptySkillPayload,
  extractPlaceholders,
  importNotice,
  payloadFromSkill,
  reloadsSilently,
  scaffoldPoints,
  splitImport,
  uncoveredPlaceholders,
  type SkillInfo,
  type SkillPayload,
  type SkillPointInfo,
} from '@/features/skills/skillLibrary'
import type { SkillsApiHandle } from '@/features/skills/useSkillsApi'
import { useTextImprovement, type TextImprovementApiOptions } from '@/features/textImprove'
import type { useLocale } from '@/i18n/LocaleProvider'

type Locale = ReturnType<typeof useLocale>['locale']
type Translations = ReturnType<typeof useLocale>['t']

/** What a person is writing in the sheet of a skill, before it is saved. */
export type SkillDraft = {
  baseRevision: number
  dirty: boolean
  error: string
  /** What the last import did not take over; kept until another skill opens. */
  notice?: string
  payload: SkillPayload
  selectedId: string | null
}

export function emptySkillDraft(): SkillDraft {
  return { baseRevision: 0, dirty: false, error: '', payload: emptySkillPayload(), selectedId: null }
}

function draftFromSkill(skill: SkillInfo): SkillDraft {
  return { baseRevision: skill.revision, dirty: false, error: '', payload: payloadFromSkill(skill), selectedId: skill.id }
}

const NO_SKILLS: SkillInfo[] = []

/**
 * The skill a person has open in the sheet: its draft, what stands against
 * saving it, and what can be done with it. A dirty draft outlives a refresh
 * of the skills, so a newer server version shows as a conflict.
 */
export function useSkillEditor({
  api,
  initialDraft,
  locale,
  onGone,
  t,
  textImprovement,
}: {
  /** The skills of this workspace; null where the server offers none. */
  api: SkillsApiHandle | null
  /** A draft kept from an earlier visit of the page. */
  initialDraft?: SkillDraft
  locale: Locale
  /** The open skill is gone and nothing was typed: nothing is left to show. */
  onGone: () => void
  t: Translations
  textImprovement: Omit<TextImprovementApiOptions, 'locale'>
}) {
  const s = t.skills
  const skills = api?.skills ?? NO_SKILLS
  const [draft, setDraft] = useState<SkillDraft>(() => initialDraft ?? emptySkillDraft())
  const improvement = useTextImprovement({
    ...textImprovement,
    locale,
    messages: {
      requestFailed: (message) => `${t.textImprove.requestFailed}: ${message}`,
      sensitiveText: t.textImprove.sensitiveText,
      unavailable: t.textImprove.unavailable,
    },
  })

  const selected = useMemo(
    () => skills.find((skill) => skill.id === draft.selectedId) ?? null,
    [skills, draft.selectedId],
  )
  const sourceUnavailable = draft.selectedId !== null && selected === null
  const newerOnServer = Boolean(draft.selectedId && selected && selected.revision !== draft.baseRevision)
  const remoteConflict = draft.dirty && newerOnServer
  /** A version of an own skill someone else saved stands on the server and
   * is not loaded unasked: the owner loads it before adopting it. */
  const newerVersionWaits = Boolean(!draft.dirty && newerOnServer && selected && !reloadsSilently(selected))
  const permissionDowngraded = Boolean(draft.dirty && selected && !canEditSkill(selected))
  const editable = draft.selectedId === null
    ? true
    : selected !== null && canEditSkill(selected) && !remoteConflict && !newerVersionWaits

  const points = useMemo(
    () => scaffoldPoints(draft.payload.instructions_markdown, draft.payload.clarification_points),
    [draft.payload.clarification_points, draft.payload.instructions_markdown],
  )
  const placeholderNames = useMemo(
    () => extractPlaceholders(draft.payload.instructions_markdown),
    [draft.payload.instructions_markdown],
  )
  const uncovered = uncoveredPlaceholders(draft.payload.instructions_markdown, points)

  /** Opens a skill; without one, a new skill. */
  function load(skill: SkillInfo | null) {
    setDraft(skill ? draftFromSkill(skill) : emptySkillDraft())
    improvement.clearProposal()
  }

  useEffect(() => {
    if (!draft.selectedId || draft.dirty) return
    if (!selected) {
      onGone()
      return
    }
    if (selected.revision !== draft.baseRevision && reloadsSilently(selected)) setDraft(draftFromSkill(selected))
  }, [draft.baseRevision, draft.dirty, draft.selectedId, selected])

  function patch(changes: Partial<SkillPayload>) {
    setDraft((current) => ({ ...current, dirty: true, payload: { ...current.payload, ...changes } }))
  }

  function patchPoint(index: number, changes: Partial<SkillPointInfo>) {
    patch({ clarification_points: points.map((point, at) => (at === index ? { ...point, ...changes } : point)) })
  }

  async function save(): Promise<boolean> {
    if (!api) return false
    const payload: SkillPayload = {
      ...draft.payload,
      clarification_points: points.filter((point) => point.question.trim() || point.name),
    }
    const saved = draft.selectedId
      ? await api.update(draft.selectedId, payload, draft.baseRevision)
      : await api.create(payload)
    if (saved) {
      setDraft(draftFromSkill(saved))
      return true
    }
    setDraft((current) => ({ ...current, error: api.error || s.saveFailed }))
    return false
  }

  /** Deletes the stored skill; true when it is gone. */
  async function remove(): Promise<boolean> {
    if (!api || !draft.selectedId) return false
    return api.remove(draft.selectedId)
  }

  /** The draft becomes a skill of its own: a new one, not yet saved. */
  function keepAsCopy() {
    setDraft((current) => ({
      ...current,
      baseRevision: 0,
      dirty: true,
      error: '',
      payload: { ...current.payload, label: `${current.payload.label.replace(/-copy$/, '')}-copy` },
      selectedId: null,
    }))
  }

  /** Back to what is stored: the typed changes are dropped. */
  function discard() {
    if (selected) load(selected)
    else onGone()
  }

  /** Opens the version that waits on the server. */
  function loadNewer() {
    if (selected) load(selected)
  }

  /** Makes a skill from a SKILL.md file and opens it; true when it worked. */
  async function importFile(file: File): Promise<boolean> {
    if (!api) return false
    const imported = await api.importMarkdown(await file.text())
    if (!imported) return false
    const { skill, notTaken } = splitImport(imported)
    load(skill)
    const notice = importNotice(notTaken, s)
    if (notice) setDraft((current) => ({ ...current, notice }))
    return true
  }

  async function exportSelected() {
    if (!api || !selected) return
    const text = await api.exportMarkdown(selected.id)
    if (text == null) return
    const url = URL.createObjectURL(new Blob([text], { type: 'text/markdown' }))
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `${selected.label}.skill.md`
    document.body.appendChild(anchor)
    anchor.click()
    anchor.remove()
    URL.revokeObjectURL(url)
  }

  async function improve() {
    setDraft((current) => ({ ...current, error: '' }))
    try {
      await improvement.improve('prompt_template', draft.payload.instructions_markdown, s.improveGuidance)
    } catch (cause) {
      setDraft((current) => ({ ...current, error: cause instanceof Error ? cause.message : String(cause) }))
    }
  }

  function acceptImprovement(instructions_markdown: string) {
    patch({ instructions_markdown })
    improvement.clearProposal()
  }

  return {
    acceptImprovement,
    canDelete: Boolean(selected && canDeleteSkill(selected)),
    /** Saving is possible: the server takes writes and the draft may change. */
    canSave: Boolean(api?.writable) && editable,
    discard,
    draft,
    editable,
    exportSelected,
    importFile,
    improve,
    improvement,
    keepAsCopy,
    load,
    loadNewer,
    newerVersionWaits,
    patch,
    patchPoint,
    permissionDowngraded,
    placeholderNames,
    points,
    remoteConflict,
    remove,
    save,
    selected,
    sourceUnavailable,
    /** Export and import of SKILL.md work: on a server, not in the demo. */
    transferEnabled: Boolean(api?.transferEnabled),
    uncovered,
  }
}

export type SkillEditor = ReturnType<typeof useSkillEditor>
