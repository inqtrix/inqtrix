import { useCallback, useEffect, useRef, useState } from 'react'
import {
  createSkill,
  deleteSkill,
  exportSkillMarkdown,
  hasHttpStatus,
  importSkillMarkdown,
  listSkills,
  updateSkill,
  type ClientOptions,
  type InqtrixRequestError,
} from '@/api/inqtrixClient'
import { splitImport, type ImportedSkill, type SkillInfo, type SkillPayload } from './skillLibrary'
import { DEMO_SKILLS } from './demoSkills'

/**
 * Server-first skill state: skills are a separate vertical
 * with no browser-local legacy, so — unlike chat rules — there is no
 * local/synced dual state to reconcile. The hook loads the visible
 * list once (and after every write), surfaces errors loudly, and in
 * demo mode serves an in-memory list seeded with the demo skills so
 * the whole editor is demo-visible without a server.
 */

export type SkillsApiHandle = {
  skills: SkillInfo[]
  loading: boolean
  /** Loud, user-visible failure of the LAST operation ('' = none). */
  error: string
  /** True when writes are possible (server present or demo). */
  writable: boolean
  /** True when SKILL.md export/import works — server only; the demo
   * list is in-memory and the canonical serializer lives server-side,
   * so demo shows the controls visibly disabled instead of faking a
   * second serializer. */
  transferEnabled: boolean
  refresh: () => Promise<void>
  create: (payload: SkillPayload) => Promise<SkillInfo | null>
  update: (
    skillId: string,
    payload: SkillPayload,
    expectedRevision: number,
  ) => Promise<SkillInfo | null>
  remove: (skillId: string) => Promise<boolean>
  /** SKILL.md text of one skill, or null on failure (error is set). */
  exportMarkdown: (skillId: string) => Promise<string | null>
  /** Create a skill from SKILL.md text (server-validated). */
  importMarkdown: (markdown: string) => Promise<ImportedSkill | null>
}

/** A demo skill after the owner saved it: like the server, the save makes
 * the version the owner's own. */
export function demoSavedSkill(existing: SkillInfo, payload: SkillPayload, now: number): SkillInfo {
  return { ...existing, ...payload, last_editor: 'owner', revision: existing.revision + 1, updated_at: now }
}

export function useSkillsApi({
  clientOptions,
  demo,
  enabled,
  refreshToken = 0,
}: {
  /** Auth/workspace options for the server calls; null while locked. */
  clientOptions: ClientOptions | null
  /** Demo mode: serve the in-memory demo list, no server calls. */
  demo: boolean
  /** features.skills — false hides the tab, the hook stays inert. */
  enabled: boolean
  /** User-invalidation revision for authoritative replacement. */
  refreshToken?: number
}): SkillsApiHandle {
  const [skills, setSkills] = useState<SkillInfo[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const demoCounter = useRef(0)
  const refreshControllerRef = useRef<AbortController | null>(null)
  const refreshGenerationRef = useRef(0)

  const refresh = useCallback(async () => {
    refreshControllerRef.current?.abort()
    refreshControllerRef.current = null
    const generation = refreshGenerationRef.current + 1
    refreshGenerationRef.current = generation
    if (!enabled) {
      setSkills([])
      setError('')
      setLoading(false)
      return
    }
    if (demo) {
      setSkills((current) => (current.length ? current : [...DEMO_SKILLS]))
      setError('')
      setLoading(false)
      return
    }
    if (!clientOptions) {
      setSkills([])
      setError('')
      setLoading(false)
      return
    }
    const controller = new AbortController()
    refreshControllerRef.current = controller
    setLoading(true)
    try {
      const incoming = await listSkills({
        ...clientOptions,
        signal: controller.signal,
      })
      if (controller.signal.aborted || generation !== refreshGenerationRef.current) return
      setSkills(incoming)
      setError('')
    } catch (cause) {
      if (controller.signal.aborted || generation !== refreshGenerationRef.current) return
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      if (generation === refreshGenerationRef.current) {
        setLoading(false)
        if (refreshControllerRef.current === controller) {
          refreshControllerRef.current = null
        }
      }
    }
  }, [clientOptions, demo, enabled])

  useEffect(() => {
    void refresh()
    return () => refreshControllerRef.current?.abort()
  }, [refresh, refreshToken])

  const create = useCallback(
    async (payload: SkillPayload) => {
      if (demo) {
        demoCounter.current += 1
        const now = Date.now() / 1000
        const record: SkillInfo = {
          ...payload,
          access: { mode: 'owner' },
          last_editor: 'owner',
          id: `sk_demo_neu_${demoCounter.current}`,
          revision: 1,
          created_at: now,
          updated_at: now,
        }
        setSkills((current) => [record, ...current])
        return record
      }
      if (!clientOptions) return null
      try {
        const record = await createSkill(payload, clientOptions)
        setSkills((current) => [record, ...current])
        setError('')
        return record
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : String(cause))
        return null
      }
    },
    [clientOptions, demo],
  )

  const update = useCallback(
    async (
      skillId: string,
      payload: SkillPayload,
      expectedRevision: number,
    ) => {
      if (demo) {
        // Computed from the CURRENT list, not inside the state updater:
        // an updater side effect only looks synchronous while React
        // runs it eagerly — deferred, the return value would be null.
        const existing = skills.find((skill) => skill.id === skillId)
        if (!existing) return null
        if (existing.revision !== expectedRevision) {
          setError('Der Skill wurde zwischenzeitlich geändert.')
          return null
        }
        const updated = demoSavedSkill(existing, payload, Date.now() / 1000)
        setSkills((current) =>
          current.map((skill) => (skill.id === skillId ? updated : skill)))
        return updated
      }
      if (!clientOptions) return null
      try {
        const record = await updateSkill(
          skillId,
          { ...payload, expected_revision: expectedRevision },
          clientOptions,
        )
        setSkills((current) =>
          current.map((skill) => (skill.id === skillId ? record : skill)))
        setError('')
        return record
      } catch (cause) {
        if (hasHttpStatus(cause, 409)) {
          // Pull the winner for comparison, but never update the draft's
          // precondition automatically: a retry with borrowed authority would
          // silently overwrite the remote edit.
          const currentRevision = conflictRevisionFromError(cause)
          if (currentRevision === null) {
            console.warn('Skill conflict response omitted current_revision.', cause)
          }
          await refresh()
        }
        setError(cause instanceof Error ? cause.message : String(cause))
        return null
      }
    },
    [clientOptions, demo, refresh, skills],
  )

  const remove = useCallback(
    async (skillId: string) => {
      if (demo) {
        setSkills((current) =>
          current.filter((skill) => skill.id !== skillId))
        return true
      }
      if (!clientOptions) return false
      try {
        await deleteSkill(skillId, clientOptions)
        setSkills((current) =>
          current.filter((skill) => skill.id !== skillId))
        setError('')
        return true
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : String(cause))
        return false
      }
    },
    [clientOptions, demo],
  )

  const exportMarkdown = useCallback(
    async (skillId: string) => {
      if (demo || !clientOptions) return null
      try {
        const text = await exportSkillMarkdown(skillId, clientOptions)
        setError('')
        return text
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : String(cause))
        return null
      }
    },
    [clientOptions, demo],
  )

  const importMarkdown = useCallback(
    async (markdown: string) => {
      if (demo || !clientOptions) return null
      try {
        const imported = await importSkillMarkdown(markdown, clientOptions)
        const { skill } = splitImport(imported)
        setSkills((current) => [skill, ...current])
        setError('')
        return imported
      } catch (cause) {
        setError(cause instanceof Error ? cause.message : String(cause))
        return null
      }
    },
    [clientOptions, demo],
  )

  return {
    skills,
    loading,
    error,
    writable: demo || clientOptions != null,
    transferEnabled: !demo && clientOptions != null,
    refresh,
    create,
    update,
    remove,
    exportMarkdown,
    importMarkdown,
  }
}

function conflictRevisionFromError(error: unknown): number | null {
  const value = (error as InqtrixRequestError | undefined)?.detail
    ?.current_revision
  return Number.isInteger(value) && Number(value) > 0 ? Number(value) : null
}
