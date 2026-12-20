import type { CreateResearchRunRequest } from '@/features/researchRuns/types'

import type { AgentKnowledgeScope } from './executionPolicy'

type RunOptions = {
  agentOverrides: CreateResearchRunRequest['agentOverrides']
  autonomy: string
  collectionIds: string[]
  knowledgeScope: AgentKnowledgeScope
  locale: 'de' | 'en'
  responseForm: CreateResearchRunRequest['responseForm']
  sourcePolicy: CreateResearchRunRequest['sourcePolicy']
  /** The provider stack the user chose; the server takes its default where none is given. */
  stack?: string
}

/** The same model, source and language choices travel with a scheduled assignment. */
export function agentRunOptions(input: RunOptions): NonNullable<import('./types').SendAgentInput['options']> {
  return {
    agentOverrides: input.agentOverrides,
    autonomy: input.autonomy,
    // Chips pin; the session switch asks for every visible collection (the
    // server resolves and pins the boundary); otherwise no knowledge at all.
    knowledgeFilters:
      input.knowledgeScope === 'pinned'
        ? { collectionIds: input.collectionIds }
        : input.knowledgeScope === 'all'
          ? { collectionIds: [], scope: 'all' }
          : undefined,
    stack: input.stack,
    responseForm: input.responseForm,
    sourcePolicy: input.sourcePolicy,
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    uiLanguage: input.locale,
  }
}

/**
 * What the Agent Desk sends to start a run on the kernel, the only engine a
 * run starts on. The interface language goes with it: where the question
 * leaves its own language open, the server answers and words its checks in
 * the language of the desk. So does the browser's time zone, which dates the
 * run's prompts.
 */
export function agentRunRequest(input: RunOptions & {
  canvasContext: CreateResearchRunRequest['canvasContext']
  documentId: string | undefined
  question: string
  reportIds: string[]
  ruleIds: string[]
  sessionId: string
  skillIds: string[]
}): CreateResearchRunRequest {
  return {
    ...agentRunOptions(input),
    canvasContext: input.canvasContext,
    documentId: input.documentId,
    mode: 'agent_kernel',
    question: input.question,
    reportIds: input.reportIds.length > 0 ? input.reportIds : undefined,
    reportRuleIds: input.ruleIds.length > 0 ? input.ruleIds : undefined,
    sessionId: input.sessionId,
    skillIds: input.skillIds.length > 0 ? input.skillIds : undefined,
  }
}
