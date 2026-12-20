import type { JSONContent } from '@tiptap/core'
import { useMemo, type Dispatch, type SetStateAction } from 'react'

import { COMMAND_PILL_NAME } from '@/features/composer'
import type { AgentResponseForm } from './AgentComposer'
import type { AgentCanvasCommentDraft } from './canvas/commentQueue'
import {
  DEFAULT_AGENT_SOURCE_POLICY,
  type AgentKnowledgeSwitch,
  type AgentSourcePolicy,
} from './executionPolicy'

/**
 * Everything the Agent Desk draft carries besides its plain text: the
 * composer document with its capsules where the user put them, what is
 * attached to it, and the run setup chosen for it.
 *
 * It lives in the desk, not in the workspace: the desk unmounts a workspace
 * on every view switch, and a draft that lived in the workspace came back as
 * bare text — capsules gone from the sentence, attachments dropped, the
 * run setup reset. The plain text lives beside it (`agentDraftQuestion`), which
 * the menus and the empty-state examples read and write.
 */
export type AgentComposerDraft = {
  checkpoint?: import('./budget/Checkpoint').CheckpointDraft
  inputTarget?: import('./sessionInputs').InputTarget
  /** Selection comments queued for the next submission. */
  canvasCommentQueue: AgentCanvasCommentDraft[]
  /** The composer document, capsules included; null before the first edit. */
  doc: JSONContent | null
  /** The knowledge switch of a session that does not exist yet. */
  knowledgeSwitch: AgentKnowledgeSwitch | undefined
  pinnedCanvasArtifactId: string | null
  reportIds: string[]
  responseForm: AgentResponseForm
  ruleIds: string[]
  skillIds: string[]
  /** The source policy of a session that does not exist yet. */
  sourcePolicy: AgentSourcePolicy
}

export function emptyAgentComposerDraft(): AgentComposerDraft {
  return {
    canvasCommentQueue: [],
    doc: null,
    knowledgeSwitch: undefined,
    pinnedCanvasArtifactId: null,
    reportIds: [],
    responseForm: 'auto',
    ruleIds: [],
    skillIds: [],
    sourcePolicy: { ...DEFAULT_AGENT_SOURCE_POLICY },
  }
}

/** Whether the user typed or attached something not sent yet: *question* is
 * the draft's plain text (`agentDraftQuestion`). A reload of the page would
 * lose it, since the draft lives only in the desk's state; the run setup
 * alone is no such work. */
export function hasUnsentAgentDraft(question: string, draft: AgentComposerDraft): boolean {
  return draft.checkpoint !== undefined || question.trim() !== ''
    || draft.pinnedCanvasArtifactId !== null
    || Boolean(draft.doc?.content?.some((block) => block.content?.some((node) =>
      node.type === COMMAND_PILL_NAME && (node.attrs?.pillTyped
        || !['knowledge', 'responseForm'].includes(node.attrs?.pillKind)))))
    || draft.canvasCommentQueue.length > 0
    || draft.reportIds.length > 0
    || draft.ruleIds.length > 0
    || draft.skillIds.length > 0
}

/** A setter for ONE field of the draft with the `useState` contract: a
 * value, or an updater that receives the field's current value. */
export function draftFieldSetter<K extends keyof AgentComposerDraft>(
  setDraft: Dispatch<SetStateAction<AgentComposerDraft>>,
  key: K,
): Dispatch<SetStateAction<AgentComposerDraft[K]>> {
  return (next) => setDraft((draft) => {
    const value = typeof next === 'function'
      ? (next as (current: AgentComposerDraft[K]) => AgentComposerDraft[K])(draft[key])
      : next
    return Object.is(value, draft[key]) ? draft : { ...draft, [key]: value }
  })
}

/** One field of the draft as `[value, setValue]`; the setter keeps its
 * identity, so effects and callbacks that depend on it do not rerun. */
export function useDraftField<K extends keyof AgentComposerDraft>(
  draft: AgentComposerDraft,
  setDraft: Dispatch<SetStateAction<AgentComposerDraft>>,
  key: K,
): [AgentComposerDraft[K], Dispatch<SetStateAction<AgentComposerDraft[K]>>] {
  const setField = useMemo(() => draftFieldSetter(setDraft, key), [setDraft, key])
  return [draft[key], setField]
}
