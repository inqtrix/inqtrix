import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ServerDeletionOperation } from '@/api/inqtrixClient'
import type { FileAssetRecord } from '@/features/project/types'
import type {
  KnowledgeCollectionInfo,
  KnowledgeDocumentInfo,
} from '@/features/researchRuns/types'
import { useLocale } from '@/i18n/LocaleProvider'
import type { StructuralLoadPhase } from '@/motion/StructuralLoadBoundary'
import type { AutoResumePlan } from './indexingTypes'
import {
  ingestAssetsIntoKnowledgeCollection,
  listAllCollectionDocuments,
  type KnowledgeSyncOptions,
} from './knowledgeSync'
import { fill } from '@/i18n/fill'

export type ServerCollectionJobState = {
  completedDocuments: number
  currentBatch?: number
  currentDocumentTitle?: string
  error?: string
  jobId: string
  /** While paused: what the job waits for and its automatic-resume plan. */
  pauseErrorType?: string | null
  autoResume?: AutoResumePlan | null
  phase?: string
  status:
    | 'cancelling'
    | 'error'
    | 'paused_dependency'
    | 'paused_validation'
    | 'queued'
    | 'running'
  totalBatches?: number
  totalDocuments: number
}

export type ServerCollectionOptions = {
  assets: FileAssetRecord[]
  /** Project/principal/backend lifecycle fence. Cached documents from another
   * authenticated identity must never become a provisional warm snapshot. */
  cacheScopeKey: string
  collection: KnowledgeCollectionInfo
  deletionOperations: Readonly<Record<string, ServerDeletionOperation>>
  ensureAssetBodiesLoaded?: (assetIds: readonly string[]) => Promise<Map<string, string>>
  job: ServerCollectionJobState | null
  knowledgeSync: KnowledgeSyncOptions
  onCancelReindex: (jobId: string) => Promise<void>
  onCollectionDeleted: () => void
  onCollectionMutated: () => void
  onDeleteCollection: (collectionId: string) => Promise<void>
  onDeleteDocument: (documentId: string) => Promise<void>
  onRetryDeletion: (operationId: string) => Promise<void>
  onResumeReindex: (jobId: string) => Promise<void>
  onResumeRawReindex: (jobId: string) => Promise<void>
  onStartReindex: (collectionId: string) => Promise<void>
  refreshToken?: number
}

/** A collection on the server as its sheet shows it: what it holds, what is
 * being done about it, and what a person can do with it. */
export type ServerCollectionView = {
  /** The job that runs or has paused on the collection; one that failed is
   * no job any longer and says so in `jobError`. */
  activeJob: ServerCollectionJobState | null
  /** A person chooses files to add. */
  adding: boolean
  addAssets: (assetIds: string[]) => Promise<void>
  cancelReindex: () => Promise<void>
  /** The deletion of the collection that runs or has failed, if any. */
  collectionDeletion: ServerDeletionOperation | undefined
  collectionDeleteFailed: boolean
  collectionDeleting: boolean
  /** The deletion of a document that runs or has failed, by the document. */
  documentDeletions: ReadonlyMap<string, ServerDeletionOperation>
  documents: KnowledgeDocumentInfo[]
  /** The person may add and remove documents and rebuild the collection. */
  editable: boolean
  /** Why the last thing done with the collection failed, or why its
   * documents could not be read. */
  error: string | null
  jobError: string | null
  /** Whether the documents are there, being read, or could not be read. */
  loadPhase: StructuralLoadPhase
  /** The files of the library the collection holds already. */
  memberIds: ReadonlySet<string>
  /** A change of the collection is on its way to the server. */
  mutating: boolean
  /** The collection is the person's own. */
  owner: boolean
  paused: boolean
  removeCollection: () => Promise<void>
  removeDocument: (documentId: string) => Promise<void>
  resumeRawReindex: () => Promise<void>
  resumeReindex: () => Promise<void>
  retryDeletion: (operationId: string) => Promise<void>
  setAdding: (adding: boolean) => void
  startReindex: () => Promise<void>
}

type ServerCollectionDocumentCacheEntry = {
  documents?: KnowledgeDocumentInfo[]
  inFlight?: Promise<KnowledgeDocumentInfo[]>
}

// The weak connection object bounds lifetime; the nested lifecycle key fences
// project, authenticated principal and backend. Cookie-account switches can
// reuse transport options, so object identity alone is not an authorization
// boundary.
const serverCollectionDocumentCaches = new WeakMap<
  KnowledgeSyncOptions,
  Map<string, Map<string, ServerCollectionDocumentCacheEntry>>
>()

function serverCollectionCache(
  options: KnowledgeSyncOptions,
  scopeKey: string,
): Map<string, ServerCollectionDocumentCacheEntry> {
  const scopes = serverCollectionDocumentCaches.get(options)
    ?? new Map<string, Map<string, ServerCollectionDocumentCacheEntry>>()
  if (!serverCollectionDocumentCaches.has(options)) {
    serverCollectionDocumentCaches.set(options, scopes)
  }
  const current = scopes.get(scopeKey)
  if (current) return current
  const created = new Map<string, ServerCollectionDocumentCacheEntry>()
  scopes.set(scopeKey, created)
  return created
}

function cachedServerCollectionDocuments(
  collectionId: string,
  options: KnowledgeSyncOptions,
  scopeKey: string,
): KnowledgeDocumentInfo[] | undefined {
  return serverCollectionCache(options, scopeKey).get(collectionId)?.documents
}

export async function fetchServerCollectionDocuments(
  collectionId: string,
  options: KnowledgeSyncOptions,
  scopeKey: string,
): Promise<KnowledgeDocumentInfo[]> {
  const cache = serverCollectionCache(options, scopeKey)
  const entry = cache.get(collectionId) ?? {}
  if (entry.inFlight) return entry.inFlight

  const request = (async () => {
    const incoming = await listAllCollectionDocuments(collectionId, options)
    entry.documents = incoming
    return incoming
  })()
  entry.inFlight = request
  cache.set(collectionId, entry)
  const release = () => {
    if (entry.inFlight === request) delete entry.inFlight
  }
  void request.then(release, release)
  return request
}

/** Pointer/focus intent path shared with the selected collection's loader. */
export async function prefetchServerCollectionDocuments(
  collectionId: string,
  options: KnowledgeSyncOptions,
  scopeKey: string,
): Promise<void> {
  await fetchServerCollectionDocuments(collectionId, options, scopeKey)
}

/** The canonical state of a server collection, for the sheet that shows it.
 * Accepted shares stay server objects: the recipient never gets a synthetic
 * local VectorIndex that could drift from access, documents, or maintenance
 * state. */
export function useServerCollection({
  assets,
  cacheScopeKey,
  collection,
  deletionOperations,
  ensureAssetBodiesLoaded,
  job,
  knowledgeSync,
  onCancelReindex,
  onCollectionDeleted,
  onCollectionMutated,
  onDeleteCollection,
  onDeleteDocument,
  onRetryDeletion,
  onResumeReindex,
  onResumeRawReindex,
  onStartReindex,
  refreshToken = 0,
}: ServerCollectionOptions): ServerCollectionView {
  const { t } = useLocale()
  const initialDocuments = cachedServerCollectionDocuments(
    collection.id,
    knowledgeSync,
    cacheScopeKey,
  )
  const [documents, setDocuments] = useState<KnowledgeDocumentInfo[]>(initialDocuments ?? [])
  const [documentsIdentity, setDocumentsIdentity] = useState<string | null>(
    initialDocuments ? collection.id : null,
  )
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [errorIdentity, setErrorIdentity] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const [mutating, setMutating] = useState(false)
  const generationRef = useRef(0)
  const completedDeletionIdsRef = useRef(new Set<string>())
  const deletionList = useMemo(
    () => Object.values(deletionOperations).sort(
      (left, right) => right.created_at - left.created_at,
    ),
    [deletionOperations],
  )
  const collectionDeletion = deletionList.find(
    (operation) => operation.target_kind === 'knowledge_collection'
      && operation.target_id === collection.id,
  )
  const documentDeletions = useMemo(() => {
    const byDocument = new Map<string, ServerDeletionOperation>()
    for (const operation of deletionList) {
      if (
        operation.target_kind === 'knowledge_document'
        && !byDocument.has(operation.target_id)
      ) {
        byDocument.set(operation.target_id, operation)
      }
    }
    return byDocument
  }, [deletionList])
  const collectionDeleting = collectionDeletion?.status === 'queued'
    || collectionDeletion?.status === 'running'
  const collectionDeleteFailed = collectionDeletion?.status === 'delete_failed'

  const loadDocuments = useCallback(async () => {
    if (collectionDeleting) return
    const generation = ++generationRef.current
    setLoading(true)
    setError(null)
    setErrorIdentity(null)
    try {
      const incoming = await fetchServerCollectionDocuments(
        collection.id,
        knowledgeSync,
        cacheScopeKey,
      )
      if (generation !== generationRef.current) return
      setDocuments(incoming)
      setDocumentsIdentity(collection.id)
      setError(null)
      setErrorIdentity(null)
    } catch (cause) {
      if (generation !== generationRef.current) return
      setError(cause instanceof Error ? cause.message : String(cause))
      setErrorIdentity(collection.id)
    } finally {
      if (generation === generationRef.current) setLoading(false)
    }
  }, [cacheScopeKey, collection.id, collectionDeleting, knowledgeSync])

  useEffect(() => {
    void loadDocuments()
    return () => {
      generationRef.current += 1
    }
  }, [loadDocuments, refreshToken])

  useEffect(() => {
    if (documentsIdentity !== collection.id) return
    const cache = serverCollectionCache(knowledgeSync, cacheScopeKey)
    const entry = cache.get(collection.id) ?? {}
    entry.documents = documents
    cache.set(collection.id, entry)
  }, [cacheScopeKey, collection.id, documents, documentsIdentity, knowledgeSync])

  useEffect(() => {
    if (
      collectionDeletion?.status === 'deleted'
      && !completedDeletionIdsRef.current.has(collectionDeletion.operation_id)
    ) {
      completedDeletionIdsRef.current.add(collectionDeletion.operation_id)
      onCollectionDeleted()
      onCollectionMutated()
    }
    const deletedDocumentIds: string[] = []
    for (const [documentId, operation] of documentDeletions) {
      if (
        operation.status === 'deleted'
        && !completedDeletionIdsRef.current.has(operation.operation_id)
      ) {
        completedDeletionIdsRef.current.add(operation.operation_id)
        deletedDocumentIds.push(documentId)
      }
    }
    if (deletedDocumentIds.length > 0) {
      const deleted = new Set(deletedDocumentIds)
      setDocuments((current) => current.filter((item) => !deleted.has(item.id)))
      onCollectionMutated()
    }
  }, [collectionDeletion, documentDeletions, onCollectionDeleted, onCollectionMutated])

  const cachedCurrentDocuments = cachedServerCollectionDocuments(
    collection.id,
    knowledgeSync,
    cacheScopeKey,
  )
  const hasCurrentSnapshot = documentsIdentity === collection.id
    || cachedCurrentDocuments !== undefined
  const currentDocuments = documentsIdentity === collection.id
    ? documents
    : cachedCurrentDocuments ?? []
  const currentError = errorIdentity === null || errorIdentity === collection.id ? error : null
  const structuralPhase: StructuralLoadPhase = hasCurrentSnapshot
    ? loading ? 'refreshing' : currentDocuments.length === 0 ? 'empty' : 'ready'
    : currentError ? 'error' : 'pending'
  const owner = collection.access.mode === 'owner'
  const editable = owner
    || (collection.access.mode === 'shared' && collection.access.permission === 'edit')
  const memberIds = useMemo(() => new Set(
    currentDocuments
      .map((document) => document.metadata.fileId)
      .filter((value): value is string => typeof value === 'string'),
  ), [currentDocuments])
  const activeJob = job?.status === 'error' ? null : job
  const paused = activeJob?.status === 'paused_dependency'
    || activeJob?.status === 'paused_validation'

  const startReindex = async () => {
    setError(null)
    try {
      await onStartReindex(collection.id)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }

  const cancelReindex = async () => {
    if (!activeJob) return
    try {
      await onCancelReindex(activeJob.jobId)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }

  const resumeReindex = async () => {
    if (!activeJob || !paused) return
    setError(null)
    try {
      await onResumeReindex(activeJob.jobId)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }

  const resumeRawReindex = async () => {
    if (!activeJob || !paused) return
    setError(null)
    try {
      await onResumeRawReindex(activeJob.jobId)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }

  const addAssets = async (assetIds: string[]) => {
    if (!editable || mutating) return
    setMutating(true)
    setError(null)
    let ingestStarted = false
    try {
      const selected = assetIds
        .map((assetId) => assets.find((asset) => asset.id === assetId))
        .filter((asset): asset is FileAssetRecord => asset !== undefined)
      const bodies = ensureAssetBodiesLoaded
        ? await ensureAssetBodiesLoaded(selected.map((asset) => asset.id))
        : null
      const resolved = bodies
        ? selected.map((asset) => ({
            ...asset,
            extractedText: bodies.get(asset.id) ?? asset.extractedText,
          }))
        : selected
      ingestStarted = true
      const result = await ingestAssetsIntoKnowledgeCollection(
        collection.id,
        resolved,
        knowledgeSync,
      )
      setAdding(false)
      await loadDocuments()
      onCollectionMutated()
      if (result.skippedFiles.length > 0) {
        setError(fill(t.vectorIndex.serverSkippedDocuments, { names: result.skippedFiles.join(', ') }))
      }
    } catch (cause) {
      // Ingest is intentionally per document. If a later document fails, the
      // earlier writes are already authoritative; refresh instead of leaving
      // the panel looking as if the whole batch rolled back.
      if (ingestStarted) {
        await loadDocuments()
        onCollectionMutated()
      }
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setMutating(false)
    }
  }

  const removeDocument = async (documentId: string) => {
    if (!editable || mutating || collectionDeleting) return
    setMutating(true)
    try {
      await onDeleteDocument(documentId)
      setError(null)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setMutating(false)
    }
  }

  const removeCollection = async () => {
    if (!owner || mutating || collectionDeleting) return
    setMutating(true)
    try {
      await onDeleteCollection(collection.id)
      setError(null)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    } finally {
      setMutating(false)
    }
  }

  const retryDeletion = async (operationId: string) => {
    setError(null)
    try {
      await onRetryDeletion(operationId)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : String(cause))
    }
  }

  return {
    activeJob: activeJob ?? null,
    adding,
    addAssets,
    cancelReindex,
    collectionDeletion,
    collectionDeleteFailed,
    collectionDeleting,
    documentDeletions,
    documents: currentDocuments,
    editable,
    error: currentError,
    jobError: job?.error ?? null,
    loadPhase: structuralPhase,
    memberIds,
    mutating,
    owner,
    paused,
    removeCollection,
    removeDocument,
    resumeRawReindex,
    resumeReindex,
    retryDeletion,
    setAdding,
    startReindex,
  }
}
