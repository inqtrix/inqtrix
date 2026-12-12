import { createProjectEntityId } from './entityId'
import type { KnowledgeSessionRecord } from './types'

export const DEFAULT_KNOWLEDGE_SESSION_TITLE = 'Neue Wissens-Sitzung'

export function createBootstrapKnowledgeSession(
  createdAt: string,
): KnowledgeSessionRecord {
  return {
    createdAt,
    id: createProjectEntityId('ks'),
    isBootstrapPlaceholder: true,
    title: DEFAULT_KNOWLEDGE_SESSION_TITLE,
    updatedAt: createdAt,
  }
}
