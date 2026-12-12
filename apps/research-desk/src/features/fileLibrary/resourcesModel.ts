import type {
  FileAssetRecord,
  IndexingJobLive,
  IndexingMemberLive,
  ProjectState,
  VectorIndexMemberState,
  VectorIndexRecord,
} from '@/features/project/types'
import { fileStatus, memberCellState, memberHasNoEmbeddableText } from './helpers'

/**
 * Whether the agent can find a file. It finds what is in the knowledge: a
 * file that an index has taken in. A file in several indexes names the first
 * that holds it and counts the others.
 */
export type FileKnowledge =
  | { kind: 'none' }
  | { kind: 'in'; more: number; title: string }
  /** Named for an index that is being built right now. */
  | { kind: 'joining'; title: string }
  /** Named for an index that has not been built since. */
  | { kind: 'waiting'; title: string }
  /** In an index, but without text the index could take in. */
  | { kind: 'no-text'; title: string }

/** What every file's place in the knowledge is, read once for a whole list. */
export function knowledgeByFile(indexes: readonly VectorIndexRecord[]): Map<string, FileKnowledge> {
  const held = new Map<string, { index: VectorIndexRecord; state: VectorIndexRecord['members'][number]['state'] }[]>()
  for (const index of indexes) {
    for (const member of index.members) {
      const entries = held.get(member.fileId) ?? []
      entries.push({ index, state: member.state })
      held.set(member.fileId, entries)
    }
  }
  const out = new Map<string, FileKnowledge>()
  for (const [fileId, entries] of held) {
    const embedded = entries.filter((entry) => entry.state === 'embedded')
    const building = entries.find((entry) => entry.state === 'pending' && entry.index.status === 'indexing')
    const pending = entries.find((entry) => entry.state === 'pending')
    out.set(
      fileId,
      embedded.length > 0
        ? { kind: 'in', more: embedded.length - 1, title: embedded[0].index.title }
        : building
          ? { kind: 'joining', title: building.index.title }
          : pending
            ? { kind: 'waiting', title: pending.index.title }
            : { kind: 'no-text', title: entries[0].index.title },
    )
  }
  return out
}

/** Where a file is on its way: being taken in, being removed, or at rest. */
export type FileWay =
  | { kind: 'rest' }
  /** Being uploaded or read: a job runs on it. */
  | { kind: 'coming'; step: 'waiting' | 'uploading' | 'retrying' | 'reading' | 'finishing' }
  | { kind: 'upload-failed' }
  | { kind: 'leaving' }
  | { kind: 'leave-failed' }

export function fileWay(
  asset: Pick<FileAssetRecord, 'lifecycleStatus' | 'parsePending' | 'uploadError' | 'uploadPending' | 'uploadStatus'>,
): FileWay {
  if (asset.lifecycleStatus === 'deleting') return { kind: 'leaving' }
  if (asset.lifecycleStatus === 'delete_failed') return { kind: 'leave-failed' }
  // What the server says of the upload comes first; a file without a server
  // carries its own marks.
  switch (asset.uploadStatus) {
    case 'awaiting_upload':
      return { kind: 'coming', step: 'waiting' }
    case 'uploading':
      return { kind: 'coming', step: 'uploading' }
    case 'retrying':
      return { kind: 'coming', step: 'retrying' }
    case 'parsing':
      return { kind: 'coming', step: 'reading' }
    case 'finalizing':
      return { kind: 'coming', step: 'finishing' }
    case 'failed':
    case 'cancelled':
      return { kind: 'upload-failed' }
    default:
      break
  }
  if (asset.uploadPending) return { kind: 'coming', step: 'uploading' }
  if (asset.uploadError != null) return { kind: 'upload-failed' }
  if (asset.parsePending) return { kind: 'coming', step: 'reading' }
  return { kind: 'rest' }
}

/** One thing that goes on among the resources: a file on its way in or out,
 * or an index being built. */
export type ActivityEntry = {
  id: string
  kind: 'file' | 'index'
  /** Where it stands. */
  state:
    | 'waiting'
    | 'uploading'
    | 'retrying'
    | 'reading'
    | 'finishing'
    | 'leaving'
    | 'building'
    | 'paused'
    | 'upload-failed'
    | 'leave-failed'
  /** The file's name, or the index's. */
  title: string
}

/**
 * What goes on among the resources, for a person who is elsewhere in the
 * app: what is running, and what has stopped and waits. A build that pauses
 * has stopped: it goes on by itself or with a word, but not now.
 */
export type ResourceActivity = { running: ActivityEntry[]; stopped: ActivityEntry[] }

export function resourceActivity(
  state: Pick<ProjectState, 'fileAssetOrder' | 'fileAssets' | 'indexingJobs' | 'vectorIndexes'>,
): ResourceActivity {
  const running: ActivityEntry[] = []
  const stopped: ActivityEntry[] = []
  for (const fileId of state.fileAssetOrder) {
    const asset = state.fileAssets[fileId]
    if (!asset) continue
    const way = fileWay(asset)
    const entry = { id: asset.id, kind: 'file' as const, title: asset.fileName }
    if (way.kind === 'coming') running.push({ ...entry, state: way.step })
    else if (way.kind === 'leaving') running.push({ ...entry, state: 'leaving' })
    else if (way.kind === 'upload-failed') stopped.push({ ...entry, state: 'upload-failed' })
    else if (way.kind === 'leave-failed') stopped.push({ ...entry, state: 'leave-failed' })
  }
  for (const [indexId, job] of Object.entries(state.indexingJobs)) {
    const entry = { id: indexId, kind: 'index' as const, title: state.vectorIndexes[indexId]?.title ?? '' }
    if (job.status === 'paused_dependency' || job.status === 'paused_validation') stopped.push({ ...entry, state: 'paused' })
    else running.push({ ...entry, state: 'building' })
  }
  return { running, stopped }
}

/** The stages of a build in their order, as the card of an index shows them. */
export const BUILD_STAGES = ['prepare', 'context', 'embed', 'check', 'publish'] as const
export type BuildStage = (typeof BUILD_STAGES)[number]

/** The stage a phase of the server's job belongs to. A phase without a stage
 * of its own (`delta`, a name the server adds later, or none at all as in
 * a build without a server) has none: the card then shows no stages rather
 * than a guessed one. */
export function buildStage(phase: string | undefined): BuildStage | null {
  switch (phase) {
    case 'queued':
    case 'starting':
      return 'prepare'
    case 'contextualization':
      return 'context'
    case 'embedding':
    case 'embedding_wait':
      return 'embed'
    case 'validation':
      return 'check'
    case 'publication':
      return 'publish'
    default:
      return null
  }
}

/**
 * What an index says about itself on its card. What goes on comes first
 * (it leaves, it is built, a build has stopped), then what went wrong, then
 * how it stands with its files: none yet, none taken in yet, some missing,
 * or all of them in.
 */
export type IndexCondition =
  | { kind: 'leaving' }
  | { kind: 'leave-failed' }
  | { kind: 'paused' }
  | {
      /** Files the run has finished and files it works on. */
      done: number
      kind: 'building'
      stage: BuildStage | null
      total: number
      /** The place in the server's queue while the run waits for one. */
      waiting: number | null
    }
  | { kind: 'failed' }
  | { kind: 'empty' }
  | { kind: 'unbuilt' }
  | { count: number; kind: 'missing' }
  | { kind: 'stale' }
  | { kind: 'current' }

export function indexCondition(
  index: Pick<VectorIndexRecord, 'members' | 'status'>,
  job: Pick<IndexingJobLive, 'completedDocuments' | 'phase' | 'queuePosition' | 'status' | 'totalDocuments'> | null | undefined,
): IndexCondition {
  if (index.status === 'deleting') return { kind: 'leaving' }
  if (index.status === 'delete_failed') return { kind: 'leave-failed' }
  if (job?.status === 'paused_dependency' || job?.status === 'paused_validation') return { kind: 'paused' }
  if (index.status === 'indexing') {
    return {
      done: job?.completedDocuments ?? 0,
      kind: 'building',
      stage: buildStage(job?.phase),
      total: job?.totalDocuments ?? 0,
      waiting: job?.queuePosition ?? null,
    }
  }
  if (index.status === 'error') return { kind: 'failed' }
  if (index.members.length === 0) return { kind: 'empty' }
  const waiting = index.members.filter((member) => member.state === 'pending').length
  const taken = index.members.filter((member) => member.state === 'embedded').length
  if (waiting > 0) return taken === 0 ? { kind: 'unbuilt' } : { count: waiting, kind: 'missing' }
  return index.status === 'stale' ? { kind: 'stale' } : { kind: 'current' }
}

/** The collections the files of an index lie in, by their names, in the
 * order the files stand in the index, each once. */
export function indexSources(
  files: ReadonlyArray<Pick<FileAssetRecord, 'sectionId'>>,
  collectionTitle: (sectionId: string) => string,
): string[] {
  const seen = new Set<string>()
  const titles: string[] = []
  for (const file of files) {
    if (seen.has(file.sectionId)) continue
    seen.add(file.sectionId)
    titles.push(collectionTitle(file.sectionId))
  }
  return titles
}

/** What stands against taking a file out of an index, or goes on about it. */
export type MemberRemoval = { error?: string; status: 'blocked' | 'reconciling' | 'deleting' | 'delete_failed' }

/**
 * How a file stands in an index. What is being done about its removal comes
 * first, then what its own job on the server says (it waits for a place, it
 * has paused, it is at work in a phase), then whether the run has reached it,
 * and last what is stored: taken in, without text, or waiting.
 */
export type MemberCondition =
  | { kind: 'reconciling' }
  | { kind: 'detaching' }
  | { error: string | null; kind: 'remove-failed' }
  | { error: string | null; kind: 'remove-blocked' }
  | { kind: 'queued'; position: number | null }
  | { kind: 'paused'; validation: boolean }
  | {
      /** The batch the phase works on and how many it has; 0 where unknown. */
      batch: number
      batches: number
      kind: 'working'
      phase: 'cancelling' | 'context' | 'embedding' | 'embedding-wait' | 'checking' | 'publishing' | 'preparing'
    }
  | { kind: 'running' }
  | {
      kind: 'in'
      /** Sections the provider's content filter left without context. */
      withoutContext: number
    }
  | { kind: 'no-text' }
  | { kind: 'waiting' }

export function memberCondition({
  asset,
  contextOmitted = 0,
  inRun,
  job,
  live,
  removal,
  state,
}: {
  asset: Pick<FileAssetRecord, 'extractedText' | 'parsePending' | 'serverFileId' | 'uploadPending'>
  contextOmitted?: number
  /** The file is part of what the running build works on. */
  inRun: boolean
  /** What the file's own job on the server says. */
  job?: IndexingMemberLive
  /** What the run has confirmed for the file so far. */
  live?: 'embedded' | 'skipped'
  removal?: MemberRemoval
  state: VectorIndexMemberState
}): MemberCondition {
  if (removal?.status === 'reconciling') return { kind: 'reconciling' }
  if (removal?.status === 'deleting') return { kind: 'detaching' }
  if (removal?.status === 'delete_failed') return { error: removal.error ?? null, kind: 'remove-failed' }
  if (removal?.status === 'blocked') return { error: removal.error ?? null, kind: 'remove-blocked' }
  // A confirmed outcome wins over the job that led to it.
  if (!live && job) {
    if (job.status === 'queued') return { kind: 'queued', position: job.queuePosition ?? null }
    if (job.status === 'paused_dependency' || job.status === 'paused_validation') {
      return { kind: 'paused', validation: job.status === 'paused_validation' }
    }
    const batch = job.currentBatch ?? 0
    const batches = job.totalBatches ?? 0
    const known = batch > 0 && batches > 0
    const counted = (phase: 'context' | 'embedding') => ({
      batch: known ? batch : 0,
      batches: known ? batches : 0,
      kind: 'working' as const,
      phase,
    })
    const plain = (phase: 'cancelling' | 'embedding-wait' | 'checking' | 'publishing' | 'preparing') => ({
      batch: 0,
      batches: 0,
      kind: 'working' as const,
      phase,
    })
    if (job.status === 'cancelling') return plain('cancelling')
    switch (job.phase) {
      case 'contextualization':
        return counted('context')
      case 'embedding':
        return counted('embedding')
      case 'embedding_wait':
        return plain('embedding-wait')
      case 'validation':
        return plain('checking')
      case 'publication':
        return plain('publishing')
      default:
        return plain('preparing')
    }
  }
  const shown = memberCellState(state, inRun, live)
  if (shown === 'running') return { kind: 'running' }
  if (shown === 'embedded') return { kind: 'in', withoutContext: Math.max(0, contextOmitted) }
  return shown === 'skipped' || memberHasNoEmbeddableText(asset) ? { kind: 'no-text' } : { kind: 'waiting' }
}

/** The files of an index in the order its sheet lists them: first those
 * that are not taken in (they wait, are at work, or something stands
 * against them), then those that are; within each, the order of the index. */
export function unsettledFirst<T extends { condition: MemberCondition }>(members: readonly T[]): T[] {
  return [
    ...members.filter((member) => member.condition.kind !== 'in'),
    ...members.filter((member) => member.condition.kind === 'in'),
  ]
}

/** A place a file can be moved to: a collection, or a group in one. */
export type MoveTarget = {
  groupId: string | null
  key: string
  label: string
  sectionId: string
}

/**
 * Where a file can be moved: every collection of one's own and each of its
 * groups. The collection itself carries "without a group" only where it has
 * groups to tell it from.
 */
export function moveTargetsFor(
  collections: ReadonlyArray<{ id: string; title: string }>,
  groups: ReadonlyArray<{ id: string; sectionId: string; title: string }>,
  ungrouped: string,
): MoveTarget[] {
  return collections.flatMap((collection) => {
    const own = groups.filter((group) => group.sectionId === collection.id)
    return [
      {
        groupId: null,
        key: `${collection.id}:root`,
        label: own.length > 0 ? `${collection.title} · ${ungrouped}` : collection.title,
        sectionId: collection.id,
      },
      ...own.map((group) => ({
        groupId: group.id,
        key: `${collection.id}:${group.id}`,
        label: `${collection.title} · ${group.title}`,
        sectionId: collection.id,
      })),
    ]
  })
}

/**
 * What the column of places names in the list of files: where a file lies
 * beyond the level a person is on. Among all files and in a search, which
 * looks through all of them, the collection with its group; inside a
 * collection only the group; inside a group nothing, since every file there
 * lies in it.
 */
export type PlaceColumn = 'collection' | 'group' | null

export function placeColumn(
  level: { groupId?: string | null; kind: 'all' | 'collection' },
  searching: boolean,
): PlaceColumn {
  if (searching || level.kind === 'all') return 'collection'
  return level.groupId ? null : 'group'
}

/** An index files can be added to, with how many of them it does not hold. */
export type KnowledgeTarget = { id: string; missing: number; title: string }

/**
 * The indexes a person can add the given files to, in their order. An index
 * that is being deleted takes none and is left out; one that holds all of
 * the files stays in the list with nothing missing, so that the list says
 * where the files are.
 */
export function knowledgeTargets(
  indexes: ReadonlyArray<Pick<VectorIndexRecord, 'id' | 'members' | 'status' | 'title'>>,
  fileIds: readonly string[],
): KnowledgeTarget[] {
  return indexes
    .filter((index) => index.status !== 'deleting' && index.status !== 'delete_failed')
    .map((index) => {
      const held = new Set(index.members.map((member) => member.fileId))
      return { id: index.id, missing: fileIds.filter((id) => !held.has(id)).length, title: index.title }
    })
}

/**
 * How a collection on the server stands, in the states an index has too,
 * so that both say them with the same words; a collection nothing is being
 * done about rests.
 */
export type CollectionCondition =
  | Extract<IndexCondition, { kind: 'building' | 'failed' | 'leave-failed' | 'leaving' | 'paused' }>
  | { kind: 'rest' }

/**
 * Whether the foot of an index or of a collection has nothing to do next:
 * everything is taken in and up to date, or there is nothing to take in. A
 * press on its button then builds everything anew, which takes time and
 * costs embeddings, so the button stays quiet and says what it does.
 */
export function footAtRest(kind: IndexCondition['kind'] | CollectionCondition['kind']): boolean {
  return kind === 'current' || kind === 'empty' || kind === 'rest'
}

/**
 * The state of a collection on the server. Its deletion comes first, then
 * its job: one that failed, one that has paused, one that runs or waits for
 * its turn.
 */
export function collectionCondition({
  failed,
  job,
  leaveFailed,
  leaving,
}: {
  /** The last job of the collection ended with an error. */
  failed: boolean
  job: { completedDocuments: number; phase?: string; status: string; totalDocuments: number } | null
  leaveFailed: boolean
  leaving: boolean
}): CollectionCondition {
  if (leaving) return { kind: 'leaving' }
  if (leaveFailed) return { kind: 'leave-failed' }
  if (job?.status === 'paused_dependency' || job?.status === 'paused_validation') return { kind: 'paused' }
  if (job) {
    return { done: job.completedDocuments, kind: 'building', stage: buildStage(job.phase), total: job.totalDocuments, waiting: null }
  }
  return failed ? { kind: 'failed' } : { kind: 'rest' }
}

/**
 * Whether a job runs on a file for which its row draws a line: the file is
 * on its way in, or an index takes it in. What a row says first decides: a
 * file on its way out or without text an index could take draws none.
 */
export function fileAtWork(asset: FileAssetRecord, knowledge: FileKnowledge, way: FileWay): boolean {
  if (way.kind === 'coming') return true
  return way.kind === 'rest' && fileStatus(asset) !== 'failed' && knowledge.kind === 'joining'
}

/** What the page can offer to the knowledge of what a person uploaded. */
export type UploadOffer = {
  /** The files that are ready for the knowledge, in the order they came. */
  fileIds: string[]
  /** A file of the upload is still on its way: nothing is offered yet. */
  waiting: boolean
}

/**
 * The files of an upload that are ready for the knowledge: they have come
 * to rest, carry text an index can take in, and lie in no index. While a
 * file of the upload is still on its way none is offered, so that the
 * number a person reads is the whole of it.
 */
export function uploadOffer(
  uploaded: readonly string[],
  assets: Readonly<Record<string, FileAssetRecord | undefined>>,
  knowledge: ReadonlyMap<string, FileKnowledge>,
): UploadOffer {
  const ready: string[] = []
  for (const fileId of uploaded) {
    const asset = assets[fileId]
    if (!asset) continue
    const way = fileWay(asset)
    if (way.kind === 'coming') return { fileIds: [], waiting: true }
    if (way.kind === 'rest' && fileStatus(asset) !== 'failed' && !knowledge.has(fileId)) ready.push(fileId)
  }
  return { fileIds: ready, waiting: false }
}

/**
 * Whether files put into an index are taken in at once. They wait where the
 * index is at work, where it stands still for a reason a person has to see
 * first (a build that failed or has paused), and where its model is another
 * than the one it was built with on the server: taking them in would then
 * mean building the whole index, which a person decides.
 */
export function takesInAtOnce(
  index: Pick<VectorIndexRecord, 'model' | 'serverCollectionId' | 'serverCollectionModel' | 'status'>,
  job: Pick<IndexingJobLive, 'status'> | null | undefined,
): boolean {
  if (index.status !== 'ready' && index.status !== 'stale') return false
  if (job?.status === 'paused_dependency' || job?.status === 'paused_validation') return false
  return !index.serverCollectionId || index.serverCollectionModel === index.model
}
