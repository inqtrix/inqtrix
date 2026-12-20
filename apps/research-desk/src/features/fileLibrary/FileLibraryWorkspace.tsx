import { useCallback, useEffect, useId, useMemo, useRef, useState, type Dispatch } from 'react'
import { Folder, FolderInput, Layers, LayoutGrid, List, Trash2, Upload } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { PageHead, PageHeadActions, PageSearch, PageTitle } from '@/components/ui/page-head'
import { Segmented } from '@/components/ui/segmented'
import { SelectionBar, SelectionBarAction } from '@/components/ui/selection-bar'
import { Sheet, SheetBeside, SheetLayout } from '@/components/ui/sheet'
import { downloadMarkdownBlockBlob } from '@/components/markdown/markdownBlockExport'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { cn } from '@/lib/utils'
import { Dropzone } from '@/features/files/Dropzone'
import {
  fileGroupMentionLabels,
  projectFileAssets,
  projectFileGroups,
  projectFileLibrarySections,
  projectStorageTotalBytes,
  projectVectorIndexes,
  vectorIndexById,
  vectorIndexMembersResolved,
} from '@/features/project/selectors'
import type { EmbedModelDescriptor, FileAssetRecord, IndexingJobLive, ProjectState } from '@/features/project/types'
import type { KnowledgeCollectionInfo } from '@/features/researchRuns/types'
import { createDefaultFileParser } from '@/features/files/parsing'
import {
  createFileAssetPlaceholders,
  createFileUploadRegistry,
  runFileIngestPipeline,
  serverUploadFailureMessage,
  type FileUploadRegistry,
  type ServerFileUpload,
  type UploadBinding,
  uploadBindingForRecord,
} from '@/features/files/ingest'
import { temporaryFileSectionId } from '@/features/files/sections'
import type { ResearchDeskAction } from '../researchDesk/state'
import {
  ingestNewVectorIndexMembers,
  createVectorIndexCollectionOnServer,
  isAbortError,
  KnowledgeReindexPartialError,
  listCollectionDocuments,
  type IngestProgress,
  type KnowledgeReindexResult,
  type KnowledgeSyncOptions,
  type MemberFailed,
  type MemberJobProgress,
  type MemberProgress,
  type MemberStart,
  type PausedMemberJob,
} from './knowledgeSync'
import { useIndexingJobApi } from './useIndexingJobApi'
import { useAssetDeletionApi } from './useAssetDeletionApi'
import { useCollectionContextOmissions } from './useCollectionContextOmissions'
import { resolveVectorIndexDeletionRoute } from './vectorIndexDeletion'
import { KnowledgePane, type KnowledgeIndexEntry } from './KnowledgePane'
import {
  prefetchServerCollectionDocuments,
  type ServerCollectionJobState,
} from './useServerCollection'
import { ServerCollectionSheet } from './CollectionSheet'
import { useEmbeddingQuota } from '@/features/quota/useEmbeddingQuota'
import { knowledgeUnavailableLabel, knowledgeUnavailableSays } from './indexParts'
import { IndexCreate, type NewIndex } from './IndexCreate'
import { IndexSheet, type IndexMemberEntry } from './IndexSheet'
import { FileSheet, FileWindow } from './FileSheet'
import {
  documentJobsView,
  indexesWithListablePendingMembers,
  listedMembersView,
} from './indexingTypes'
import {
  cancelIndexingJob,
  hasHttpStatus,
  resolveKnowledgeDocumentBySource,
  type ClientOptions,
} from '@/api/inqtrixClient'
import { FilesPane, type FilesPaneAsks, type LevelEntry } from './FilesPane'
import { UploadRefusal } from './UploadRefusal'
import { splitByUploadLimit, type RefusedUpload } from './uploadLimit'
import {
  indexBackedCollectionIds,
  indexVectorCount,
  isMemberInRun,
  railVisibleServerCollections,
  rangeBetween,
} from './helpers'
import { KnowledgeTargetItems } from './KnowledgeTargets'
import {
  fileWay,
  indexCondition,
  indexSources,
  knowledgeByFile,
  knowledgeTargets,
  memberCondition,
  moveTargetsFor,
  takesInAtOnce,
  uploadOffer,
  type FileKnowledge,
  type MoveTarget,
} from './resourcesModel'
import { UploadHint } from './UploadHint'
import { keepUploadsAwaitingOffer, uploadsAwaitingOffer } from './uploadsAwaiting'
import { takePlaceRequest, usePlaceRequest } from '@/features/researchDesk/placeRequest'
import { useFileOriginal } from './useFileOriginal'
import type { ActiveTarget, SortMode, ViewMode } from './constants'
import { carriedErrorText, readerError, readerTexts } from '@/api/requestErrorText'
import { fill } from '@/i18n/fill'

const parser = createDefaultFileParser()

/** Abort handles for client-driven index runs, keyed by index id. Module
 * scope, NOT component state: a run deliberately outlives this view (its
 * dispatches land in the project state), so a view switch must not lose the
 * only handle that can stop it — otherwise "Abbrechen" would silently do
 * nothing while documents keep embedding. */
const indexRunControllers = new Map<string, AbortController>()

/** The width of a file's sheet in rem until a person pulls its edge: wider
 * than a sheet of fields, for the page it shows. */
const FILE_SHEET_REM = 34
const NOT_IN_KNOWLEDGE: FileKnowledge = { kind: 'none' }
const NO_FILES: readonly string[] = []

type UploadTarget = { groupId: string | null; indexId?: string; sectionId: string }

type IndexMemberRemovalFeedback = {
  error?: string
  status: 'blocked' | 'reconciling' | 'delete_failed'
}

function indexMemberRemovalKey(indexId: string, fileId: string): string {
  return `${indexId}\u0000${fileId}`
}

function assetSourceId(fileId: string): string {
  return fileId.startsWith('asset:') ? fileId : `asset:${fileId}`
}

export function FileLibraryWorkspace({
  dispatch,
  assetDeletionApiOptions,
  deletionRefreshToken = 0,
  deletionScopeKey,
  embedModels,
  ensureAssetBodiesLoaded,
  ensureUploadTarget,
  fileApiOptions,
  knowledgeSync,
  knowledgeUnavailableReason = null,
  onAssetsIngested,
  onRefreshServerCollections,
  onShareServerCollection,
  onVectorIndexServerDeleted,
  openOn = 'files',
  serverCollections = [],
  serverCollectionsLoaded = false,
  serverCollectionsRefreshToken = 0,
  contextualRetrievalEnabled = null,
  serverFeatureLabels = null,
  serverFileUpload,
  serverParserAvailable = false,
  retryServerUpload,
  uploadLimitBytes,
  uploadRegistry,
  state,
}: {
  dispatch: Dispatch<ResearchDeskAction>
  /** Server transport for persisted assets, groups and sections. Local-only
   * rows continue to use reducer-owned deletion when this is absent. */
  assetDeletionApiOptions: ClientOptions | null
  /** Stable project/principal/backend identity used to fence late deletion
   * responses after a workspace or authenticated-user switch. */
  deletionScopeKey: string
  /** Invalidations from another tab/user refresh the retained operation feed. */
  deletionRefreshToken?: number
  /** Active embedding catalog: server-provided when the knowledge engine
   * is enabled, the EMBED_MODELS fallback in demo/offline modes. */
  embedModels: readonly EmbedModelDescriptor[]
  /** Loads asset bodies on demand before a first-build reindex reads them
   * (load-on-use). Absent in demo/offline — bodies are always local then. */
  ensureAssetBodiesLoaded?: (assetIds: readonly string[]) => Promise<Map<string, string>>
  /** Persists the upload target (section + group) to the server BEFORE the
   * first byte moves, so each file's upload can carry its section binding
   * (the server rejects bindings into unknown sections). Resolves false when
   * the target could not be persisted; the upload remains visibly failed and
   * retryable instead of being stored under a different target. Absent =
   * persistence off (demo/offline or sync disabled). */
  ensureUploadTarget?: (sectionId: string, groupId: string | null) => Promise<boolean>
  /** Server options for the file preview (asset body + original download),
   * gated on the FILES/persistence tier (not knowledge); `null` in demo/offline.
   * The viewer additionally probes the current principal's live file access
   * before exposing original-binary controls. */
  fileApiOptions: ClientOptions | null
  /** Connection facts for real server-side embedding runs; `null` keeps
   * the client-side simulation (demo) unless `knowledgeUnavailableReason`
   * names why this deployment cannot build. */
  knowledgeSync: KnowledgeSyncOptions | null
  /** The server's reason when this deployment has no knowledge base
   * (`operator_disabled`, `store_unreachable`): indexes are read-only and
   * nothing is simulated. `null` in demo mode and whenever knowledge works. */
  knowledgeUnavailableReason?: string | null
  /** Kicks off the non-blocking background server (MarkItDown) parse for
   * just-ingested assets, upgrading the instant client parse. No-op without
   * a server parser. */
  onAssetsIngested?: (assets: FileAssetRecord[]) => void
  /** Refreshes the authoritative collection list after a document, job, or
   * lifecycle mutation. */
  onRefreshServerCollections?: () => Promise<void>
  onShareServerCollection?: (collection: KnowledgeCollectionInfo) => void
  /** Confirms that the durable aggregate already removed this server record,
   * so project autosave does not send a duplicate DELETE after local cleanup. */
  onVectorIndexServerDeleted?: (indexId: string) => void
  /** The part of the page that shows first: the files, or the knowledge. */
  openOn?: 'files' | 'knowledge'
  serverCollections?: KnowledgeCollectionInfo[]
  serverCollectionsLoaded?: boolean
  serverCollectionsRefreshToken?: number
  /** Whether this server actually enriches chunks with retrieval context. */
  contextualRetrievalEnabled?: boolean | null
  /** Labels of active server features for the visible mode indicator;
   * `null` hides the line (demo or no server connected). */
  serverFeatureLabels?: string[] | null
  /** Uploads the ORIGINAL file to the server file store when the
   * backend advertises `features.files`; absent = local-only mode. */
  serverFileUpload?: ServerFileUpload
  /** The size the server takes at most for one file
   * (`capabilities.files.max_file_bytes`); a larger file never starts on
   * its way. Absent: no limit is known. */
  uploadLimitBytes?: number
  /** Whether a background server (MarkItDown) parse will deliver text for
   * uploaded files — decides who clears the per-row "Parsing…" badge (the
   * server-parse lifecycle, or the client parse itself). */
  serverParserAvailable?: boolean
  /** Resume a durable server operation that already owns its bytes. */
  retryServerUpload?: (assetId: string) => Promise<void>
  /** Shared browser File handles. The durable lifecycle stays server-owned;
   * this only preserves explicit same-session retry across desk navigation. */
  uploadRegistry?: FileUploadRegistry
  state: ProjectState
}) {
  const { locale, t } = useLocale()
  const embeddingQuota = useEmbeddingQuota()
  // A real deployment without a knowledge base: indexes stay readable, while
  // every action that creates, fills or builds one is blocked with the reason
  // in view, so the demo simulator never runs there.
  const indexesReadOnly = knowledgeUnavailableReason !== null
  const [active, setActive] = useState<ActiveTarget>({ kind: 'all' })
  const [query, setQuery] = useState('')
  const [sort, setSort] = useState<SortMode>('recent')
  const [view, setView] = useState<ViewMode>('list')
  const [pickerIndexId, setPickerIndexId] = useState<string | null>(null)
  // The sheet in which an index is created is open, and the files a person
  // brought to it from the list of files.
  const [creating, setCreating] = useState(false)
  const [createPreset, setCreatePreset] = useState<readonly string[]>([])
  // The files a person uploaded into the library and has not been asked
  // about yet: once they are ready, the page offers them to the knowledge.
  // They are kept beyond the life of this page (uploadsAwaiting.ts); what
  // stands here follows what is kept, for the scope the page shows.
  const [uploadedIn, setUploadedIn] = useState(() => ({
    fileIds: uploadsAwaitingOffer(deletionScopeKey),
    scope: deletionScopeKey,
  }))
  const uploaded = uploadedIn.scope === deletionScopeKey ? uploadedIn.fileIds : uploadsAwaitingOffer(deletionScopeKey)
  const setUploaded = useCallback((next: (current: readonly string[]) => readonly string[]) => {
    const scope = deletionScopeRef.current
    const fileIds = next(uploadsAwaitingOffer(scope))
    keepUploadsAwaitingOffer(scope, fileIds)
    setUploadedIn({ fileIds, scope })
  }, [])
  const [previewAssetId, setPreviewAssetId] = useState<string | null>(null)
  // The open file as large as the screen allows, and whether saving its
  // original has failed.
  const [largeOpen, setLargeOpen] = useState(false)
  const [downloadFailed, setDownloadFailed] = useState(false)
  const paneAsks = useRef<FilesPaneAsks>(null)
  const fileTitleId = useId()
  const indexTitleId = useId()
  // Files a person chose or dropped where all files show: they wait for the
  // answer where they should go. The count outlives the question, for the
  // title of the dialog while it fades.
  const [placing, setPlacing] = useState<File[] | null>(null)
  const [refusedUpload, setRefusedUpload] = useState<RefusedUpload | null>(null)
  const placingCount = useRef(0)
  if (placing) placingCount.current = placing.length
  const [serverJobs, setServerJobs] = useState<Record<string, ServerCollectionJobState>>({})
  const [reindexRecoveryPending, setReindexRecoveryPending] = useState<
    Record<string, 'raw' | 'resume'>
  >({})
  const reindexRecoveryInFlightRef = useRef(new Set<string>())
  // Why an index action (delete) could not be carried out — shown on the index
  // panel so a server refusal is never silent.
  const [indexActionError, setIndexActionError] = useState<{
    indexId: string
    message: string
    operationId?: string
  } | null>(null)
  const [indexMemberRemovalFeedback, setIndexMemberRemovalFeedback] = useState<
    Readonly<Record<string, IndexMemberRemovalFeedback>>
  >({})
  const indexMemberRemovalInFlightRef = useRef(new Set<string>())
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const targetRef = useRef<UploadTarget | null>(null)
  const resumeUploadAssetIdRef = useRef<string | null>(null)
  const uploadNeedsBytesRef = useRef(new Set<string>())
  const selectNewestIndex = useRef(false)
  const buildNewestIndex = useRef(false)
  // The index that takes in the files just put into it.
  const takeInIndex = useRef<string | null>(null)
  // Live state for the async ingest pipeline (its closures outlive renders).
  const stateRef = useRef(state)
  stateRef.current = state
  const deletionScopeRef = useRef(deletionScopeKey)
  deletionScopeRef.current = deletionScopeKey
  const deletionApi = useAssetDeletionApi({
    assets: state.fileAssets,
    dispatch,
    groups: state.fileGroups,
    knowledgeOptions: knowledgeSync,
    options: assetDeletionApiOptions,
    refreshToken: deletionRefreshToken,
    scopeKey: deletionScopeKey,
    sections: state.fileLibrarySections,
  })
  // Retry source for failed uploads: the File object cannot live in
  // ProjectState (not serializable), so the root shares it across desks for
  // this browser session. Reload recovery asks the user to reselect the file.
  const localUploadRegistryRef = useRef<FileUploadRegistry | null>(null)
  if (localUploadRegistryRef.current === null) {
    localUploadRegistryRef.current = createFileUploadRegistry()
  }
  const activeUploadRegistry = uploadRegistry ?? localUploadRegistryRef.current
  // Multi-select (library views): "mode = at least one selected", plus an
  // explicit arm via the "Auswählen" button (touch/discoverability entry).
  // The anchor drives shift-click ranges over the visual order.
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(() => new Set())
  // The part "Knowledge" was chosen, and the selection's bar asks whether
  // to delete what is checked.
  const [wantsKnowledge, setWantsKnowledge] = useState(openOn === 'knowledge')
  const [askDeleteSelection, setAskDeleteSelection] = useState(false)
  const [deletingIndexIds, setDeletingIndexIds] = useState<ReadonlySet<string>>(() => new Set())
  const completedIndexDeletionIdsRef = useRef(new Set<string>())
  const completedKnowledgeDeletionIdsRef = useRef(new Set<string>())
  const selectionAnchorRef = useRef<string | null>(null)

  useEffect(() => {
    setDeletingIndexIds(new Set())
    setIndexMemberRemovalFeedback({})
    indexMemberRemovalInFlightRef.current.clear()
    completedIndexDeletionIdsRef.current.clear()
    completedKnowledgeDeletionIdsRef.current.clear()
  }, [deletionScopeKey])

  // After a reload the job list remembers a finished document job only an
  // hour and at most ten per collection, while the index stored its members
  // as pending during the run. The collection's document list keeps what was
  // embedded: each server-backed index with pending members reads it once per
  // sign-in and workspace. A failed listing leaves the members as they are.
  const listedIndexIdsRef = useRef(new Set<string>())
  const listingScope = `${knowledgeSync?.apiKey ?? ''}|${knowledgeSync?.workspaceId ?? ''}`
  useEffect(() => {
    listedIndexIdsRef.current = new Set()
  }, [listingScope])
  useEffect(() => {
    if (!knowledgeSync) return
    const listed = listedIndexIdsRef.current
    for (const index of indexesWithListablePendingMembers(state.vectorIndexes, listed)) {
      listed.add(index.id)
      const collectionId = index.serverCollectionId as string
      listCollectionDocuments(collectionId, knowledgeSync).then(
        (documents) => {
          const current = stateRef.current.vectorIndexes[index.id]
          if (listedIndexIdsRef.current !== listed || current?.serverCollectionId !== collectionId) return
          const { embeddedFileIds, serverDocumentIds } = listedMembersView(current.members, documents)
          if (embeddedFileIds.length === 0) return
          dispatch({
            embeddedFileIds,
            failureMessage: null,
            indexId: index.id,
            serverDocumentIds,
            type: 'reconcileVectorIndexDocumentJobs',
          })
        },
        (error: unknown) => {
          // Not retried on every state change: opening the view again reads it.
          console.warn('Inqtrix: reading the documents of a knowledge collection failed.', error)
        },
      )
    }
  }, [dispatch, knowledgeSync, state.vectorIndexes])

  useEffect(() => {
    const allOperations = Object.values(deletionApi.operations)
    const operations = allOperations.filter(
      (operation) => operation.target_kind === 'vector_index',
    )
    const activeIds = new Set(
      operations
        .filter((operation) => operation.status === 'queued' || operation.status === 'running')
        .map((operation) => operation.target_id),
    )
    if (!assetDeletionApiOptions) {
      const activeCollectionIds = new Set(
        allOperations
          .filter((operation) => (
            operation.target_kind === 'knowledge_collection'
            && (operation.status === 'queued' || operation.status === 'running')
          ))
          .map((operation) => operation.target_id),
      )
      for (const index of Object.values(state.vectorIndexes)) {
        if (
          index.serverCollectionId
          && activeCollectionIds.has(index.serverCollectionId)
        ) {
          activeIds.add(index.id)
        }
      }
    }
    setDeletingIndexIds(activeIds)
    for (const operation of operations) {
      if (operation.status === 'deleted') {
        if (!completedIndexDeletionIdsRef.current.has(operation.operation_id)) {
          completedIndexDeletionIdsRef.current.add(operation.operation_id)
          onVectorIndexServerDeleted?.(operation.target_id)
          dispatch({ indexId: operation.target_id, type: 'deleteVectorIndex' })
          void onRefreshServerCollections?.()
        }
      } else if (operation.status === 'delete_failed') {
        setIndexActionError({
          indexId: operation.target_id,
          message: carriedErrorText(operation.error, t.common.deleteFailed)
            ?? t.common.deleteFailed,
          operationId: operation.operation_id,
        })
      }
    }
  }, [
    deletionApi.operations,
    assetDeletionApiOptions,
    dispatch,
    onRefreshServerCollections,
    onVectorIndexServerDeleted,
    state.vectorIndexes,
    t.common.deleteFailed,
  ])

  useEffect(() => {
    for (const operation of Object.values(deletionApi.operations)) {
      if (
        operation.status !== 'deleted'
        || completedKnowledgeDeletionIdsRef.current.has(operation.operation_id)
        || (
          operation.target_kind !== 'knowledge_collection'
          && operation.target_kind !== 'knowledge_document'
        )
      ) continue
      completedKnowledgeDeletionIdsRef.current.add(operation.operation_id)
      if (
        operation.target_kind === 'knowledge_collection'
        && !assetDeletionApiOptions
      ) {
        for (const index of Object.values(stateRef.current.vectorIndexes)) {
          if (index.serverCollectionId !== operation.target_id) continue
          onVectorIndexServerDeleted?.(index.id)
          dispatch({ indexId: index.id, type: 'deleteVectorIndex' })
        }
      } else if (operation.target_kind === 'knowledge_document') {
        for (const index of Object.values(stateRef.current.vectorIndexes)) {
          for (const member of index.members) {
            if (member.serverDocumentId === operation.target_id) {
              dispatch({
                fileId: member.fileId,
                indexId: index.id,
                type: 'removeDocFromVectorIndex',
              })
            }
          }
        }
      }
      void onRefreshServerCollections?.()
    }
    if (!assetDeletionApiOptions) {
      for (const operation of Object.values(deletionApi.operations)) {
        if (
          operation.target_kind !== 'knowledge_collection'
          || operation.status !== 'delete_failed'
        ) continue
        for (const index of Object.values(stateRef.current.vectorIndexes)) {
          if (index.serverCollectionId !== operation.target_id) continue
          setIndexActionError({
            indexId: index.id,
            message: carriedErrorText(operation.error, t.common.deleteFailed)
            ?? t.common.deleteFailed,
            operationId: operation.operation_id,
          })
        }
      }
    }
  }, [
    assetDeletionApiOptions,
    deletionApi.operations,
    dispatch,
    onRefreshServerCollections,
    onVectorIndexServerDeleted,
    t.common.deleteFailed,
  ])

  const knowledgeDocumentDeletionById = useMemo(() => {
    const operations = Object.values(deletionApi.operations)
      .filter((operation) => operation.target_kind === 'knowledge_document')
      .sort((left, right) => right.created_at - left.created_at)
    const byDocument = new Map<string, (typeof operations)[number]>()
    for (const operation of operations) {
      if (!byDocument.has(operation.target_id)) {
        byDocument.set(operation.target_id, operation)
      }
    }
    return byDocument
  }, [deletionApi.operations])

  const indexRemovalFor = (
    indexId: string,
    fileId: string,
    serverDocumentId?: string,
  ) => {
    const operation = serverDocumentId
      ? knowledgeDocumentDeletionById.get(serverDocumentId)
      : undefined
    if (operation && operation.status !== 'deleted') {
      return {
        error: carriedErrorText(operation.error, readerTexts().common.deleteFailed) ?? undefined,
        status: operation.status === 'delete_failed'
          ? 'delete_failed' as const
          : 'deleting' as const,
      }
    }
    return indexMemberRemovalFeedback[indexMemberRemovalKey(indexId, fileId)]
  }

  // Base projections are memoised on the raw state slices they read (not on
  // `state`, whose identity changes on every reducer dispatch): the selectors
  // rebuild fresh arrays each call, so without this every unrelated tick (e.g.
  // an event of a run) would re-run the whole derivation chain below.
  const sections = useMemo(() => projectFileLibrarySections(state), [state.fileLibrarySections, state.fileLibrarySectionOrder])
  const groups = useMemo(() => projectFileGroups(state), [state.fileGroups, state.fileGroupOrder])
  const groupMentions = useMemo(() => fileGroupMentionLabels(state), [state.fileGroups, state.fileGroupOrder])
  const assets = useMemo(() => projectFileAssets(state), [state.fileAssets, state.fileAssetOrder])
  const temporarySectionId = useMemo(() => temporaryFileSectionId(sections), [sections])
  const indexes = useMemo(() => projectVectorIndexes(state), [state.vectorIndexes, state.vectorIndexOrder])
  const storageTotalBytes = useMemo(() => projectStorageTotalBytes(state), [state.fileAssets, state.fileAssetOrder])

  const assetsInSection = (sectionId: string) => assets.filter((asset) => asset.sectionId === sectionId)
  const customCollections = useMemo(() => sections.filter((section) => section.kind === 'custom'), [sections])
  const railCollections = useMemo(
    () => sections.filter((section) => section.kind === 'custom' || assets.some((asset) => asset.sectionId === section.id)),
    [sections, assets],
  )

  // Reset selection if the active collection/index was deleted.
  useEffect(() => {
    if (active.kind === 'collection' && !sections.some((section) => section.id === active.sectionId)) setActive({ kind: 'all' })
    else if (active.kind === 'collection' && active.groupId && !groups.some((group) => group.id === active.groupId)) {
      setActive({ kind: 'collection', sectionId: active.sectionId })
    }
    if (active.kind === 'index' && !indexes.some((index) => index.id === active.indexId)) {
      setActive({ kind: 'all' })
      setPickerIndexId(null)
    }
    if (active.kind === 'server-collection') {
      // A collection that became an index's storage while it was open is no
      // longer a thing of its own — follow it to the index that now owns it
      // rather than leaving the user on a view the rail no longer offers.
      const owningIndex = active.fromIndexId
        ? null
        : indexes.find((index) => index.serverCollectionId === active.collectionId)
      if (owningIndex) {
        setActive({ indexId: owningIndex.id, kind: 'index' })
      } else if (
        serverCollectionsLoaded
        && !serverCollections.some((collection) => collection.id === active.collectionId)
      ) {
        setActive({ kind: 'all' })
      }
    }
  }, [active, groups, indexes, sections, serverCollections, serverCollectionsLoaded])

  // A created index opens in its sheet and, where it was asked for, is built
  // at once: this render knows the index, so the build can start from it.
  useEffect(() => {
    if (selectNewestIndex.current && indexes.length > 0) {
      selectNewestIndex.current = false
      setActive({ indexId: indexes[0].id, kind: 'index' })
      if (buildNewestIndex.current) {
        buildNewestIndex.current = false
        triggerReindex(indexes[0].id)
      }
    }
  }, [indexes.length])

  // Files put into an index are taken in at once: this render knows them as
  // files of the index, so the run can start from them.
  useEffect(() => {
    const indexId = takeInIndex.current
    if (!indexId) return
    takeInIndex.current = null
    triggerReindex(indexId)
  }, [state.vectorIndexes])

  const sectionTitle = (sectionId: string) => sections.find((section) => section.id === sectionId)?.title ?? ''
  const groupTitle = (groupId: string | null) => (groupId ? groups.find((group) => group.id === groupId)?.title ?? null : null)

  const moveTargets: MoveTarget[] = useMemo(
    () => moveTargetsFor(customCollections, groups, t.fileLibrary.ungrouped),
    [customCollections, groups, t.fileLibrary.ungrouped],
  )

  // Where files go that a person chooses or drops: into the collection or
  // group that is open. All files together are no place of their own: with
  // one place to put them they go there, with several the page asks, and
  // without a collection of one's own they lie where files from sessions do.
  const hereTarget: UploadTarget | null = active.kind === 'collection'
    ? { groupId: active.groupId ?? null, sectionId: active.sectionId }
    : moveTargets.length === 0
      ? { groupId: null, sectionId: temporarySectionId }
      : moveTargets.length === 1
        ? { groupId: moveTargets[0].groupId, sectionId: moveTargets[0].sectionId }
        : null
  const hereTitle = active.kind === 'collection'
    ? [sectionTitle(active.sectionId), groupTitle(active.groupId ?? null)].filter(Boolean).join(' / ')
    : hereTarget && moveTargets.length === 1 ? sectionTitle(hereTarget.sectionId) : ''
  const dropLabel = hereTitle
    ? fill(t.resources.dropInto, { place: hereTitle })
    : hereTarget ? t.fileLibrary.dropFiles : t.resources.dropChoose

  const sortAssets = (list: FileAssetRecord[]): FileAssetRecord[] => {
    if (sort === 'recent') return list
    const sorted = [...list]
    if (sort === 'name') sorted.sort((a, b) => a.label.localeCompare(b.label, locale))
    else if (sort === 'size') sorted.sort((a, b) => b.sizeBytes - a.sizeBytes)
    else if (sort === 'pages') sorted.sort((a, b) => (b.pageCount ?? 0) - (a.pageCount ?? 0))
    return sorted
  }

  const q = query.trim().toLowerCase()
  const matchesQuery = (asset: FileAssetRecord) =>
    !q || `${asset.label} ${asset.fileName} ${sectionTitle(asset.sectionId)} ${groupTitle(asset.groupId) ?? ''}`.toLowerCase().includes(q)
  const breadcrumbFor = (asset: FileAssetRecord) => [sectionTitle(asset.sectionId), groupTitle(asset.groupId)].filter(Boolean).join(' / ')

  // The files of the level a person is on, as one list: all files, those
  // of a collection, or those of one of its groups. A search looks through
  // every file, whatever the level.
  const levelFiles: FileAssetRecord[] = useMemo(() => {
    if (active.kind === 'index' || active.kind === 'server-collection') return []
    const pool = assets.filter(matchesQuery)
    if (q || active.kind === 'all') return sortAssets(pool)
    const groupId = active.groupId ?? null
    return sortAssets(pool.filter((asset) => (
      asset.sectionId === active.sectionId && (groupId === null || asset.groupId === groupId)
    )))
  }, [active, assets, groups, sections, q, sort, locale])

  const activeIndex = useMemo(
    () => (active.kind === 'index' ? vectorIndexById(state, active.indexId) : null),
    [active, state.vectorIndexes],
  )
  const activeServerCollection = useMemo(
    () => active.kind === 'server-collection'
      ? serverCollections.find((collection) => collection.id === active.collectionId) ?? null
      : null,
    [active, serverCollections],
  )
  const allIndexMembers = useMemo(
    () => (activeIndex ? vectorIndexMembersResolved(state, activeIndex.id) : []),
    [activeIndex, state.vectorIndexes, state.fileAssets],
  )
  const activeIndexJob = activeIndex ? state.indexingJobs[activeIndex.id] : null
  // The per-file "Index this file" action only makes sense when the click can
  // actually run the INCREMENTAL path (existing collection, same model). On a
  // first build or a model change a single file forces a full rebuild — so the
  // per-row action is hidden there and the top button (which honestly says it
  // touches the whole index) takes over.
  const activeIndexCanIncrementalIndex =
    !!activeIndex
    && !indexesReadOnly
    && Boolean(activeIndex.serverCollectionId)
    && activeIndex.serverCollectionModel === activeIndex.model
  // A member's server-confirmed live outcome during an active client-build run
  // (the live job carries the per-file sets; absent → not yet processed).
  const memberLiveProgress = (fileId: string): 'embedded' | 'skipped' | undefined =>
    activeIndexJob?.embeddedFileIds?.includes(fileId)
      ? 'embedded'
      : activeIndexJob?.skippedFileIds?.includes(fileId)
        ? 'skipped'
        : undefined
  const memberJobProgress = (fileId: string) =>
    activeIndexJob?.memberProgress?.[fileId]
  // Whether THIS file is part of the *actively running* job's working set —
  // only then does its row read "läuft" (see isMemberInRun: a still-queued job
  // pulses nothing, a file outside the run keeps its real state).
  const memberInRun = (fileId: string): boolean => isMemberInRun(activeIndexJob, fileId)
  // A built index keeps its rail entry; its backing knowledge collection is
  // internal storage and must not appear as a second, separate thing. The
  // UNFILTERED list stays in use for resolving the active target below.
  const backedCollectionIds = useMemo(() => indexBackedCollectionIds(indexes), [indexes])
  const railServerCollections = useMemo(
    () => railVisibleServerCollections(serverCollections, backedCollectionIds),
    [serverCollections, backedCollectionIds],
  )
  const activeIndexCollection = useMemo(
    () => (activeIndex?.serverCollectionId
      ? serverCollections.find((collection) => collection.id === activeIndex.serverCollectionId) ?? null
      : null),
    [activeIndex, serverCollections],
  )
  // Chunks the content filter left without context, per server document of
  // the active index, from the document metadata.
  const indexContextOmissions = useCollectionContextOmissions({
    collectionId: activeIndex?.serverCollectionId ?? null,
    idle: activeIndex?.status !== 'indexing',
    knowledgeSync,
    scopeKey: deletionScopeKey,
  })
  // ---- multi-select ----
  const isLibraryView = active.kind === 'all' || active.kind === 'collection'
  const selectionActive = isLibraryView && selectedIds.size > 0
  // The visual order of the current view — shift-click ranges and
  // "Alle auswählen" operate on exactly what the user sees (filter-scoped).
  const visibleAssetIds = useMemo(() => levelFiles.map((item) => item.id), [levelFiles])
  const clearSelection = useCallback(() => {
    setSelectedIds(new Set())
    selectionAnchorRef.current = null
  }, [])
  const toggleSelect = useCallback(
    (fileId: string, options: { additive?: boolean; range?: boolean } = {}) => {
      setSelectedIds((previous) => {
        const next = new Set(previous)
        if (options.range) {
          for (const id of rangeBetween(visibleAssetIds, selectionAnchorRef.current, fileId)) next.add(id)
        } else if (next.has(fileId)) {
          next.delete(fileId)
        } else {
          next.add(fileId)
        }
        return next
      })
      if (!options.range) selectionAnchorRef.current = fileId
    },
    [visibleAssetIds],
  )
  const selectAllVisible = useCallback(() => {
    setSelectedIds(new Set(visibleAssetIds))
  }, [visibleAssetIds])
  // Leaving the library view (or switching its target) drops the selection —
  // a hidden selection acting on invisible files would be a footgun.
  useEffect(() => {
    clearSelection()
  }, [active, clearSelection])
  // INVARIANT: the selection is always a subset of the VISIBLE rows. Files
  // that leave the view (deleted, moved to another collection, filtered out
  // by the search box) fall out of the selection, so the count chip and the
  // bulk actions can never touch anything the user does not see.
  useEffect(() => {
    setSelectedIds((previous) => {
      if (previous.size === 0) return previous
      const visible = new Set(visibleAssetIds)
      let changed = false
      const next = new Set<string>()
      for (const id of previous) {
        if (visible.has(id)) next.add(id)
        else changed = true
      }
      return changed ? next : previous
    })
  }, [visibleAssetIds])
  // Esc exits; Ctrl/Cmd+A selects everything visible (never while typing).
  useEffect(() => {
    if (!selectionActive) return undefined
    const onKeyDown = (event: KeyboardEvent) => {
      // An Esc that a layer (dropdown, tooltip, dialog) already consumed at
      // capture phase dismissed THAT layer — it must not also wipe the
      // selection underneath.
      if (event.defaultPrevented) return
      const target = event.target as HTMLElement | null
      if (target?.closest('input, textarea, [contenteditable="true"]')) return
      if (event.key === 'Escape') {
        event.preventDefault()
        clearSelection()
      } else if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'a') {
        event.preventDefault()
        selectAllVisible()
      }
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [selectionActive, clearSelection, selectAllVisible])

  // ---- mutations ----
  // The just-uploaded record for the background server-parse kickoff: the
  // live state already carries the settled row, only serverFileId may still
  // be missing from the ref snapshot in the same tick.
  const settledRecordFor = useCallback(
    (assetId: string, serverFileId: string): FileAssetRecord | null => {
      const record = stateRef.current.fileAssets[assetId]
      return record ? { ...record, serverFileId } : null
    },
    [],
  )

  function ingestInto(files: File[], target: UploadTarget) {
    if (files.length === 0) return
    const existingLabels = assets.map((asset) => asset.label)
    const { queue, records } = createFileAssetPlaceholders(
      files,
      { groupId: target.groupId, kind: 'library', sectionId: target.sectionId },
      existingLabels,
      Boolean(serverFileUpload),
    )
    // Feedback first, work second: every selected file appears as a pending
    // row (and pending index member) before any parse or upload starts.
    dispatch({ assets: records, type: 'ingestFileAssets' })
    if (target.indexId) {
      dispatch({ fileIds: records.map((record) => record.id), indexId: target.indexId, type: 'addDocsToVectorIndex' })
    } else {
      // What goes straight into an index needs no offer of the knowledge.
      setUploaded((current) => [...current, ...records.map((record) => record.id)])
    }
    const bindings = new Map<string, UploadBinding>(records.map((record) => [
      record.id,
      uploadBindingForRecord(record),
    ]))
    // Retry source registered SYNCHRONOUSLY with the placeholder dispatch: a
    // delete during the pre-flight window removes the entry, and the upload
    // guard below then skips the file instead of uploading a deleted row.
    for (const item of queue) {
      const binding = bindings.get(item.assetId)
      if (!binding) continue
      activeUploadRegistry.register(item.assetId, { binding, file: item.file })
    }
    void (async () => {
      // Persist the target once per batch BEFORE the first byte moves. A
      // failed pre-flight is a visible upload failure; there is no unbound
      // server upload that could strand bytes outside the project lifecycle.
      let bindingReady = false
      if (serverFileUpload && ensureUploadTarget) {
        bindingReady = await ensureUploadTarget(target.sectionId, target.groupId ?? null).catch(() => false)
      }
      await runFileIngestPipeline(queue, {
        needsClientParse: (assetId) => {
          const asset = stateRef.current.fileAssets[assetId]
          return Boolean(asset) && asset.parserId !== 'markitdown'
        },
        onParsed: (assetId, parsed, clearParsePending) => dispatch({
          assetId,
          clearParsePending,
          extractedText: parsed.extractedText,
          pageCount: parsed.pageCount,
          parseStatus: parsed.parseStatus,
          parseWarning: parsed.parseWarning,
          textTruncated: parsed.textTruncated,
          type: 'applyFileAssetClientParse',
        }),
        onUploadFailed: (assetId, message) => dispatch({ assetId, message, type: 'failFileAssetUpload' }),
        onUploadAccepted: (assetId, result) => {
          dispatch({ assetId, ...result, type: 'adoptFileAssetUploadLifecycle' })
          if (result.status !== 'ready' || !result.serverFileId) return
          activeUploadRegistry.delete(assetId)
          uploadNeedsBytesRef.current.delete(assetId)
          const settled = settledRecordFor(assetId, result.serverFileId)
          if (settled) onAssetsIngested?.([settled])
        },
        parse: (file) => parser.parse(file),
        serverParseWillRun: (_assetId, uploaded) => uploaded && serverParserAvailable,
        upload: serverFileUpload
          ? (item) => {
              const entry = activeUploadRegistry.get(item.assetId)
              if (!entry || !stateRef.current.fileAssets[item.assetId]) {
                // Deleted while queued: never upload a removed row (the
                // rejection settles in onUploadFailed, which no-ops there).
                return Promise.reject(readerError('uploadFileRemoved'))
              }
              if (!bindingReady) {
                return Promise.reject(
                  readerError('uploadTargetUnavailable'),
                )
              }
              return serverFileUpload(entry.file, entry.binding)
            }
          : undefined,
      })
    })()
  }

  const retryUpload = useCallback((assetId: string) => {
    const pending = activeUploadRegistry.get(assetId)
    const asset = stateRef.current.fileAssets[assetId]
    if (
      !pending
      && asset
      && (
        (asset.uploadStatus === 'awaiting_upload' && !asset.uploadOperationId)
        || uploadNeedsBytesRef.current.has(assetId)
      )
    ) {
      resumeUploadAssetIdRef.current = assetId
      fileInputRef.current?.click()
      return
    }
    dispatch({ assetId, pending: true, type: 'setFileAssetUploadPending' })
    void (async () => {
      try {
        if (!pending || !serverFileUpload) {
          if (!retryServerUpload) {
            throw readerError('uploadOriginalRequired')
          }
          await retryServerUpload(assetId)
          return
        }
        if (ensureUploadTarget) {
          const ready = await ensureUploadTarget(
            pending.binding.sectionId,
            pending.binding.groupId,
          )
          if (!ready) {
            throw readerError('uploadTargetUnavailable')
          }
        }
        const result = await serverFileUpload(pending.file, pending.binding)
        dispatch({ assetId, ...result, type: 'adoptFileAssetUploadLifecycle' })
        if (result.status !== 'ready' || !result.serverFileId) return
        activeUploadRegistry.delete(assetId)
        uploadNeedsBytesRef.current.delete(assetId)
        const settled = settledRecordFor(assetId, result.serverFileId)
        if (settled) onAssetsIngested?.([settled])
      } catch (error) {
        if (error instanceof Error && error.name === 'upload_bytes_required') {
          uploadNeedsBytesRef.current.add(assetId)
        }
        dispatch({ assetId, message: serverUploadFailureMessage(error), type: 'failFileAssetUpload' })
      }
    })()
  }, [
    activeUploadRegistry,
    dispatch,
    ensureUploadTarget,
    onAssetsIngested,
    retryServerUpload,
    serverFileUpload,
    settledRecordFor,
  ])
  /** Retry only where the File survived (same session); elsewhere the row
   * keeps the persisted warning + remove affordance. */
  const canRetryUpload = useCallback(
    (assetId: string) => (
      (Boolean(serverFileUpload) && activeUploadRegistry.has(assetId))
      || Boolean(
        retryServerUpload
        && stateRef.current.fileAssets[assetId]?.uploadOperationId,
      )
      || stateRef.current.fileAssets[assetId]?.uploadStatus === 'awaiting_upload'
    ),
    [activeUploadRegistry, retryServerUpload, serverFileUpload],
  )

  const resumeUploadWithFile = useCallback((assetId: string, file: File) => {
    const asset = stateRef.current.fileAssets[assetId]
    if (!asset) return
    if (file.name !== asset.fileName || file.size !== asset.sizeBytes) {
      dispatch({
        assetId,
        message: serverUploadFailureMessage(
          readerError('uploadSameFileRequired'),
        ),
        type: 'failFileAssetUpload',
      })
      return
    }
    activeUploadRegistry.register(assetId, {
      binding: uploadBindingForRecord(asset),
      file,
    })
    uploadNeedsBytesRef.current.delete(assetId)
    retryUpload(assetId)
  }, [activeUploadRegistry, dispatch, retryUpload])

  /** Opens the chooser for files that go to `target`, or, without one, to
   * the place a person names once they are chosen. */
  const openUpload = (target: UploadTarget | null) => {
    targetRef.current = target
    fileInputRef.current?.click()
  }
  /** Takes files a person chose or dropped: into `target`, or onto the
   * question where they should go. */
  const takeFiles = (files: File[], target: UploadTarget | null = hereTarget) => {
    if (files.length === 0) return
    const { fitting, refused } = splitByUploadLimit(files, uploadLimitBytes)
    setRefusedUpload(refused)
    if (fitting.length === 0) return
    if (target) void ingestInto(fitting, target)
    else setPlacing(fitting)
  }

  const moveFile = useCallback(
    (fileId: string, sectionId: string, groupId: string | null) => dispatch({ fileId, groupId, sectionId, type: 'moveFileAsset' }),
    [dispatch],
  )
  const renameFile = useCallback(
    (fileId: string, label: string) => dispatch({ fileId, label, type: 'renameFileAsset' }),
    [dispatch],
  )
  const deleteFile = useCallback((fileId: string) => {
    activeUploadRegistry.delete(fileId)
    uploadNeedsBytesRef.current.delete(fileId)
    void deletionApi.startAssets([fileId]).catch(() => undefined)
  }, [activeUploadRegistry, deletionApi])
  const deleteSelected = useCallback(() => {
    const fileIds = [...selectedIds].filter(
      (fileId) => (stateRef.current.fileAssets[fileId]?.lifecycleStatus ?? 'active') === 'active',
    )
    if (fileIds.length === 0) return
    for (const fileId of fileIds) activeUploadRegistry.delete(fileId)
    for (const fileId of fileIds) uploadNeedsBytesRef.current.delete(fileId)
    void deletionApi.startAssets(fileIds).catch(() => undefined)
    clearSelection()
  }, [activeUploadRegistry, clearSelection, deletionApi, selectedIds])
  const moveSelected = useCallback((sectionId: string, groupId: string | null) => {
    const fileIds = [...selectedIds]
    if (fileIds.length === 0) return
    dispatch({ fileIds, groupId, sectionId, type: 'moveFileAssets' })
    clearSelection()
  }, [clearSelection, dispatch, selectedIds])

  /** Start the server-owned index aggregate deletion. The operation feed owns
   * progress, retry, terminal removal and reload recovery. */
  const deleteIndex = (indexId: string) => {
    const index = vectorIndexById(state, indexId)
    indexRunControllers.get(indexId)?.abort()
    setIndexActionError(null)
    if (!index) return
    const route = resolveVectorIndexDeletionRoute({
      knowledgeAvailable: knowledgeSync !== null,
      projectPersistenceActive: assetDeletionApiOptions !== null,
      serverCollectionId: index.serverCollectionId,
    })
    if (route === 'local') {
      dispatch({ indexId, type: 'deleteVectorIndex' })
      return
    }
    if (deletingIndexIds.has(indexId)) return
    setDeletingIndexIds((current) => new Set(current).add(indexId))
    const started = route === 'knowledge_collection'
      ? deletionApi.startKnowledgeCollection(index.serverCollectionId!)
      : deletionApi.startVectorIndex(indexId, index.serverCollectionId)
    void started.catch((error: unknown) => {
      setDeletingIndexIds((current) => {
        const next = new Set(current)
        next.delete(indexId)
        return next
      })
      setIndexActionError({
        indexId,
        message: error instanceof Error ? error.message : String(error),
      })
    })
  }

  const localIndexIdForCollection = (collectionId: string): string | null =>
    indexes.find((index) => index.serverCollectionId === collectionId)?.id ?? null
  const clearServerJob = (collectionId: string, jobId?: string) => {
    setServerJobs((current) => {
      if (!current[collectionId] || (
        jobId !== undefined && current[collectionId].jobId !== jobId
      )) return current
      const next = { ...current }
      delete next[collectionId]
      return next
    })
  }

  // One paused run of several documents: a dependency pause when any document
  // waits on the provider, and its first reason with how many documents wait.
  const pausedRunStatus = (
    jobs: ReadonlyArray<{ status: 'paused_dependency' | 'paused_validation' }>,
  ): 'paused_dependency' | 'paused_validation' => (
    jobs.some((job) => job.status === 'paused_dependency')
      ? 'paused_dependency'
      : 'paused_validation'
  )
  const {
    cancelReindex,
    resumeRawReindex,
    resumeReindex,
    startReindex,
  } = useIndexingJobApi({
    apiKey: knowledgeSync?.apiKey,
    enabled: knowledgeSync !== null,
    events: knowledgeSync?.events,
    onCancelled: (collectionId) => {
      clearServerJob(collectionId)
      const indexId = localIndexIdForCollection(collectionId)
      if (indexId) dispatch({ indexId, type: 'markVectorIndexCancelled' })
    },
    onComplete: (collectionId, summary) => {
      clearServerJob(collectionId)
      void onRefreshServerCollections?.()
      const indexId = localIndexIdForCollection(collectionId)
      if (!indexId) return
      if (summary.operation_kind === 'document_revision') {
        const current = stateRef.current.vectorIndexes[indexId]
        const live = stateRef.current.indexingJobs[indexId]
        const completedFileId = current?.members.find(
          (member) => member.serverDocumentId === summary.document_id,
        )?.fileId
        if (!live) {
          // The run is over already, a sibling failed: this outcome still counts.
          dispatch({
            embeddedFileIds: completedFileId ? [completedFileId] : [],
            failureMessage: null,
            indexId,
            type: 'reconcileVectorIndexDocumentJobs',
          })
          return
        }
        const stillRunning = (live.runningFileIds ?? []).filter((fileId) => fileId !== completedFileId)
        if (stillRunning.length > 0) {
          dispatch({
            completedDocuments: live.completedDocuments + 1,
            embedded: true,
            fileId: completedFileId,
            indexId,
            runningFileIds: stillRunning,
            totalDocuments: live.totalDocuments,
            type: 'markVectorIndexProgress',
          })
          return
        }
        const embeddedFileIds = [
          ...new Set([
            ...(current?.members
              .filter((member) => member.state === 'embedded')
              .map((member) => member.fileId) ?? []),
            ...(live?.embeddedFileIds ?? []),
            ...(completedFileId ? [completedFileId] : []),
          ]),
        ]
        dispatch({
          embeddedFileIds,
          indexId,
          skippedFileIds: current?.members
            .filter((member) => member.state === 'skipped')
            .map((member) => member.fileId) ?? [],
          type: 'completeVectorIndexReindex',
        })
        return
      }
      dispatch({ indexId, type: 'completeVectorIndexReindex' })
    },
    onDocumentCompleted: (collectionId, documentId) => {
      const indexId = localIndexIdForCollection(collectionId)
      if (indexId) dispatch({ indexId, serverDocumentId: documentId, type: 'markVectorIndexDocumentEmbedded' })
    },
    onDocumentProgress: (collectionId, documentId, progress) => {
      const indexId = localIndexIdForCollection(collectionId)
      const member = indexId
        ? stateRef.current.vectorIndexes[indexId]?.members.find(
            (candidate) => candidate.serverDocumentId === documentId,
          )
        : null
      if (!indexId || !member) return
      dispatch({
        currentBatch: progress.currentBatch,
        fileId: member.fileId,
        indexId,
        phase: progress.phase,
        status: progress.status,
        totalBatches: progress.totalBatches,
        type: 'markVectorIndexMemberProgress',
      })
    },
    onDocumentStarted: (collectionId, documentId) => {
      const indexId = localIndexIdForCollection(collectionId)
      const member = indexId
        ? stateRef.current.vectorIndexes[indexId]?.members.find(
            (candidate) => candidate.serverDocumentId === documentId,
          )
        : null
      if (!indexId || !member) return
      dispatch({
        fileId: member.fileId,
        indexId,
        phase: 'starting',
        status: 'running',
        type: 'markVectorIndexMemberProgress',
      })
    },
    onError: (collectionId, message) => {
      setServerJobs((current) => ({
        ...current,
        [collectionId]: {
          ...(current[collectionId] ?? {
            completedDocuments: 0,
            jobId: '',
            totalDocuments: 0,
          }),
          error: message,
          status: 'error',
        },
      }))
      const indexId = localIndexIdForCollection(collectionId)
      if (indexId) dispatch({ indexId, message, type: 'markVectorIndexError' })
    },
    onProgress: (collectionId, completedDocuments, totalDocuments, currentDocumentTitle) => {
      setServerJobs((current) => ({
        ...current,
        [collectionId]: {
          ...(current[collectionId] ?? { jobId: '', status: 'running' }),
          completedDocuments,
          currentDocumentTitle,
          status: current[collectionId]?.status === 'cancelling' ? 'cancelling' : 'running',
          totalDocuments,
        },
      }))
      const indexId = localIndexIdForCollection(collectionId)
      if (indexId) dispatch({ completedDocuments, currentDocumentTitle, indexId, totalDocuments, type: 'markVectorIndexProgress' })
    },
    onQueued: (collectionId, queuePosition) => {
      setServerJobs((current) => {
        const existing = current[collectionId]
        if (!existing) return current
        return { ...current, [collectionId]: { ...existing, status: 'queued' } }
      })
      const indexId = localIndexIdForCollection(collectionId)
      if (indexId) dispatch({ indexId, queuePosition, type: 'markVectorIndexQueued' })
    },
    onPaused: (collectionId, pause) => {
      if (pause.documentId) {
        const documentIndexId = localIndexIdForCollection(collectionId)
        const member = documentIndexId
          ? stateRef.current.vectorIndexes[documentIndexId]?.members.find(
              (candidate) => candidate.serverDocumentId === pause.documentId,
            )
          : null
        if (!documentIndexId || !member) return
        dispatch({
          autoResume: pause.autoResume,
          currentBatch: pause.currentBatch,
          errorType: pause.errorType,
          fileId: member.fileId,
          indexId: documentIndexId,
          jobId: pause.jobId,
          phase: pause.phase,
          status: pause.status,
          totalBatches: pause.totalBatches,
          type: 'markVectorIndexMemberProgress',
        })
        const live = stateRef.current.indexingJobs[documentIndexId]
        const stillRunning = (live?.runningFileIds ?? []).filter((fileId) => fileId !== member.fileId)
        if (stillRunning.length === 0) {
          dispatch({ indexId: documentIndexId, status: pause.status, type: 'markVectorIndexRunPaused' })
        }
        return
      }
      setServerJobs((current) => ({
        ...current,
        [collectionId]: {
          completedDocuments: pause.completedDocuments,
          currentBatch: pause.currentBatch,
          autoResume: pause.autoResume,
          jobId: pause.jobId,
          pauseErrorType: pause.errorType,
          phase: pause.phase,
          status: pause.status,
          totalBatches: pause.totalBatches,
          totalDocuments: pause.totalDocuments,
        },
      }))
      const indexId = localIndexIdForCollection(collectionId)
      if (indexId) dispatch({
        completedDocuments: pause.completedDocuments,
        currentBatch: pause.currentBatch,
        indexId,
        autoResume: pause.autoResume,
        errorType: pause.errorType,
        phase: pause.phase,
        status: pause.status,
        totalBatches: pause.totalBatches,
        totalDocuments: pause.totalDocuments,
        type: 'markVectorIndexPaused',
      })
    },
    onDocumentJobs: (collectionId, jobs) => {
      const indexId = localIndexIdForCollection(collectionId)
      const index = indexId ? stateRef.current.vectorIndexes[indexId] : null
      if (!indexId || !index) return []
      // A run in flight owns the index's live state; it may be the very
      // continuation that is resuming these jobs right now.
      const live = stateRef.current.indexingJobs[indexId]
      if (live && live.status !== 'paused_dependency' && live.status !== 'paused_validation') return []
      const { active, embeddedFileIds, failed, paused } = documentJobsView(jobs, index.members)
      const nothingWorking = active.length === 0 && paused.length === 0
      dispatch({
        embeddedFileIds,
        failureMessage: nothingWorking && failed
          ? carriedErrorText(failed.error, readerTexts().fileLibrary.indexingFailed)
            ?? readerTexts().fileLibrary.indexingFailed
          : null,
        indexId,
        type: 'reconcileVectorIndexDocumentJobs',
      })
      if (nothingWorking) return []
      dispatch({
        indexId,
        jobId: `documents-${collectionId}`,
        queuedFileIds: [],
        runningFileIds: active.map((job) => job.fileId),
        source: 'build',
        status: active.length > 0 ? 'running' : pausedRunStatus(paused),
        totalDocuments: active.length + paused.length,
        type: 'startVectorIndexReindex',
      })
      for (const job of active) {
        dispatch({
          currentBatch: job.summary.current_batch,
          fileId: job.fileId,
          indexId,
          jobId: job.summary.job_id,
          phase: job.summary.phase,
          status: job.status,
          totalBatches: job.summary.total_batches,
          type: 'markVectorIndexMemberProgress',
        })
      }
      for (const job of paused) {
        dispatch({
          currentBatch: job.summary.current_batch,
          fileId: job.fileId,
          indexId,
          jobId: job.summary.job_id,
          autoResume: job.summary.checkpoint.auto_resume ?? null,
          errorType: job.summary.error?.type ?? null,
          phase: job.summary.phase,
          status: job.status,
          totalBatches: job.summary.total_batches,
          type: 'markVectorIndexMemberProgress',
        })
      }
      if (active.length === 0) {
        dispatch({
          indexId,
          status: pausedRunStatus(paused),
          type: 'markVectorIndexRunPaused',
        })
      }
      return active.map((job) => job.summary)
    },
    onReadyRaw: (collectionId, jobId) => {
      clearServerJob(collectionId, jobId)
      void onRefreshServerCollections?.()
      const indexId = localIndexIdForCollection(collectionId)
      const live = indexId ? stateRef.current.indexingJobs[indexId] : null
      if (indexId && live?.jobId === jobId) {
        dispatch({ indexId, type: 'completeVectorIndexReindex' })
      }
    },
    onResumed: (collectionId, jobId, totalDocuments) => {
      setServerJobs((current) => ({
        ...current,
        [collectionId]: {
          ...(current[collectionId] ?? {
            completedDocuments: 0,
            jobId,
          }),
          error: undefined,
          autoResume: undefined,
          jobId,
          pauseErrorType: undefined,
          phase: undefined,
          status: 'running',
          currentBatch: undefined,
          totalBatches: undefined,
          totalDocuments,
        },
      }))
      const indexId = localIndexIdForCollection(collectionId)
      const live = indexId ? stateRef.current.indexingJobs[indexId] : null
      if (indexId && live?.jobId === jobId) {
        dispatch({ indexId, totalDocuments, type: 'markVectorIndexResumed' })
      }
    },
    onStart: (collectionId, jobId, totalDocuments, status) => {
      setServerJobs((current) => ({
        ...current,
        [collectionId]: current[collectionId]?.jobId === jobId
          ? {
              ...current[collectionId],
              status,
              totalDocuments,
            }
          : {
              completedDocuments: 0,
              jobId,
              status,
              totalDocuments,
            },
      }))
      const indexId = localIndexIdForCollection(collectionId)
      const index = indexId ? stateRef.current.vectorIndexes[indexId] : null
      if (indexId) dispatch({
        indexId,
        jobId,
        queuedFileIds: index?.members.map((member) => member.fileId),
        runningFileIds: [],
        source: 'server',
        status,
        totalDocuments,
        type: 'startVectorIndexReindex',
      })
    },
    onSuperseded: (collectionId, jobId) => {
      clearServerJob(collectionId, jobId)
      const indexId = localIndexIdForCollection(collectionId)
      const live = indexId ? stateRef.current.indexingJobs[indexId] : null
      if (indexId && live?.jobId === jobId) {
        dispatch({ indexId, type: 'markVectorIndexSuperseded' })
      }
    },
    refreshToken: serverCollectionsRefreshToken,
    // The indexes arrive on their own request: once a collection is known, its
    // jobs can be matched to it.
    knownCollections: indexes.flatMap((index) => index.serverCollectionId ?? []).sort().join(),
    workspaceId: knowledgeSync?.workspaceId ?? '',
  })

  const requestReindexRecovery = async (
    jobId: string,
    mode: 'raw' | 'resume',
  ) => {
    if (reindexRecoveryInFlightRef.current.has(jobId)) return
    reindexRecoveryInFlightRef.current.add(jobId)
    setReindexRecoveryPending((current) => ({ ...current, [jobId]: mode }))
    try {
      if (mode === 'raw') await resumeRawReindex(jobId)
      else await resumeReindex(jobId)
    } finally {
      reindexRecoveryInFlightRef.current.delete(jobId)
      setReindexRecoveryPending((current) => {
        if (current[jobId] !== mode) return current
        const next = { ...current }
        delete next[jobId]
        return next
      })
    }
  }

  // `onlyFileId` scopes the run to a SINGLE pending member (the per-row "Index
  // this file" action) — it filters the pending set to that one document so the
  // incremental path ingests just it. Omitted = the whole index (top button).
  // `resumeJobs` continues a paused run ("Alle fortsetzen"): its paused
  // documents resume their jobs, the members it never reached start.
  const triggerReindex = (
    indexId: string,
    onlyFileId?: string,
    resumeJobs?: ReadonlyMap<string, PausedMemberJob>,
  ) => {
    const index = vectorIndexById(state, indexId)
    // One job per index at a time (the per-row action must not race the top
    // run); continuing the paused run is that same job.
    if (!index || (index.status === 'indexing' && !resumeJobs)) return
    const memberEntries = vectorIndexMembersResolved(state, indexId)
    // Half-ingested members (upload or parse still in flight) stay OUT of
    // the working set: embedding them now would read an empty body and
    // terminally mark them 'skipped'; they run on the next index pass.
    const pendingEntries = memberEntries.filter(
      (entry) =>
        entry.member.state === 'pending'
        && !entry.asset.uploadPending
        && !entry.asset.parsePending
        && (!onlyFileId || entry.asset.id === onlyFileId),
    )
    // Single-file action on a non-pending member, or a continuation with
    // nothing waiting: nothing to do (never fall through to a full re-embed of
    // the whole collection).
    if ((onlyFileId || resumeJobs) && pendingEntries.length === 0) return
    if (!knowledgeSync) {
      // Demo: the app's simulator (`useDemoIndexRuns`) drives progress to done. Scope
      // mirrors the real paths — index only the new (pending) members for an
      // incremental add / per-row action, the whole index for a refresh/rebuild,
      // so the demo never makes already-embedded rows read "läuft".
      const demoWorkingSet =
        pendingEntries.length > 0
          ? pendingEntries.map((entry) => entry.asset.id)
          : memberEntries.map((entry) => entry.asset.id)
      dispatch({
        indexId,
        jobId: `demo-${indexId}-${Date.now()}`,
        runningFileIds: demoWorkingSet,
        source: 'demo',
        totalDocuments: demoWorkingSet.length,
        type: 'startVectorIndexReindex',
      })
      return
    }
    const sync = knowledgeSync
    // serverCollectionModel is absent on indexes built before the field existed
    // -> reads as a mismatch, so the next reindex heals via a full rebuild.
    const sameModel = index.serverCollectionModel === index.model

    // Resolve member bodies (a server-synced project hydrates them empty,
    // load-on-use), run a client-driven ingest, back-fill re-parsed text, and
    // report the embedded set so the reducer marks ONLY what actually landed
    // (skipped/text-less members stay pending -> the index reads honestly
    // stale). Shared by the incremental-add and full-rebuild branches.
    const runClientIngest = (
      assets: FileAssetRecord[],
      ingest: (
        resolved: FileAssetRecord[],
        progress: IngestProgress,
      ) => Promise<KnowledgeReindexResult>,
      controller: AbortController,
    ) => {
      const titleByFileId = new Map(
        assets.map((asset) => [asset.id, asset.title || asset.label]),
      )
      // Several documents embed at once, so the label must name something
      // that is ACTUALLY still running: the oldest in-flight member. Without
      // it the line would flip to whichever document finished last while
      // others are still being embedded.
      const inFlight = new Set<string>()
      const runningTitle = (): string | undefined => {
        for (const fileId of inFlight) return titleByFileId.get(fileId)
        return undefined
      }
      // Each document revision runs as a durable server job (potentially
      // minutes for a large PDF), so the run announces which ones it STARTED
      // before subscribing to progress. It reports the CONFIRMED completion
      // count (never the queue position, which would overstate progress and
      // then jump backwards); a start is not an outcome and must not sort the
      // member anywhere.
      const onMemberStart: MemberStart = ({ fileId, done, total }) => {
        inFlight.add(fileId)
        dispatch({
          fileId,
          indexId,
          phase: 'starting',
          status: 'running',
          type: 'markVectorIndexMemberProgress',
        })
        dispatch({
          completedDocuments: done,
          currentDocumentTitle: runningTitle(),
          indexId,
          runningFileIds: [...inFlight],
          totalDocuments: total,
          type: 'markVectorIndexProgress',
        })
      }
      const onMemberJobProgress: MemberJobProgress = ({
        autoResume,
        currentBatch,
        errorType,
        fileId,
        jobId,
        phase,
        queuePosition,
        status,
        totalBatches,
      }) => {
        dispatch({
          autoResume,
          currentBatch,
          errorType,
          fileId,
          indexId,
          jobId,
          phase,
          queuePosition,
          status,
          totalBatches,
          type: 'markVectorIndexMemberProgress',
        })
      }
      // Server-confirmed per-member progress → advance the bar + flip each
      // file row live (no cosmetic guessing; fires only after the await).
      const onMemberFailed: MemberFailed = ({ fileId }) => {
        inFlight.delete(fileId)
      }
      // The server identity of the run goes onto the record right away, so a
      // reload finds the run's jobs whether or not this page lives to the end.
      const onCollectionCreated: NonNullable<IngestProgress['onCollectionCreated']> = (
        { collectionId, model },
      ) => {
        dispatch({
          indexId,
          serverCollectionId: collectionId,
          serverCollectionModel: model,
          type: 'adoptVectorIndexIdentity',
        })
      }
      const onMemberDocument: NonNullable<IngestProgress['onMemberDocument']> = (
        { documentId, fileId },
      ) => {
        dispatch({
          indexId,
          member: { fileId, serverDocumentId: documentId },
          type: 'adoptVectorIndexIdentity',
        })
      }
      const onMemberDone: MemberProgress = ({ fileId, done, total, embedded }) => {
        inFlight.delete(fileId)
        dispatch({
          completedDocuments: done,
          currentDocumentTitle: runningTitle(),
          embedded,
          fileId,
          indexId,
          runningFileIds: [...inFlight],
          totalDocuments: total,
          type: 'markVectorIndexProgress',
        })
      }
      void (async () => {
        try {
          const bodies = ensureAssetBodiesLoaded
            ? await ensureAssetBodiesLoaded(assets.map((asset) => asset.id))
            : null
          if (controller.signal.aborted) {
            dispatch({ indexId, type: 'markVectorIndexCancelled' })
            return
          }
          const resolved = bodies
            ? assets.map((asset) => ({
                ...asset,
                extractedText: bodies.get(asset.id) ?? asset.extractedText,
              }))
            : assets
          const result = await ingest(resolved, {
            onCollectionCreated,
            onMemberDocument,
            onMemberDone,
            onMemberFailed,
            onMemberJobProgress,
            onMemberStart,
          })
          if (result.cancelled && !result.collectionId) {
            // Cancelled before anything was embedded — the empty collection is
            // already gone, so the index is exactly as it was.
            dispatch({ indexId, type: 'markVectorIndexCancelled' })
          } else if (result.collectionId) {
            // Terminal reconcile — ALSO for a cancelled run: whatever embedded
            // is real, so the index adopts the collection and the finished
            // members. The next run then resumes instead of starting over.
            dispatch({
              embeddedFileIds: result.embeddedFileIds,
              skippedFileIds: result.skippedFileIds,
              indexId,
              result: result.cancelled ? 'cancelled' : 'ok',
              serverCollectionId: result.collectionId,
              serverCollectionModel: result.serverCollectionModel,
              serverDocumentIds: result.serverDocumentIds,
              type: 'completeVectorIndexReindex',
            })
          }
          if (result.collectionId && !vectorIndexById(stateRef.current, indexId) && knowledgeSync) {
            // The index was deleted while this run was still going: its
            // collection now belongs to nobody, so remove it rather than
            // leaving an unowned copy of the embeddings behind.
            try {
              await deletionApi.startKnowledgeCollection(result.collectionId)
            } catch (error: unknown) {
              console.error('Inqtrix could not remove the collection of a deleted index.', error)
            }
          }
          await onRefreshServerCollections?.()
        } catch (error: unknown) {
          if (isAbortError(error) || controller.signal.aborted) {
            dispatch({ indexId, type: 'markVectorIndexCancelled' })
            return
          }
          if (error instanceof KnowledgeReindexPartialError) {
            const current = vectorIndexById(stateRef.current, indexId)
            const embeddedFileIds = [
              ...new Set([
                ...(current?.members
                  .filter((member) => member.state === 'embedded')
                  .map((member) => member.fileId) ?? []),
                ...error.result.embeddedFileIds,
              ]),
            ]
            dispatch({
              embeddedFileIds,
              indexId,
              serverCollectionId: error.result.collectionId!,
              serverCollectionModel: error.result.serverCollectionModel,
              serverDocumentIds: error.result.serverDocumentIds,
              skippedFileIds: error.result.skippedFileIds,
              type: 'adoptVectorIndexPartialResult',
            })
            if (error.pausedJobs.length > 0) {
              // The run stays open as ONE paused run. Each paused document
              // already reported its pause and job to its row while the run
              // went on, so one action continues all of them.
              dispatch({
                indexId,
                status: pausedRunStatus(error.pausedJobs),
                type: 'markVectorIndexRunPaused',
              })
            } else {
              dispatch({
                indexId,
                message: error.message,
                type: 'markVectorIndexError',
              })
            }
          } else {
            dispatch({
              indexId,
              message: error instanceof Error ? error.message : String(error),
              type: 'markVectorIndexError',
            })
          }
        } finally {
          if (indexRunControllers.get(indexId) === controller) {
            indexRunControllers.delete(indexId)
          }
        }
      })()
    }

    /** One abort handle per client-driven run, so Abbrechen can actually stop
     * the in-flight request instead of only resetting local state. */
    const startClientRun = (): { controller: AbortController; sync: KnowledgeSyncOptions } => {
      const controller = new AbortController()
      indexRunControllers.set(indexId, controller)
      return { controller, sync: { ...sync, signal: controller.signal } }
    }

    // With the same embedding model, only pending members need ingestion.
    if (index.serverCollectionId && sameModel && pendingEntries.length > 0) {
      const pendingAssets = pendingEntries.map((entry) => entry.asset)
      // The complete embedded set after this run = members already embedded
      // plus whatever of the pending set actually ingests.
      const alreadyEmbedded = memberEntries
        .filter((entry) => entry.member.state === 'embedded')
        .map((entry) => entry.asset.id)
      dispatch({
        indexId,
        jobId: `ingest-${indexId}-${Date.now()}`,
        // Only the new (pending) members run — already-embedded members stay out
        // of the working set so their rows keep reading "Indexiert".
        queuedFileIds: pendingAssets.map((asset) => asset.id),
        runningFileIds: [],
        source: 'build',
        totalDocuments: pendingAssets.length,
        type: 'startVectorIndexReindex',
      })
      const incremental = startClientRun()
      runClientIngest(pendingAssets, async (resolved, progress) => {
        const result = await ingestNewVectorIndexMembers(
          index,
          resolved,
          incremental.sync,
          progress,
          resumeJobs,
        )
        return {
          ...result,
          embeddedFileIds: [...alreadyEmbedded, ...result.embeddedFileIds],
        }
      }, incremental.controller)
      return
    }

    // Re-embed in place: a built collection, SAME model, nothing new pending —
    // the durable server job re-vectorizes the stored text in place (real
    // per-document progress, cancellable, the collection stays online and is
    // never deleted/recreated). It preserves per-chunk page numbers via the
    // document's stored `_chunk_pages` (reembed_document re-aligns by index), so
    // a refresh keeps the PDF page-jump. NEW documents get their pages captured
    // at ingest (the incremental-add + file paths), not here — so this stays the
    // cheap, churn-free refresh rather than a delete+recreate that risks
    // orphaning the prior collection.
    if (index.serverCollectionId && sameModel) {
      void startReindex(index.serverCollectionId).catch((error: unknown) => {
        dispatch({
          indexId,
          message: error instanceof Error ? error.message : String(error),
          type: 'markVectorIndexError',
        })
      })
      return
    }

    // A built collection keeps both its id and embedding model. Replacing it
    // would revoke shares and leave existing references pointing at nothing.
    if (index.serverCollectionId) {
      dispatch({
        indexId,
        message: t.vectorIndex.modelImmutable,
        type: 'markVectorIndexError',
      })
      return
    }

    // First build only: create the server collection once, then ingest the
    // complete local working set. Subsequent refreshes use the in-place job.
    const memberAssets = memberEntries.map((entry) => entry.asset)
    dispatch({
      indexId,
      jobId: `build-${indexId}-${Date.now()}`,
      // Starts empty: only members the pool has actually picked up read
      // "läuft" (reported per start/finish), the rest stay queued.
      queuedFileIds: memberAssets.map((asset) => asset.id),
      runningFileIds: [],
      source: 'build',
      totalDocuments: memberAssets.length,
      type: 'startVectorIndexReindex',
    })
    const firstBuild = startClientRun()
    runClientIngest(
      memberAssets,
      (resolved, progress) =>
        createVectorIndexCollectionOnServer(index, resolved, firstBuild.sync, progress),
      firstBuild.controller,
    )
  }

  // "X" on a member: delete the exact document from the searchable collection
  // through the shared durable deletion ledger. The local member remains
  // visible until that receipt reaches `deleted`. Members created before
  // serverDocumentId was persisted are reconciled by the stable asset source
  // inside this exact collection. Missing/ambiguous identity or an unavailable
  // Knowledge service remains visibly blocked — a server-backed index never
  // falls back to a local-only success.
  const removeMember = (fileId: string) => {
    if (!activeIndex) return
    const indexId = activeIndex.id
    const removalKey = indexMemberRemovalKey(indexId, fileId)
    if (indexMemberRemovalInFlightRef.current.has(removalKey)) return
    const serverDocumentId = activeIndex.members.find(
      (member) => member.fileId === fileId,
    )?.serverDocumentId

    // An unbuilt/demo index has no searchable server collection, so local
    // membership is the whole truth and can be removed synchronously.
    if (!activeIndex.serverCollectionId && !serverDocumentId) {
      dispatch({ fileId, indexId, type: 'removeDocFromVectorIndex' })
      return
    }

    if (!knowledgeSync) {
      setIndexMemberRemovalFeedback((current) => ({
        ...current,
        [removalKey]: {
          error: t.vectorIndex.removalUnavailable,
          status: 'blocked',
        },
      }))
      return
    }

    const requestedScope = deletionScopeKey
    indexMemberRemovalInFlightRef.current.add(removalKey)
    setIndexMemberRemovalFeedback((current) => ({
      ...current,
      [removalKey]: { status: 'reconciling' },
    }))

    const fail = (error: unknown, status: 'blocked' | 'delete_failed') => {
      if (deletionScopeRef.current !== requestedScope) return
      setIndexMemberRemovalFeedback((current) => ({
        ...current,
        [removalKey]: {
          error: status === 'blocked'
            ? t.vectorIndex.removalUnresolved
            : error instanceof Error ? error.message : String(error),
          status,
        },
      }))
    }

    const run = async () => {
      let resolvedDocumentId = serverDocumentId
      if (!resolvedDocumentId) {
        if (!activeIndex.serverCollectionId) {
          fail(new Error(t.vectorIndex.removalUnresolved), 'blocked')
          return
        }
        try {
          const document = await resolveKnowledgeDocumentBySource(
            activeIndex.serverCollectionId,
            assetSourceId(fileId),
            knowledgeSync,
          )
          if (deletionScopeRef.current !== requestedScope) return
          resolvedDocumentId = document.id
          dispatch({
            fileId,
            indexId,
            serverDocumentId: resolvedDocumentId,
            type: 'reconcileVectorIndexMemberDocument',
          })
        } catch (error) {
          fail(
            error,
            hasHttpStatus(error, 404) || hasHttpStatus(error, 409)
              ? 'blocked'
              : 'delete_failed',
          )
          return
        }
      }

      try {
        await deletionApi.startKnowledgeDocument(resolvedDocumentId)
        if (deletionScopeRef.current !== requestedScope) return
        setIndexMemberRemovalFeedback((current) => {
          if (!(removalKey in current)) return current
          const next = { ...current }
          delete next[removalKey]
          return next
        })
      } catch (error) {
        // A 404 is not guessed to mean deletion success: another revision or
        // retained operation may still own searchable state.
        fail(error, 'delete_failed')
      }
    }

    void run().finally(() => {
      indexMemberRemovalInFlightRef.current.delete(removalKey)
    })
  }

  const retryMemberRemoval = (
    fileId: string,
    serverDocumentId?: string,
  ) => {
    const operation = serverDocumentId
      ? knowledgeDocumentDeletionById.get(serverDocumentId)
      : undefined
    if (operation?.status === 'delete_failed') {
      void deletionApi.retry(operation.operation_id)
      return
    }
    removeMember(fileId)
  }

  // A paused client run continues as ONE run: every paused document resumes
  // its job (or, by explicit choice, rebuilds without context) and the members
  // the run never reached start. A paused durable server job resumes there.
  const pausedRunJobs = (
    job: IndexingJobLive,
    mode: PausedMemberJob['mode'],
  ): Map<string, PausedMemberJob> => new Map(
    Object.entries(job.memberProgress ?? {}).flatMap(([fileId, progress]) => (
      progress.jobId
      && (progress.status === 'paused_dependency' || progress.status === 'paused_validation')
        ? [[fileId, { jobId: progress.jobId, mode }] as const]
        : []
    )),
  )

  const handleCancelReindex = (indexId: string) => {
    const job = state.indexingJobs[indexId]
    if (!job) return
    // Only a durable server job can be cancelled server-side; demo and
    // first-build runs cancel locally. The decision reads the authoritative
    // `source` fact, never the job-id format (No-Silent-Fallbacks).
    if (knowledgeSync && job.source === 'server') {
      void cancelReindex(job.jobId).catch((error: unknown) => {
        // The server still owns this job. A local-only cancel would lie while
        // the worker continues, so keep it active and expose the refusal.
        setIndexActionError({
          indexId,
          message: error instanceof Error ? error.message : String(error),
        })
      })
      return
    }
    // Client-driven run: abort the in-flight request. The run's own unwind
    // writes the terminal state (single writer — no cancel-vs-completion
    // double history) and keeps whatever actually embedded.
    const controller = indexRunControllers.get(indexId)
    if (controller) {
      controller.abort()
      return
    }
    // A run without a controller is a paused one or one a reload found: its
    // jobs are on the server. Cancel each there, or the next reload would bring
    // them back.
    const memberJobIds = [...new Set(
      Object.values(job.memberProgress ?? {}).flatMap((progress) => progress.jobId ?? []),
    )]
    if (knowledgeSync && memberJobIds.length > 0) {
      const options = { apiKey: knowledgeSync.apiKey, workspaceId: knowledgeSync.workspaceId }
      void Promise.all(memberJobIds.map((jobId) => cancelIndexingJob(jobId, options)))
        .then(() => dispatch({ indexId, type: 'markVectorIndexCancelled' }))
        .catch((error: unknown) => {
          setIndexActionError({
            indexId,
            message: error instanceof Error ? error.message : String(error),
          })
        })
      return
    }
    dispatch({ indexId, type: 'markVectorIndexCancelled' })
  }

  const handleResumeReindex = (indexId: string) => {
    const job = state.indexingJobs[indexId]
    if (
      !job
      || (job.status !== 'paused_dependency' && job.status !== 'paused_validation')
    ) return
    setIndexActionError(null)
    if (job.source === 'build') {
      triggerReindex(indexId, undefined, pausedRunJobs(job, 'resume'))
      return
    }
    if (job.source !== 'server') return
    void requestReindexRecovery(job.jobId, 'resume').catch((error: unknown) => {
      setIndexActionError({
        indexId,
        message: error instanceof Error ? error.message : String(error),
      })
    })
  }

  const handleResumeRawReindex = (indexId: string) => {
    const job = state.indexingJobs[indexId]
    if (
      !job
      || (job.status !== 'paused_dependency' && job.status !== 'paused_validation')
    ) return
    setIndexActionError(null)
    if (job.source === 'build') {
      triggerReindex(indexId, undefined, pausedRunJobs(job, 'raw'))
      return
    }
    if (job.source !== 'server') return
    void requestReindexRecovery(job.jobId, 'raw').catch((error: unknown) => {
      setIndexActionError({
        indexId,
        message: error instanceof Error ? error.message : String(error),
      })
    })
  }

  /** Opens the sheet in which an index is created; an open index gives way.
   * Files brought along from the list of files are chosen from the start.
   * The page leaves the list for it, and with the list its checked files:
   * they live on as the choice of the sheet. */
  const handleNewIndex = (presetFileIds: readonly string[] = []) => {
    setActive({ kind: 'all' })
    setWantsKnowledge(true)
    closeFile()
    setPickerIndexId(null)
    setCreatePreset(presetFileIds)
    setCreating(true)
  }
  // Whether anything can be taken into the knowledge here at all, and
  // whether it can be taken in now: a server counts what it embeds.
  const knowledgeTakes = !indexesReadOnly
  const takeInBlocked = knowledgeSync !== null && (embeddingQuota?.exhausted ?? false)
  /**
   * Puts files into an index and, where the index can, takes them in at
   * once. Where it cannot, they wait in the index, and the index says so.
   */
  const addToIndex = (indexId: string, fileIds: readonly string[]) => {
    const index = vectorIndexById(state, indexId)
    if (!index || !knowledgeTakes) return
    const held = new Set(index.members.map((member) => member.fileId))
    // A file on its way out goes into no index.
    const fresh = fileIds.filter((fileId) => {
      const asset = state.fileAssets[fileId]
      return asset !== undefined && !held.has(fileId) && (asset.lifecycleStatus ?? 'active') === 'active'
    })
    if (fresh.length === 0) return
    if (!takeInBlocked && takesInAtOnce(index, state.indexingJobs[indexId])) takeInIndex.current = indexId
    dispatch({ fileIds: fresh, indexId, type: 'addDocsToVectorIndex' })
  }
  /** Creates the index a person described and, where it can, builds it. */
  const createIndex = (index: NewIndex) => {
    selectNewestIndex.current = true
    buildNewestIndex.current = index.build
    dispatch({
      dims: embedModels.find((entry) => entry.id === index.model)?.dims,
      fileIds: index.fileIds,
      model: index.model,
      title: index.title,
      type: 'createVectorIndex',
    })
    setCreating(false)
  }
  const handleNewCollection = (title: string) => dispatch({ sectionId: '', title, type: 'createFileLibrarySection' })

  // The open file: its sheet beside the list and, on demand, its large view.
  // The local record carries the text read from the file; the original comes
  // from the files server (fileApiOptions, NOT gated on knowledge, so an
  // uploaded original stays viewable even when vector/knowledge is off). The
  // demo has no server and shows a sample in the original's place.
  const previewAsset = previewAssetId ? state.fileAssets[previewAssetId] ?? null : null
  const loadOriginal = useFileOriginal(previewAsset, fileApiOptions, state.connection.kind === 'demo')
  const openFile = useCallback((fileId: string) => {
    setPreviewAssetId(fileId)
    setDownloadFailed(false)
  }, [])
  const closeFile = useCallback(() => {
    setPreviewAssetId(null)
    setLargeOpen(false)
  }, [])
  // A file that is gone or on its way out takes its sheet with it.
  const previewGone = previewAssetId !== null
    && (previewAsset === null || previewAsset.lifecycleStatus === 'deleting')
  useEffect(() => {
    if (previewGone) closeFile()
  }, [closeFile, previewGone])
  const downloadOriginal = loadOriginal && previewAsset
    ? () => {
        const fileName = previewAsset.fileName
        setDownloadFailed(false)
        loadOriginal()
          .then(({ blob }) => downloadMarkdownBlockBlob(blob, fileName))
          .catch(() => setDownloadFailed(true))
      }
    : null

  // ---- the two parts of the page ----
  // "Knowledge" shows while a person chose it or has an index or a shared
  // collection open; everything else is "Files".
  const tab: 'files' | 'knowledge' = wantsKnowledge || active.kind === 'index' || active.kind === 'server-collection'
    ? 'knowledge'
    : 'files'
  const chooseTab = (next: 'files' | 'knowledge') => {
    setWantsKnowledge(next === 'knowledge')
    if (next === 'knowledge') closeFile()
    if (next === 'files') setCreating(false)
    if (next === 'files' && (active.kind === 'index' || active.kind === 'server-collection')) setActive({ kind: 'all' })
  }
  const tabOptions = [
    { label: t.resources.tabFiles, value: 'files' as const },
    { label: t.resources.tabKnowledge, value: 'knowledge' as const },
  ]
  const knowledge = useMemo(() => knowledgeByFile(indexes), [indexes])
  // The uploaded files that are ready for the knowledge. Where the knowledge
  // takes nothing, none is offered.
  const offered = useMemo(() => uploadOffer(uploaded, state.fileAssets, knowledge), [knowledge, state.fileAssets, uploaded])
  const readyUploads = knowledgeTakes ? offered.fileIds : NO_FILES
  // An upload of which nothing is left to offer is done with: its files went
  // into an index by another way, or none of them can.
  const uploadSettled = uploaded.length > 0 && !offered.waiting && offered.fileIds.length === 0
  useEffect(() => {
    if (uploadSettled) setUploaded(() => NO_FILES)
  }, [setUploaded, uploadSettled])
  const collectionEntries: LevelEntry[] = useMemo(
    () => railCollections.map((collection) => ({
      count: assets.filter((asset) => asset.sectionId === collection.id).length,
      deletionError: collection.deletionError,
      deletionOperationId: collection.deletionOperationId,
      id: collection.id,
      lifecycleStatus: collection.lifecycleStatus,
      own: collection.kind === 'custom',
      title: collection.title,
    })),
    [assets, railCollections],
  )
  const openSectionId = active.kind === 'collection' ? active.sectionId : null
  const groupEntries: LevelEntry[] = useMemo(
    () => groups
      .filter((group) => group.sectionId === openSectionId)
      .map((group) => ({
        count: assets.filter((asset) => asset.groupId === group.id).length,
        deletionError: group.deletionError,
        deletionOperationId: group.deletionOperationId,
        id: group.id,
        lifecycleStatus: group.lifecycleStatus,
        mention: groupMentions.get(group.id),
        own: true,
        title: group.title,
      })),
    [assets, groupMentions, groups, openSectionId],
  )
  const activeCollection = active.kind === 'collection' ? sections.find((section) => section.id === active.sectionId) ?? null : null
  const uploadBlocked = active.kind === 'collection' && activeCollection?.lifecycleStatus !== undefined
    && activeCollection.lifecycleStatus !== 'active'
  // An empty page of files offers its own button to upload in its middle;
  // the head leaves its button out meanwhile, so there is one.
  const filesEmpty = (active.kind === 'all' || active.kind === 'collection') && levelFiles.length === 0 && !q
  const deletionNotice = deletionApi.error || deletionApi.observationStopped
    ? `${t.fileLibrary.deletionStatusUnavailable}: ${
        deletionApi.observationStopped ? t.common.observationStopped(deletionApi.error) : deletionApi.error
      }`
    : null

  // The collection of the server whose sheet lies beside the cards. Without
  // knowledge on a server there is none to open.
  const openCollection = active.kind === 'server-collection' && knowledgeSync ? activeServerCollection : null
  // The cards of the knowledge: each index with where its files come from
  // and how it stands.
  const knowledgeIndexes: KnowledgeIndexEntry[] = indexes.map((index) => {
    const members = vectorIndexMembersResolved(state, index.id)
    return {
      changedAt: index.updatedAt,
      condition: indexCondition(index, state.indexingJobs[index.id]),
      files: members.length,
      id: index.id,
      sources: indexSources(members.map((member) => member.asset), sectionTitle),
      title: index.title,
    }
  })
  // The files of the open index, each with how it stands in it.
  const indexSheetMembers: IndexMemberEntry[] = activeIndex
    ? allIndexMembers.map(({ asset, member }) => ({
        asset,
        condition: memberCondition({
          asset,
          contextOmitted: member.serverDocumentId ? indexContextOmissions.get(member.serverDocumentId) : undefined,
          inRun: memberInRun(asset.id),
          job: memberJobProgress(asset.id),
          live: memberLiveProgress(asset.id),
          removal: indexRemovalFor(activeIndex.id, asset.id, member.serverDocumentId),
          state: member.state,
        }),
        place: sectionTitle(asset.sectionId),
      }))
    : []
  /** Closes the sheet of the open index; the cards stay as they are. */
  const closeIndex = () => {
    setActive({ kind: 'all' })
    setWantsKnowledge(true)
    setPickerIndexId(null)
  }
  /** Closes the sheet of the open collection: back to the sheet of the index
   * it was opened from, or else to the cards as they are. */
  const closeCollection = () => {
    if (active.kind === 'server-collection' && active.fromIndexId) {
      setActive({ indexId: active.fromIndexId, kind: 'index' })
      return
    }
    setActive({ kind: 'all' })
    setWantsKnowledge(true)
  }

  // A sheet lies beside the cards and leaves the search that narrows them
  // alone; a long index or collection has a search of its own.
  function selectActiveTarget(target: ActiveTarget) {
    setActive(target)
    if (target.kind === 'index' || target.kind === 'server-collection') setWantsKnowledge(true)
  }

  /** Opens an index in the sheet beside the cards, as its card does. */
  const openIndex = (indexId: string) => {
    if (pickerIndexId !== indexId) setPickerIndexId(null)
    setCreating(false)
    selectActiveTarget({ indexId, kind: 'index' })
  }

  /** Opens a collection of the server in the sheet beside the cards, as its
   * card does. */
  const openServerCollection = (collectionId: string) => {
    setCreating(false)
    selectActiveTarget({ collectionId, kind: 'server-collection' })
  }

  // What another part of the app asked this page to show, such as the
  // search: a file in its sheet, an index or a collection of the server in
  // its sheet as its card opens it, the sheet that creates an index, or files
  // to take in as the page's own button would. While the open collection of
  // files is being deleted, or its deletion failed, that button is closed,
  // and the page asks where the files go.
  const request = usePlaceRequest('database')
  useEffect(() => {
    if (!request || !takePlaceRequest('database', request)) return
    if (request.kind === 'file') {
      chooseTab('files')
      openFile(request.id)
    } else if (request.kind === 'index') {
      closeFile()
      openIndex(request.id)
    } else if (request.kind === 'server-collection') {
      closeFile()
      openServerCollection(request.id)
    } else if (request.kind === 'create-index') {
      handleNewIndex()
    } else if (request.kind === 'upload') {
      chooseTab('files')
      takeFiles([...request.files], uploadBlocked ? null : hereTarget)
    }
  }, [request])

  return (
    <SheetLayout className="h-[calc(100svh-var(--frame-top))] bg-background" data-resources data-resources-tab={tab}>
      <input
        className="hidden"
        multiple
        onChange={(event) => {
          const resumeAssetId = resumeUploadAssetIdRef.current
          resumeUploadAssetIdRef.current = null
          const selected = Array.from(event.target.files ?? [])
          if (resumeAssetId && selected[0]) {
            resumeUploadWithFile(resumeAssetId, selected[0])
          } else {
            takeFiles(selected, targetRef.current)
          }
          event.target.value = ''
        }}
        ref={fileInputRef}
        type="file"
      />

      <SheetBeside className="inqtrix-selection-place flex flex-col">
        {/* The whole page takes files dropped from outside and says where
            they will go. */}
        <Dropzone
          className="flex min-h-0 flex-1 flex-col"
          disabled={tab !== 'files' || uploadBlocked}
          label={dropLabel}
          onFiles={takeFiles}
        >
        <PageHead>
          <PageTitle>{t.fileLibrary.title}</PageTitle>
          {/* The switch stands beside the page's name where there is room,
              and in a row of its own below the head where there is none. */}
          <div className="narrow-place:hidden midsize-place:hidden">
            <Segmented label={t.resources.tabs} onChange={chooseTab} options={tabOptions} value={tab} />
          </div>
          <PageHeadActions>
            <PageSearch
              clearLabel={t.common.clearSearch}
              label={tab === 'files' ? t.resources.search : t.resources.searchKnowledge}
              onChange={setQuery}
              placeholder={tab === 'files' ? t.resources.search : t.resources.searchKnowledge}
              value={query}
            />
            {tab === 'files' ? (
              <>
                <span aria-label={t.resources.view} className="flex items-center gap-0.5" data-files-view role="group">
                  <Button
                    aria-label={t.resources.viewList}
                    aria-pressed={view === 'list'}
                    className={cn(view === 'list' && 'bg-accent text-foreground')}
                    onClick={() => setView('list')}
                    size="icon"
                    type="button"
                    variant="ghost"
                  >
                    <List />
                  </Button>
                  <Button
                    aria-label={t.resources.viewTiles}
                    aria-pressed={view === 'grid'}
                    className={cn(view === 'grid' && 'bg-accent text-foreground')}
                    onClick={() => setView('grid')}
                    size="icon"
                    type="button"
                    variant="ghost"
                  >
                    <LayoutGrid />
                  </Button>
                </span>
                {filesEmpty ? null : (
                  <Button data-files-upload disabled={uploadBlocked} onClick={() => openUpload(hereTarget)} type="button">
                    <Upload />
                    <span className="narrow-place:sr-only">{t.fileLibrary.upload}</span>
                  </Button>
                )}
              </>
            ) : null}
          </PageHeadActions>
        </PageHead>
        <div className="inqtrix-page-column hidden pb-2 narrow-place:flex midsize-place:flex">
          <Segmented label={t.resources.tabs} onChange={chooseTab} options={tabOptions} value={tab} />
        </div>

        {tab === 'files' ? (
          <FilesPane
            asks={paneAsks}
            canRetryUpload={canRetryUpload}
            collections={collectionEntries}
            deletionNotice={deletionNotice}
            uploadRefusal={(
              <UploadRefusal
                className="inqtrix-page-column mb-2"
                onDismiss={() => setRefusedUpload(null)}
                refused={refusedUpload}
              />
            )}
            files={levelFiles}
            groups={groupEntries}
            hint={readyUploads.length > 0 ? (
              // Any answer puts the offer away: it is made once per upload.
              <UploadHint
                count={readyUploads.length}
                onAdd={(indexId) => {
                  addToIndex(indexId, readyUploads)
                  setUploaded(() => NO_FILES)
                }}
                onLater={() => setUploaded(() => NO_FILES)}
                onNew={() => {
                  handleNewIndex(readyUploads)
                  setUploaded(() => NO_FILES)
                }}
                targets={knowledgeTargets(indexes, readyUploads)}
              />
            ) : null}
            knowledge={knowledge}
            level={active.kind === 'collection' ? active : { kind: 'all' }}
            moveTargets={moveTargets}
            onClearSelection={clearSelection}
            onDeleteCollection={(sectionId) => {
              const fileIds = assetsInSection(sectionId).map((asset) => asset.id)
              fileIds.forEach((fileId) => activeUploadRegistry.delete(fileId))
              fileIds.forEach((fileId) => uploadNeedsBytesRef.current.delete(fileId))
              void deletionApi.startSection(sectionId, fileIds).catch(() => undefined)
            }}
            onDeleteFile={deleteFile}
            onDeleteGroup={(groupId) => {
              void deletionApi.startGroup(groupId).catch(() => undefined)
            }}
            onDeleteSelected={deleteSelected}
            onDropFile={moveFile}
            onLevel={setActive}
            onMoveFile={moveFile}
            onNewCollection={handleNewCollection}
            onNewGroup={(sectionId, title) => dispatch({ sectionId, title, type: 'createFileGroup' })}
            onOpenFile={openFile}
            onRenameCollection={(sectionId, title) => dispatch({ sectionId, title, type: 'renameFileLibrarySection' })}
            onRenameFile={renameFile}
            onRenameGroup={(groupId, title) => dispatch({ groupId, title, type: 'renameFileGroup' })}
            onRetryDeletion={(operationId) => {
              void deletionApi.retry(operationId).catch(() => undefined)
            }}
            onRetryUpload={retryUpload}
            onSelectAll={selectAllVisible}
            onSort={setSort}
            onToggleSelect={toggleSelect}
            onUpload={() => openUpload(hereTarget)}
            uploadBlocked={uploadBlocked}
            openFileId={previewAssetId}
            placeOf={breadcrumbFor}
            searching={Boolean(q)}
            selectedIds={selectedIds}
            selectionAsk={{ deleteSelection: askDeleteSelection, onDone: () => setAskDeleteSelection(false) }}
            sort={sort}
            storageBytes={storageTotalBytes}
            view={view}
          />
        ) : (
          <div className="flex min-h-0 min-w-0 flex-1 flex-col" data-knowledge="cards">
            <KnowledgePane
              embeddingQuota={embeddingQuota}
              indexes={knowledgeIndexes}
              creating={creating}
              onNewIndex={() => handleNewIndex()}
              onOpenIndex={openIndex}
              onOpenShared={openServerCollection}
              // A collection opened from the sheet of an index is the
              // storage of that index: its card stays marked.
              openIndexId={activeIndex?.id ?? (active.kind === 'server-collection' ? active.fromIndexId ?? null : null)}
              openSharedId={active.kind === 'server-collection' && !active.fromIndexId ? active.collectionId : null}
              onPrefetchShared={knowledgeSync
                ? (collectionId) => {
                    void prefetchServerCollectionDocuments(
                      collectionId,
                      knowledgeSync,
                      deletionScopeKey,
                    ).catch(() => undefined)
                  }
                : undefined}
              query={query}
              shared={railServerCollections.map((collection) => ({
                access: collection.access,
                documents: collection.document_count,
                id: collection.id,
                title: collection.name,
              }))}
              unavailable={
                knowledgeUnavailableReason === null
                  ? null
                  : {
                      label: knowledgeUnavailableLabel(knowledgeUnavailableReason, t),
                      says: knowledgeUnavailableSays(knowledgeUnavailableReason, t),
                    }
              }
            />
          </div>
        )}
        </Dropzone>

        <SelectionBar
          clearLabel={t.fileLibrary.clearSelection}
          label={fill(t.fileLibrary.selectedCount, { count: String(selectedIds.size) })}
          onClear={clearSelection}
          open={tab === 'files' && selectionActive}
        >
          {knowledgeTakes ? (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <SelectionBarAction data-selection-knowledge>
                  <Layers aria-hidden />
                  {t.resources.toKnowledge}
                </SelectionBarAction>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="center" className="max-h-72 overflow-y-auto" side="top">
                <KnowledgeTargetItems
                  onAdd={(indexId) => {
                    addToIndex(indexId, [...selectedIds])
                    clearSelection()
                  }}
                  onNew={() => handleNewIndex([...selectedIds])}
                  targets={knowledgeTargets(indexes, [...selectedIds])}
                />
              </DropdownMenuContent>
            </DropdownMenu>
          ) : null}
          {moveTargets.length > 0 ? (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <SelectionBarAction data-selection-move>
                  <FolderInput aria-hidden />
                  {t.fileLibrary.move}
                </SelectionBarAction>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="center" className="max-h-72 overflow-y-auto" side="top">
                {moveTargets.map((target) => (
                  <DropdownMenuItem key={target.key} onSelect={() => moveSelected(target.sectionId, target.groupId)}>
                    {target.label}
                  </DropdownMenuItem>
                ))}
              </DropdownMenuContent>
            </DropdownMenu>
          ) : null}
          <SelectionBarAction data-selection-delete onClick={() => setAskDeleteSelection(true)}>
            <Trash2 aria-hidden />
            {t.common.delete}
          </SelectionBarAction>
        </SelectionBar>
      </SheetBeside>
      <Sheet
        labelledBy={fileTitleId}
        name="file"
        onClose={closeFile}
        open={tab === 'files' && previewAsset !== null && !previewGone}
        resizeLabel={t.common.resizeSheet}
        subject={previewAsset?.id}
        width={FILE_SHEET_REM}
      >
        {previewAsset ? (
          <FileSheet
            // A sheet starts afresh with every file: the view it showed and
            // what it had copied do not carry over.
            key={previewAsset.id}
            asset={previewAsset}
            downloadFailed={downloadFailed}
            knowledge={knowledge.get(previewAsset.id) ?? NOT_IN_KNOWLEDGE}
            load={loadOriginal}
            moveTargets={moveTargets}
            onClose={closeFile}
            onDelete={() => paneAsks.current?.deleteFile(previewAsset)}
            onDownload={downloadOriginal}
            onLarge={() => setLargeOpen(true)}
            onMove={(sectionId, groupId) => moveFile(previewAsset.id, sectionId, groupId)}
            onRename={() => paneAsks.current?.renameFile(previewAsset)}
            options={fileApiOptions}
            place={breadcrumbFor(previewAsset)}
            titleId={fileTitleId}
            toKnowledge={knowledgeTakes
              ? {
                  onAdd: (indexId) => addToIndex(indexId, [previewAsset.id]),
                  onNew: () => handleNewIndex([previewAsset.id]),
                  targets: knowledgeTargets(indexes, [previewAsset.id]),
                }
              : undefined}
            way={fileWay(previewAsset)}
          />
        ) : null}
      </Sheet>
      <Sheet
        labelledBy={indexTitleId}
        name="index"
        onClose={creating ? () => setCreating(false) : openCollection ? closeCollection : closeIndex}
        open={creating || activeIndex !== null || openCollection !== null}
        resizeLabel={t.common.resizeSheet}
        subject={creating ? 'create' : activeIndex?.id ?? openCollection?.id}
        width={FILE_SHEET_REM}
      >
        {creating ? (
          <IndexCreate
            choice={{ files: assets, groups, sections: railCollections }}
            embedModels={embedModels}
            embeddingQuota={embeddingQuota}
            onClose={() => setCreating(false)}
            onCreate={createIndex}
            onUpload={() => openUpload({ groupId: null, sectionId: temporarySectionId })}
            presetFileIds={createPreset}
            serverBacked={knowledgeSync !== null}
            serverFeatureLabels={serverFeatureLabels}
            titleId={indexTitleId}
          />
        ) : activeIndex ? (
          <IndexSheet
            // A sheet starts afresh with every index: the row it had open and
            // what it searched for do not carry over.
            key={activeIndex.id}
            actionError={indexActionError?.indexId === activeIndex.id ? indexActionError.message : deletionNotice}
            adding={pickerIndexId === activeIndex.id}
            choice={{ files: assets, groups, sections: railCollections }}
            condition={indexCondition(activeIndex, activeIndexJob)}
            contextualRetrievalEnabled={contextualRetrievalEnabled}
            deleting={deletingIndexIds.has(activeIndex.id)}
            embedModels={embedModels}
            embeddingQuota={embeddingQuota}
            index={activeIndex}
            live={activeIndexJob ?? null}
            members={indexSheetMembers}
            onAdd={(fileIds) => {
              addToIndex(activeIndex.id, fileIds)
              setPickerIndexId(null)
            }}
            onAddFiles={() => setPickerIndexId(activeIndex.id)}
            onCancelAdd={() => setPickerIndexId(null)}
            onCancel={() => handleCancelReindex(activeIndex.id)}
            onClose={closeIndex}
            onDelete={() => deleteIndex(activeIndex.id)}
            onIndexMember={activeIndexCanIncrementalIndex ? (fileId) => triggerReindex(activeIndex.id, fileId) : undefined}
            onModel={(model) => {
              const descriptor = embedModels.find((entry) => entry.id === model)
              dispatch({ dims: descriptor?.dims, indexId: activeIndex.id, model, type: 'setVectorIndexModel' })
            }}
            onOpenServerCollection={
              activeIndexCollection
                ? () => setActive({
                    collectionId: activeIndexCollection.id,
                    fromIndexId: activeIndex.id,
                    kind: 'server-collection',
                  })
                : undefined
            }
            onReindex={() => triggerReindex(activeIndex.id)}
            onRemoveMember={removeMember}
            onRename={(title) => dispatch({ indexId: activeIndex.id, title, type: 'renameVectorIndex' })}
            onResume={() => handleResumeReindex(activeIndex.id)}
            onResumeRaw={() => handleResumeRawReindex(activeIndex.id)}
            onRetryDelete={
              indexActionError?.indexId === activeIndex.id && indexActionError.operationId
                ? () => {
                    const operationId = indexActionError.operationId!
                    setDeletingIndexIds((current) => new Set(current).add(activeIndex.id))
                    setIndexActionError(null)
                    void deletionApi.retry(operationId).catch((error: unknown) => {
                      setIndexActionError({
                        indexId: activeIndex.id,
                        message: error instanceof Error ? error.message : String(error),
                        operationId,
                      })
                    })
                  }
                : undefined
            }
            onRetryMemberRemoval={(fileId) => retryMemberRemoval(
              fileId,
              activeIndex.members.find((member) => member.fileId === fileId)?.serverDocumentId,
            )}
            onShare={
              activeIndexCollection && activeIndexCollection.access.mode === 'owner' && onShareServerCollection
                ? () => onShareServerCollection(activeIndexCollection)
                : undefined
            }
            onUpload={() => openUpload({ groupId: null, indexId: activeIndex.id, sectionId: temporarySectionId })}
            recoveryPending={activeIndexJob ? reindexRecoveryPending[activeIndexJob.jobId] ?? null : null}
            sections={indexVectorCount(allIndexMembers)}
            serverBacked={knowledgeSync !== null}
            serverFeatureLabels={serverFeatureLabels}
            titleId={indexTitleId}
            unavailableReason={knowledgeUnavailableReason}
          />
        ) : openCollection && knowledgeSync ? (
          <ServerCollectionSheet
            // A sheet starts afresh with every collection, as with every index.
            key={openCollection.id}
            actionError={deletionNotice}
            assets={assets}
            cacheScopeKey={deletionScopeKey}
            choice={{ files: assets, groups, sections: railCollections }}
            collection={openCollection}
            deletionOperations={deletionApi.operations}
            ensureAssetBodiesLoaded={ensureAssetBodiesLoaded}
            job={serverJobs[openCollection.id] ?? null}
            knowledgeSync={knowledgeSync}
            modelLabel={embedModels.find((entry) => entry.id === openCollection.embedding_model)?.label}
            onCancelReindex={async (jobId) => {
              setServerJobs((current) => ({
                ...current,
                [openCollection.id]: {
                  ...current[openCollection.id],
                  status: 'cancelling',
                },
              }))
              await cancelReindex(jobId)
            }}
            onClose={closeCollection}
            onCollectionDeleted={() => {
              const localIndexId = localIndexIdForCollection(openCollection.id)
              if (localIndexId && assetDeletionApiOptions) {
                selectActiveTarget({ indexId: localIndexId, kind: 'index' })
                deleteIndex(localIndexId)
              } else {
                selectActiveTarget({ kind: 'all' })
              }
            }}
            onCollectionMutated={() => void onRefreshServerCollections?.()}
            onDeleteCollection={deletionApi.startKnowledgeCollection}
            onDeleteDocument={deletionApi.startKnowledgeDocument}
            onRetryDeletion={deletionApi.retry}
            onResumeReindex={async (jobId) => {
              await requestReindexRecovery(jobId, 'resume')
            }}
            onResumeRawReindex={async (jobId) => {
              await requestReindexRecovery(jobId, 'raw')
            }}
            onShare={
              openCollection.access.mode === 'owner' && onShareServerCollection
                ? () => onShareServerCollection(openCollection)
                : undefined
            }
            onStartReindex={async (collectionId) => {
              await startReindex(collectionId)
            }}
            recoveryPending={
              serverJobs[openCollection.id]
                ? reindexRecoveryPending[serverJobs[openCollection.id].jobId] ?? null
                : null
            }
            refreshToken={serverCollectionsRefreshToken}
            titleId={indexTitleId}
          />
        ) : null}
      </Sheet>
      <Dialog
        closeLabel={t.common.close}
        footer={<Button onClick={() => setPlacing(null)} type="button" variant="ghost">{t.common.cancel}</Button>}
        onClose={() => setPlacing(null)}
        open={placing !== null}
        title={countLabel(placingCount.current, t.resources.placeTitleOne, t.resources.placeTitle)}
      >
        <p className="t-body text-foreground">
          {countLabel(placingCount.current, t.resources.placeBodyOne, t.resources.placeBody)}
        </p>
        <div className="mt-3 flex flex-col gap-0.5" data-place-targets>
          {moveTargets.map((target) => (
            <Button
              className="justify-start"
              data-place-target
              key={target.key}
              onClick={() => {
                const files = placing
                setPlacing(null)
                if (files) void ingestInto(files, { groupId: target.groupId, sectionId: target.sectionId })
              }}
              type="button"
              variant="ghost"
            >
              <Folder aria-hidden className="text-muted-foreground" />
              {target.label}
            </Button>
          ))}
        </div>
      </Dialog>
      {previewAsset ? (
        <FileWindow
          asset={previewAsset}
          load={loadOriginal}
          onClose={() => setLargeOpen(false)}
          onDownload={downloadOriginal}
          open={largeOpen}
          options={fileApiOptions}
        />
      ) : null}
    </SheetLayout>
  )
}
