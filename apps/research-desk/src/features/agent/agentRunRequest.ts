import type { CreateResearchRunRequest } from '@/features/researchRuns/types'

import type { AgentKnowledgeScope } from './executionPolicy'

/**
 * What the Agent Desk sends to start a run on the kernel, the only engine a
 * run starts on. The interface language goes with it: where the question
 * leaves its own language open, the server answers and words its checks in
 * the language of the desk. So does the browser's time zone, which dates the
 * run's prompts.
 */
export function agentRunRequest(input: {
  agentOverrides: CreateResearchRunRequest['agentOverrides']
  autonomy: string
  canvasContext: CreateResearchRunRequest['canvasContext']
  collectionIds: string[]
  documentId: string | undefined
  knowledgeScope: AgentKnowledgeScope
  locale: 'de' | 'en'
  question: string
  reportIds: string[]
  responseForm: CreateResearchRunRequest['responseForm']
  ruleIds: string[]
  sessionId: string
  skillIds: string[]
  sourcePolicy: CreateResearchRunRequest['sourcePolicy']
  /** The provider stack the user chose; the server takes its default where none is given. */
  stack?: string
}): CreateResearchRunRequest {
  return {
    agentOverrides: input.agentOverrides,
    autonomy: input.autonomy,
    canvasContext: input.canvasContext,
    documentId: input.documentId,
    // Chips pin; the session switch asks for every visible collection (the
    // server resolves and pins the boundary); otherwise no knowledge at all.
    knowledgeFilters:
      input.knowledgeScope === 'pinned'
        ? { collectionIds: input.collectionIds }
        : input.knowledgeScope === 'all'
          ? { collectionIds: [], scope: 'all' }
          : undefined,
    mode: 'agent_kernel',
    question: input.question,
    stack: input.stack,
    reportIds: input.reportIds.length > 0 ? input.reportIds : undefined,
    reportRuleIds: input.ruleIds.length > 0 ? input.ruleIds : undefined,
    responseForm: input.responseForm,
    sessionId: input.sessionId,
    skillIds: input.skillIds.length > 0 ? input.skillIds : undefined,
    sourcePolicy: input.sourcePolicy,
    timeZone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    uiLanguage: input.locale,
  }
}
