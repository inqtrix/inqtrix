import { Meter } from '@/components/ui/meter'
import { PhaseSegments } from '@/components/ui/phase-segments'
import { countLabel } from '@/i18n/plural'
import type { TranslationDictionary } from '@/i18n/translations'
import type { ResourceAccess } from '@/features/sharing/types'
import { BUILD_STAGES, type IndexCondition } from './resourcesModel'
import { fill } from '@/i18n/fill'

type Resources = TranslationDictionary['resources']

/** Whose a collection on the server is, in the words its card and the foot
 * of its sheet use while it rests. */
export function collectionAccessWords(access: ResourceAccess, r: Resources): string {
  return access.mode === 'shared'
    ? `${r.sharedWithMe}, ${access.permission === 'edit' ? r.sharedEdit : r.sharedView}`
    : r.collectionSheet.accessOwn
}

/** The words and the tone of what an index says about itself, on its card
 * and in its sheet. Green: the agent finds every file. Yellow: a person has
 * to do something. Moving: a build runs. Grey: it rests. */
export function indexConditionWords(
  condition: IndexCondition,
  r: Resources,
): { tone?: 'attention' | 'done' | 'running'; words: string } {
  switch (condition.kind) {
    case 'current':
      return { tone: 'done', words: r.indexState.current }
    case 'missing':
      return { tone: 'attention', words: countLabel(condition.count, r.indexState.missingOne, r.indexState.missing) }
    case 'unbuilt':
      return { tone: 'attention', words: r.indexState.unbuilt }
    case 'stale':
      return { tone: 'attention', words: r.indexState.stale }
    case 'building':
      return condition.waiting === null
        ? { tone: 'running', words: r.indexState.building }
        : { words: r.indexState.queued }
    case 'paused':
      return { tone: 'attention', words: r.indexState.paused }
    case 'failed':
      return { tone: 'attention', words: r.indexState.failed }
    case 'leave-failed':
      return { tone: 'attention', words: r.indexState.leaveFailed }
    case 'leaving':
      return { words: r.indexState.leaving }
    case 'empty':
      return { words: r.indexState.empty }
  }
}

/** How many files an index holds and where they come from, in one sentence:
 * the collections by their names up to two, their number beyond that. */
export function indexFilesSentence(files: number, sources: readonly string[], r: Resources): string {
  if (files === 0) return r.indexFilesNone
  const count = countLabel(files, r.filesOne, r.files)
  const [first, second] = sources
  if (sources.length === 1) return fill(r.indexFilesFrom, { files: count, place: first })
  if (sources.length === 2) {
    return fill(r.indexFilesFromTwo, { files: count, first, second })
  }
  return fill(r.indexFilesFromMany, { files: count, count: String(sources.length) })
}

/** The short name of the server's reason why no index can be built here
 * (`operator_disabled`, `store_unreachable`). */
export function knowledgeUnavailableLabel(reason: string, t: TranslationDictionary): string {
  return reason === 'store_unreachable'
    ? t.vectorIndex.modeStoreUnreachable
    : t.vectorIndex.modeKnowledgeOff
}

/** The same reason as a sentence: what it means for the indexes. */
export function knowledgeUnavailableSays(reason: string, t: TranslationDictionary): string {
  return reason === 'store_unreachable'
    ? t.vectorIndex.readOnlyStoreUnreachable
    : t.vectorIndex.readOnlyKnowledgeOff
}

/** What a build says beside its state: its place in the queue while it
 * waits, otherwise its stage where the server names one and how many of its
 * files are done. */
export function buildNote(condition: Extract<IndexCondition, { kind: 'building' }>, r: Resources): string {
  if (condition.waiting !== null) return fill(r.indexQueued, { position: String(condition.waiting) })
  const done = condition.total > 0
    ? fill(r.indexProgress, { done: String(condition.done), total: String(condition.total) })
    : ''
  return [condition.stage ? r.buildStage[condition.stage] : '', done].filter(Boolean).join(' · ')
}

/** How far a build has come: its stages where the server names one, a line
 * with the share of the files otherwise; while it waits for a place in the
 * queue, neither. */
export function BuildLine({ condition, r }: { condition: Extract<IndexCondition, { kind: 'building' }>; r: Resources }) {
  if (condition.waiting !== null) return null
  if (condition.stage) {
    return (
      <span className="flex" data-build-stages={condition.stage}>
        <PhaseSegments activePhase={condition.stage} completedPhases={[]} phases={BUILD_STAGES} thin />
        <span className="sr-only">{r.buildStage[condition.stage]}</span>
      </span>
    )
  }
  const share = condition.total > 0 ? Math.min(1, condition.done / condition.total) : 0
  return (
    <Meter data-build-share share={share} />
  )
}
