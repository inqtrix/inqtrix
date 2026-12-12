import { useEffect, useMemo, useState, type Dispatch } from 'react'

import { FolderOpen, Paperclip, type LucideIcon } from '@/components/icons'
import { createRuleId, normalizeRuleLabel } from './ruleLabels'
import {
  chatRuleAvailability,
  normalizeChatRule,
  normalizeLinkedContextRefs,
} from '@/features/project/chatRules'
import { contextPackPlaceholder, renderChatRuleAttachmentContent } from '@/features/project/chatRuleRendering'
import {
  chatAttachmentChipsFromRefs,
  chatContextRefKey,
  dedupeChatContextRefs,
  fileGroupMentionOptions,
  fileMentionOptions,
} from '@/features/project/selectors'
import type {
  ChatContextReferenceRecord,
  ChatRuleCategory,
  ChatRuleRecord,
  ProjectState,
} from '@/features/project/types'
import type { ResearchDeskAction } from '@/features/researchDesk/state'
import { useTextImprovement, type TextImprovementApiOptions } from '@/features/textImprove'
import type { useLocale } from '@/i18n/LocaleProvider'
import {
  TemplateConflictError,
  canDeleteRule,
  canEditRule,
  canSavePromptDraft,
  hasPromptDraftConflict,
} from './templateSync'
import { ruleCallName, templateKind } from './templates'
import type { TemplateSyncHandle } from './useTemplateSync'
import { fill } from '@/i18n/fill'

type Locale = ReturnType<typeof useLocale>['locale']
type Translations = ReturnType<typeof useLocale>['t']

/** What a person is writing in the sheet of a rule, before it is saved. */
export type RuleDraft = {
  /** Can be attached to a task in the Agent Desk. */
  agentDesk: boolean
  baseRevision: number | null
  category: ChatRuleCategory
  contentMarkdown: string
  /** Can be attached to an instruction in the Editor. */
  editor: boolean
  error: string | null
  isDirty: boolean
  label: string
  linkedContextRefs: ChatContextReferenceRecord[]
  selectedRuleId: string | null
  /** Immutable server destination of the draft loaded from a synced rule. */
  sourceTemplateId: string | null
  title: string
}

/** A file or a group of files a context pack can bring along. */
export type ContextPickerOption = {
  icon: LucideIcon
  key: string
  label: string
  ref: ChatContextReferenceRecord
  title: string
  type: 'file' | 'group'
}

function emptyDraft(category: ChatRuleCategory): RuleDraft {
  return {
    agentDesk: true,
    baseRevision: null,
    category,
    contentMarkdown: '',
    editor: true,
    error: null,
    isDirty: false,
    label: '',
    linkedContextRefs: [],
    selectedRuleId: null,
    sourceTemplateId: null,
    title: '',
  }
}

export function draftFromRule(rule: ChatRuleRecord): RuleDraft {
  const normalized = normalizeChatRule(rule)
  return {
    ...chatRuleAvailability(normalized),
    baseRevision: normalized.serverRevision ?? null,
    category: normalized.category ?? 'instruction',
    contentMarkdown: normalized.contentMarkdown,
    error: null,
    isDirty: false,
    label: normalized.label,
    linkedContextRefs: normalized.linkedContextRefs ?? [],
    selectedRuleId: normalized.id,
    sourceTemplateId: normalized.serverTemplateId ?? null,
    title: normalized.title,
  }
}

/** Where a saved rule counts. What was made for the chat is no longer
 * written: the Agent Desk took its place. */
function visibilityOf(draft: RuleDraft) {
  return { agent: draft.agentDesk, chat: false, editor: draft.editor }
}

function draftRuleRecord(draft: RuleDraft, selectedRule: ChatRuleRecord | null): ChatRuleRecord {
  const now = new Date().toISOString()
  return normalizeChatRule({
    category: draft.category,
    contentMarkdown: draft.contentMarkdown,
    createdAt: selectedRule?.createdAt ?? now,
    id: draft.selectedRuleId ?? 'prompt-preview',
    includeInAutocomplete: draft.agentDesk || draft.editor,
    label: draft.label || 'preview',
    linkedContextRefs: draft.category === 'context' ? draft.linkedContextRefs : [],
    title: draft.title || draft.label || 'Preview',
    updatedAt: selectedRule?.updatedAt ?? now,
    visibility: visibilityOf(draft),
  })
}

/** What a rule of a kind is for, with how it is called. */
export function ruleUsage(draft: RuleDraft, t: Translations): string {
  const label = normalizeRuleLabel(draft.label) || t.promptLibrary.labelPlaceholder
  return fill((templateKind(draft.category).usage?.(t) ?? ''), { mention: ruleCallName(label), placeholder: contextPackPlaceholder })
}

function improvementCategory(category: ChatRuleCategory) {
  if (category === 'function') {
    return {
      guidance: 'This prompt is a Function: it performs a reusable transformation such as translation, summarization, extraction, or rewriting. Optimize for clear inputs, task boundaries, reuse, and predictable output behavior.',
      name: 'Function',
    }
  }
  if (category === 'context') {
    return {
      guidance: `This prompt is a Context Pack: it provides long reusable context and may include rendered database file blocks. Preserve ${contextPackPlaceholder} exactly if it is present. If a file insertion point would improve the prompt, use ${contextPackPlaceholder} exactly once.`,
      name: 'Context Pack',
    }
  }
  return {
    guidance: 'This prompt is an Instruction: it changes the model role, behavior, style, working method, or skill posture. Optimize it as reusable model guidance without turning it into a one-off task.',
    name: 'Instruction',
  }
}

function improvementGuidance(draft: RuleDraft, t: Translations) {
  const label = normalizeRuleLabel(draft.label) || 'draft-label'
  const category = improvementCategory(draft.category)
  return [
    `Template kind: ${category.name}.`,
    `Call name: ${ruleCallName(label)}.`,
    category.guidance,
    `Current UI usage guidance: ${ruleUsage(draft, t)}`,
    'Do not include this guidance in the improved prompt. Return only the improved prompt content.',
  ].join('\n')
}

function messageFromUnknown(error: unknown) {
  return error instanceof Error ? error.message : String(error)
}

/**
 * The rule a person has open in the sheet: its draft, what stands against
 * saving it, and what can be done with it. The draft outlives a refresh of
 * the rules while it is dirty, so a newer server version shows as a conflict
 * instead of replacing what was typed.
 */
export function useRuleEditor({
  dispatch,
  initialDraft,
  locale,
  onGone,
  rules,
  state,
  t,
  templateSync,
  textImprovement,
}: {
  dispatch: Dispatch<ResearchDeskAction>
  /** A draft kept from an earlier visit of the page. */
  initialDraft?: RuleDraft
  locale: Locale
  /** The open rule is gone (deleted elsewhere, share withdrawn) and nothing
   * was typed: there is nothing left to show. */
  onGone: () => void
  rules: readonly ChatRuleRecord[]
  state: ProjectState
  t: Translations
  templateSync: TemplateSyncHandle | null
  textImprovement: Omit<TextImprovementApiOptions, 'locale'>
}) {
  const [draft, setDraft] = useState<RuleDraft>(() => initialDraft ?? emptyDraft('instruction'))
  const [contextQuery, setContextQuery] = useState('')
  const [improveError, setImproveError] = useState<string | null>(null)
  const [isSaving, setIsSaving] = useState(false)
  const improvement = useTextImprovement({
    ...textImprovement,
    locale,
    messages: {
      requestFailed: (message) => `${t.textImprove.requestFailed}: ${message}`,
      sensitiveText: t.textImprove.sensitiveText,
      unavailable: t.textImprove.unavailable,
    },
  })

  const selectedRule = draft.selectedRuleId
    ? rules.find((rule) => rule.id === draft.selectedRuleId)
      ?? (draft.sourceTemplateId ? rules.find((rule) => rule.serverTemplateId === draft.sourceTemplateId) : null)
      ?? null
    : null
  const sourceUnavailable = draft.sourceTemplateId !== null && selectedRule === null
  const remoteConflict = draft.isDirty && hasPromptDraftConflict(draft.sourceTemplateId, selectedRule, draft.baseRevision)
  const permissionDowngraded = Boolean(draft.isDirty && selectedRule && !canEditRule(selectedRule))
  const canSave = canSavePromptDraft(draft.sourceTemplateId, selectedRule, draft.baseRevision)
  /** Shared for reading only: the fields show the rule and take no change. */
  const readOnly = Boolean(selectedRule && !canEditRule(selectedRule))

  const fileOptions = fileMentionOptions(state)
  const fileGroupOptions = fileGroupMentionOptions(state)
  const contextOptions = useMemo(
    () => [
      ...fileGroupOptions.map<ContextPickerOption>((group) => ({
        icon: FolderOpen,
        key: `file-group:${group.groupId}`,
        label: `@filegroups:${group.label}`,
        ref: { groupId: group.groupId, kind: 'file-group' as const },
        title: group.title,
        type: 'group' as const,
      })),
      ...fileOptions.map<ContextPickerOption>((file) => ({
        icon: Paperclip,
        key: `file-asset:${file.fileId}`,
        label: `@files:${file.label}`,
        ref: { fileId: file.fileId, kind: 'file-asset' as const },
        title: file.title,
        type: 'file' as const,
      })),
    ],
    [fileGroupOptions, fileOptions],
  )
  const contextChips = chatAttachmentChipsFromRefs(state, draft.linkedContextRefs)

  function show(next: RuleDraft) {
    setDraft(next)
    setContextQuery('')
    setImproveError(null)
    improvement.clearProposal()
  }

  /** Opens a rule; without one, a new rule of the given kind. */
  function load(rule: ChatRuleRecord | null, category: ChatRuleCategory = 'instruction') {
    show(rule ? draftFromRule(rule) : emptyDraft(category))
  }

  // Keep an untouched open draft synchronized with an authoritative refresh.
  // A dirty draft stays in place so optimistic concurrency can surface the
  // conflict instead of silently discarding the user's text.
  useEffect(() => {
    if (!draft.selectedRuleId || draft.isDirty) return
    if (!selectedRule) {
      onGone()
      return
    }
    setDraft(draftFromRule(selectedRule))
  }, [
    draft.isDirty,
    draft.selectedRuleId,
    rules,
    selectedRule?.access?.permission,
    selectedRule?.serverRevision,
    selectedRule?.updatedAt,
  ])

  function update(patch: Partial<RuleDraft>) {
    setDraft((current) => ({
      ...current,
      ...patch,
      error: patch.error === undefined ? null : patch.error,
      isDirty: patch.isDirty ?? true,
    }))
  }

  function toggleContextRef(ref: ChatContextReferenceRecord) {
    const key = chatContextRefKey(ref)
    const exists = draft.linkedContextRefs.some((item) => chatContextRefKey(item) === key)
    update({
      linkedContextRefs: exists
        ? draft.linkedContextRefs.filter((item) => chatContextRefKey(item) !== key)
        : dedupeChatContextRefs([...draft.linkedContextRefs, ref]),
    })
  }

  /** The draft becomes a rule of its own: a new one, not yet saved. */
  function keepAsCopy() {
    setDraft((current) => ({
      ...current,
      baseRevision: null,
      error: null,
      isDirty: true,
      label: normalizeRuleLabel(`${current.label.replace(/-copy$/, '')}-copy`),
      selectedRuleId: createRuleId(),
      sourceTemplateId: null,
    }))
  }

  /** Back to what is stored: the typed changes are dropped. */
  function discard() {
    if (selectedRule) show(draftFromRule(selectedRule))
    else onGone()
  }

  async function save(): Promise<boolean> {
    if (sourceUnavailable) {
      update({ error: t.promptLibrary.sourceUnavailable, isDirty: draft.isDirty })
      return false
    }
    if (!canEditRule(selectedRule)) return false
    const label = normalizeRuleLabel(draft.label)
    const title = draft.title.trim() || label
    const contentMarkdown = draft.contentMarkdown.trim()
    if (!label) {
      update({ error: t.promptLibrary.labelRequired, isDirty: draft.isDirty })
      return false
    }
    if (rules.some((rule) => rule.label === label && rule.id !== draft.selectedRuleId)) {
      update({ error: t.promptLibrary.labelDuplicate, isDirty: draft.isDirty })
      return false
    }
    if (!contentMarkdown) {
      update({ error: t.promptLibrary.promptRequired, isDirty: draft.isDirty })
      return false
    }
    const now = new Date().toISOString()
    let rule = normalizeChatRule({
      access: selectedRule?.access,
      category: draft.category,
      contentMarkdown,
      createdAt: selectedRule?.createdAt ?? now,
      id: draft.selectedRuleId ?? createRuleId(),
      includeInAutocomplete: draft.agentDesk || draft.editor,
      label,
      linkedContextRefs: draft.category === 'context' ? normalizeLinkedContextRefs(draft.linkedContextRefs) : [],
      // Retain the original server destination independently of the live
      // list record. If that destination vanished, the guard above blocks
      // the save instead of silently creating an owned template.
      serverTemplateId: draft.sourceTemplateId ?? selectedRule?.serverTemplateId,
      // The draft keeps the revision it was actually based on. A background
      // resource refresh may update selectedRule while the user is editing;
      // borrowing that newer revision here would silently bypass OCC.
      serverRevision: draft.baseRevision ?? undefined,
      title,
      updatedAt: now,
      visibility: visibilityOf(draft),
    })
    if (templateSync) {
      // Server-first write-through: the local dispatch happens only after the
      // server accepted the write (no silent divergence). The isSaving guard
      // blocks double-submits, which would mint two server templates.
      if (isSaving) return false
      setIsSaving(true)
      try {
        rule = await templateSync.saveRule(rule)
      } catch (error) {
        // A refreshed conflict updates the authoritative list but never lends
        // its revision to this dirty draft. The conflict band offers only the
        // two safe outcomes: create a copy or discard the draft.
        update({
          error: error instanceof TemplateConflictError
            ? error.refreshed ? null : t.promptLibrary.syncConflictStale
            : `${t.promptLibrary.syncFailed}: ${messageFromUnknown(error)}`,
          isDirty: draft.isDirty,
        })
        return false
      } finally {
        setIsSaving(false)
      }
      // Adoption re-keying: a first save keeps the browser-local id while the
      // server minted `pt_...`. Re-key the record to the server id so the
      // next hydrate upserts onto it instead of inserting a duplicate twin.
      if (rule.serverTemplateId && rule.id !== rule.serverTemplateId) {
        const previousId = rule.id
        rule = normalizeChatRule({ ...rule, id: rule.serverTemplateId })
        if (draft.selectedRuleId === previousId) dispatch({ ruleId: previousId, type: 'deleteChatRule' })
      }
    }
    dispatch({ rule, type: 'upsertChatRule' })
    setDraft(draftFromRule(rule))
    return true
  }

  /** Deletes the stored rule; true when it is gone. */
  async function remove(): Promise<boolean> {
    if (!selectedRule) return false
    if (templateSync) {
      try {
        await templateSync.deleteRule(selectedRule)
      } catch (error) {
        update({ error: `${t.promptLibrary.syncFailed}: ${messageFromUnknown(error)}`, isDirty: draft.isDirty })
        return false
      }
    }
    dispatch({ ruleId: selectedRule.id, type: 'deleteChatRule' })
    return true
  }

  async function improve() {
    setImproveError(null)
    try {
      await improvement.improve('prompt_template', draft.contentMarkdown, improvementGuidance(draft, t))
    } catch (error) {
      setImproveError(messageFromUnknown(error))
    }
  }

  function acceptImprovement(contentMarkdown: string) {
    update({ contentMarkdown })
    improvement.clearProposal()
    setImproveError(null)
  }

  return {
    acceptImprovement,
    canDelete: Boolean(selectedRule && canDeleteRule(selectedRule)),
    canSave,
    contextChips,
    contextOptions,
    contextQuery,
    discard,
    draft,
    improve,
    improveError,
    improvement,
    isSaving,
    keepAsCopy,
    load,
    permissionDowngraded,
    /** How the pack reads once its files are put in. */
    preview: () => renderChatRuleAttachmentContent(state, draftRuleRecord(draft, selectedRule), new Date().toISOString()),
    readOnly,
    remoteConflict,
    remove,
    save,
    selectedRule,
    setContextQuery,
    sourceUnavailable,
    toggleContextRef,
    update,
  }
}

export type RuleEditor = ReturnType<typeof useRuleEditor>
