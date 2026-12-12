import { describe, expect, it } from 'vitest'

import { translations } from '@/i18n/translations'
import { auditActionWords, type AuditWords } from './auditWords'

// The question: does every action the server writes into the audit trail
// read as words, in both languages, and does an action the words do not
// know stay what the server wrote instead of becoming a guess?

/** The actions the server writes: the names in its code, and the ones it
 * builds from a status (`run.<status>`, `indexing.<status>`). */
const SERVER_ACTIONS = [
  'admin.run_events_read',
  'agent.approval_decided', 'agent.artifact_edited', 'agent.artifact_exported', 'agent.artifact_renamed',
  'agent.clarification_answered',
  'asset.delete_completed', 'asset.delete_failed', 'asset.delete_requested',
  'audit.pseudonym_resolved',
  'auth.lockout', 'auth.login_failed', 'auth.logout', 'authz.denied',
  'chat.completed', 'chat.failed',
  'editor.collaboration_comment.created', 'editor.collaboration_comment.deleted',
  'editor.collaboration_comment.replied',
  'editor.patch_applied', 'editor.patch_proposed', 'editor.patch_rejected', 'editor.patch_shared',
  'editor_document.collaboration_enabled', 'editor_document.deleted',
  'export.audit', 'export.trace',
  'file.uploaded',
  'guest_link.accessed', 'guest_link.created', 'guest_link.password_rotated', 'guest_link.permission_updated',
  'guest_link.revoked', 'guest_link.token_rotated',
  'indexing.authorization_revoked', 'indexing.auto_resume_stopped', 'indexing.cancel_requested',
  'indexing.cancelled', 'indexing.completed', 'indexing.execution_lost', 'indexing.failed',
  'indexing.history_evicted', 'indexing.raw_rebuild_requested', 'indexing.ready_raw_by_user_choice',
  'indexing.resumed', 'indexing.retention_deleted', 'indexing.server_restarted', 'indexing.submitted',
  'indexing.superseded',
  'invitation.accepted',
  'knowledge_collection.created', 'knowledge_collection.deleted',
  'knowledge_document.added', 'knowledge_document.created', 'knowledge_document.deleted',
  'knowledge_document.reembedded', 'knowledge_document.reindexed', 'knowledge_document.revision_published',
  'knowledge_generation.activated', 'knowledge_generation.rolled_back',
  'knowledge_source.deleted',
  'pat.created', 'pat.rejected', 'pat.revoked', 'pat.used',
  'prompt_template.created', 'prompt_template.deleted', 'prompt_template.updated',
  'run.cancel_requested', 'run.cancelled', 'run.cancelled_by_admin', 'run.completed', 'run.created',
  'run.deleted', 'run.failed', 'run.imported', 'run.resumed', 'run.retention_deleted',
  'share.accepted', 'share.granted', 'share.permission_updated', 'share.revoked',
  'share.revoked_for_resource', 'share.workspace_boundary_revoked',
  'skill_template.created', 'skill_template.deleted', 'skill_template.updated',
  'user.created', 'user.deprovisioned', 'user.erased', 'user.erasure_refused', 'user.erasure_started',
  'user.login_admitted', 'user.password_reset', 'user.provisioned', 'user.role_updated',
  'user.scim_adopted', 'user.scim_enable_ignored', 'user.scim_updated',
  'workspace.created', 'workspace.deleted', 'workspace.member_removed', 'workspace.member_role_set',
  'workspace.renamed',
]

const german = translations.de.adminAudit.words as AuditWords
const english = translations.en.adminAudit.words as AuditWords

describe('the words of the audit trail', () => {
  it('say every action the server writes, in both languages', () => {
    expect(SERVER_ACTIONS.filter((action) => auditActionWords(action, german) === null)).toEqual([])
    expect(SERVER_ACTIONS.filter((action) => auditActionWords(action, english) === null)).toEqual([])
  })

  it('name the thing and what happened to it', () => {
    expect(auditActionWords('run.completed', german)).toBe('Lauf abgeschlossen')
    expect(auditActionWords('knowledge_document.reindexed', german)).toBe('Wissensdokument neu indexiert')
    expect(auditActionWords('file.uploaded', english)).toBe('File uploaded')
    // The thing is everything before the last dot.
    expect(auditActionWords('editor.collaboration_comment.replied', german)).toBe('Kommentar beantwortet')
  })

  it('have a sentence of their own where thing and happening do not read', () => {
    expect(auditActionWords('auth.lockout', german)).toBe('Anmeldung gesperrt')
    expect(auditActionWords('workspace.member_role_set', german)).toBe('Rolle in einem Arbeitsbereich gesetzt')
    // The sentence wins over thing and happening.
    expect(auditActionWords('run.cancelled_by_admin', german)).toBe('Lauf von der Verwaltung beendet')
  })

  it('do not guess: an action they do not know has no words', () => {
    expect(auditActionWords('run.teleported', german)).toBeNull()
    expect(auditActionWords('hologram.created', german)).toBeNull()
    expect(auditActionWords('nodot', german)).toBeNull()
    expect(auditActionWords('.created', german)).toBeNull()
  })

  it('know the same things and happenings in both languages', () => {
    expect(Object.keys(english.whole).sort()).toEqual(Object.keys(german.whole).sort())
    expect(Object.keys(english.things).sort()).toEqual(Object.keys(german.things).sort())
    expect(Object.keys(english.events).sort()).toEqual(Object.keys(german.events).sort())
  })
})
