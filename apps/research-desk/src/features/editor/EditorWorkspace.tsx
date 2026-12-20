import {
  useCallback,
  useDeferredValue,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  type Dispatch,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type RefObject,
  type ReactNode,
} from 'react'
import type { Editor } from '@tiptap/react'
import { createSecureUuid, EDITOR_SCHEMA_VERSION } from '@inqtrix/editor-schema'
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import {
  StructuralLoadBoundary,
  type StructuralLoadPhase,
  type StructuralVisibilityChange,
  useStructuralRenderBlocker,
} from '@/motion/StructuralLoadBoundary'
import { Skeleton } from '@/components/ui/skeleton'
import {
  buildLoginUrl,
  enableEditorDocumentCollaboration,
} from '@/api/inqtrixClient'
import {
  AlertTriangle,
  Anchor,
  Bold,
  BookOpen,
  Check,
  Code2,
  Crosshair,
  Eye,
  FileDown,
  FilePlus,
  FileText,
  Folder,
  FolderOpen,
  FolderPlus,
  FoldVertical,
  Info,
  LoaderCircle,
  LockKeyhole,
  MessageSquareText,
  MessagesSquare,
  MoreHorizontal,
  PanelBottomClose,
  PanelBottomOpen,
  Paperclip,
  PencilLine,
  Pin,
  PinOff,
  Redo2,
  RefreshCw,
  SendHorizontal,
  Scale,
  Sparkles,
  Share2,
  SquarePen,
  Trash2,
  Undo2,
  UnfoldVertical,
  Users,
  X,
} from '@/components/icons'
import { Button } from '@/components/ui/button'
import { AnimatedPanelBody, AnimatedResizableHandle } from '@/components/ui/animated-panel'
import { useAnimatedResizablePanelCollapse } from '@/components/ui/animated-panel-motion'
import { ResizablePanel, ResizablePanelGroup } from '@/components/ui/resizable'
import { PanelToggle } from '@/components/ui/panel-toggle'
import { useFrameNewAction } from '@/features/researchDesk/frame/frameSidebarSlot'
import { useEditorListBridge } from './editorListBridge'
import { EditorOutlineSection } from './EditorOutlineSection'
import { ResponsiveSidePanel } from '@/components/ui/responsive-side-panel'
import { EmptyState } from '@/components/ui/empty-state'
import { ComposerDisclosureHint } from '@/features/composer/ComposerDisclosureHint'
import { ComposerIconButton } from '@/features/composer/ComposerIconButton'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuShortcut,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  EXPLORER_SECTION_REVEAL_STEP,
  ExplorerBranch,
  ExplorerFolderRow,
  ExplorerFolderToggle,
  ExplorerHistoryRow,
  ExplorerHistoryTitleInput,
  ExplorerRevealControls,
  ExplorerRowIcon,
  ExplorerRunningIndicator,
  ExplorerListHead,
  ExplorerSectionLabel,
  isExplorerActionTarget,
  isPastExplorerDragThreshold,
} from '@/components/ui/explorer-list'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Textarea } from '@/components/ui/textarea'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { ComposerStopButton } from '@/features/composer/ComposerStopButton'
import {
  assetIdsFromChatRefs,
  chatAttachmentChipsFromRefs,
  chatAttachmentsFromRefs,
  chatContextRefKey,
  chatRuleOptions,
  dedupeChatContextRefs,
  editorCommentsForDocument,
  fileGroupMentionOptions,
  fileMentionOptions,
  projectFileAssets,
  selectedEditorDocument,
  type ChatAttachmentChipModel,
  type ChatRuleOption,
  type CompletedReportOption,
  type FileGroupMentionOption,
  type FileMentionOption,
} from '@/features/project/selectors'
import type {
  ChatModelOption,
  ModelCatalogEntry,
  ChatModelTier,
  InqtrixCapabilities,
  NodeModelResolution,
} from '@/features/researchRuns/types'
import { ModelTierPicker } from '@/features/researchRuns/ModelTierPicker'
import { ContextTokenMeter } from '@/features/composer/ContextTokenMeter'
import { QuotaMeter } from '@/features/quota/QuotaMeter'
import {
  buildContextTokenModel,
  estimateTokensFromText,
  type ContextCategoryInput,
} from '@/features/files/contextTokens'
import type {
  ChatContextReferenceRecord,
  FileAssetBodyLoadState,
  EditorCommentAnchorRecord,
  EditorCommentThreadRecord,
  EditorDocumentRecord,
  EditorDocumentRecoveryReason,
  FileAssetRecord,
  EditorFolderRecord,
  EditorSuggestionRecord,
  ProjectState,
} from '@/features/project/types'
import type { ResearchDeskAction } from '@/features/researchDesk/state'
import { sharePermissionLabel } from '@/features/sharing/shareModel'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { ExplorerSortMenu } from '@/features/project/ExplorerSortMenu'
import { Dialog } from '@/components/ui/dialog'
import { menuPlaceBelow, PointerMenu, type MenuPlace } from '@/components/ui/pointer-menu'
import { orderPinnedExplorerItems, sortExplorerFolders, sortExplorerItems } from '@/features/project/explorerSort'
import type { ExplorerSortMode } from '@/features/project/explorerSort'
import { useMediaQuery } from '@/features/researchDesk/hooks/useMediaQuery'
import { fromWidth } from '@/styles/breakpoints'
import { cn } from '@/lib/utils'
import {
  MarkdownEditorSurface,
  collaborationSurfaceAcceptsLocalEdits,
  isCollaborationSurfaceBound,
  isCollaborationSurfaceSynced,
} from './core/MarkdownEditorSurface'
import {
  canRunEditorHistoryCommand,
  runEditorHistoryCommand,
} from './core/editorHistoryCommands'
import {
  editorForSurfaceIdentity,
  updateEditorSurfaceRegistration,
  type EditorSurfaceIdentity,
  type EditorSurfaceRegistration,
} from './core/editorSurfaceRegistration'
import { isAuthoredComment } from './commentKinds'
import { editorConflictCopyNotice, editorCopy, type EditorCopy } from './editorCopy'
import { escapeCssIdentifier } from './editorDom'
import { suggestionDiffPlan } from './suggestionDiff'
import { resizeTextareaToRows } from '@/features/composer/textareaAutosize'
import {
  TextImproveButton,
  TextImproveFloatingLayer,
  useTextImprovement,
  type TextImprovementApiOptions,
} from '@/features/textImprove'
import {
  handedOverDiscussions,
  useHandedOverDiscussions,
  type HandedOverDiscussion,
} from './assistantHandoff'
import { EditorDocumentChangesSection } from './EditorDocumentChangesSection'
import { EditorInstructionFeedbackCard } from './EditorInstructionFeedbackCard'
import { SuggestionErrorLine } from './SuggestionErrorLine'
import {
  beginEditorCollaborationAuthorityGuard,
  editorCollaborationActionDisabledReason,
  useEditorSuggestions,
  type CollaborationSuggestionPublication,
  type EditorInstructionFeedback,
} from './useEditorSuggestions'
import {
  type MentionCategoryLabels,
  type MentionSources,
} from '@/features/composer/mention'
import { ContextChipLegend } from '@/features/composer/ContextChipLegend'
import { MentionComposer, type MentionComposerHandle } from '@/features/composer/MentionComposer'
import { improvedMentionText, type LabelResolver } from '@/features/composer/mentionDoc'
import { moveItem } from '@/features/composer/reorder'
import { Dropzone } from '@/features/files/Dropzone'
import {
  createFileAssetPlaceholders,
  runFileIngestPipeline,
  type FileUploadRegistry,
  type ServerFileUpload,
  uploadBindingForRecord,
} from '@/features/files/ingest'
import { splitByUploadLimit, UploadRefusal, type RefusedUpload } from '@/features/fileLibrary'
import { createDefaultFileParser } from '@/features/files/parsing'
import { temporaryFileSectionId } from '@/features/files/sections'
import { COLLABORATION_NOTICES } from './collaborationNotices'
import {
  CollaborationEditRefusalLine,
  CollaborationRecoveryCopyNotice,
  CollaborationRejectionBar,
  downloadCollaborationBackup,
  replacedGenerationRecoveryCopy,
} from './CollaborationNoticeBars'
import {
  collaborationDocumentLifecycleHasUnconfirmedChanges,
  retireCollaborationDocumentLifecycle,
  useCollaborationDocument,
} from './useCollaborationDocument'
import {
  clearCollaborationCommentDrafts,
  useCollaborationComments,
} from './useCollaborationComments'
import {
  EditorCollaborationStatus,
  EditorInspector,
  EditorWriteModeControl,
} from './inspector/EditorInspector'
import { EditorTopBarLayout } from './inspector/EditorTopBarLayout'
import {
  TemplateExportError,
  templateExportErrorText,
  templateExportNoticeText,
} from './export/templateExportMessages'
import {
  CollaborationActivationDialog,
  collaborationActivationConflictError,
  collaborationActivationFallbackError,
} from './inspector/CollaborationActivationDialog'
import {
  useInspectorCollaborationActivity,
  useInspectorCollaborationSnapshot,
  useInspectorOpenSuggestionIds,
} from './inspector/collaborationAdapter'
import {
  applyCollaborationEditorPolicy,
  collaborationEditorPolicyUpdate,
  type CollaborationEditorPolicyInput,
} from './inspector/editorPolicy'
import {
  resolveEditorCollaborationAnchor,
  resolveCollaborationCommentAnchorWithStatus,
  serializeEditorCollaborationAnchor,
  serializeCollaborationCommentAnchor,
} from './inspector/relativeAnchors'
import { TeamCommentsPanel } from './inspector/TeamCommentsPanel'
import {
  effectiveEditorWriteMode,
  filterInspectorChanges,
  buildEditorCollaborationStatusModel,
  COLLABORATION_CHANGES_UNREADABLE_COPY,
  localizeCollaborationEditRefusal,
  localizeEditorCollaborationNotice,
  beginCollaborationPublicationFocus,
  consumeCollaborationPublicationFocus,
  isCollaborationPublicationFocusCurrent,
  pendingCollaborationPublicationFocusForDocument,
  registerCollaborationPublicationFocus,
  editorDocumentRailCapabilities,
  editorDocumentRowKind,
  isOwnedEditorDocument,
  partitionEditorDocumentsByAccess,
  surfaceDocumentId,
  type EditorChangesView,
  type EditorCollaborationStatusModel,
  type EditorInspectorTab,
  type InspectorHistoryFilters,
  type InspectorOpenFilters,
} from './inspector/model'
import {
  serializeEditorFinalProjectionMarkdown,
  serializeEditorMarkdown,
  type CollaborationReviewDisplay,
} from './tiptap'
import {
  collaborationProjectionController,
  confirmedProjectionFallback,
  decideCollaborationPatchesAfterBarrier,
  flushCollaborationProjectionBarrier,
  type CollaborationProjectionController,
} from './collaborationProjection'
import { persistCollaborationDiffAnchor } from './collaborationDiffAnchor'
import { resolveMaterializedAnchor } from './anchoring'
import type {
  EditorConflictCopy,
  EditorDocumentBodyHydration,
  EditorDocumentMergeOutcome,
  EditorDocumentPushOutcome,
} from './useEditorHistoryApi'
import { readerError } from '@/api/requestErrorText'
import { formatTimeOfDay, intlLocale } from '@/lib/time'
import { fill } from '@/i18n/fill'
import { translations } from '@/i18n/translations'
import { requestNewDocumentFocus, takeNewDocumentFocus } from './newDocumentFocus'

type EditorWorkspaceProps = {
  apiKey?: string
  /** The conflict copies of this session (from the sync hook): a copy
   * keeps this tab's version of a document when it could not be merged
   * with a version saved elsewhere. */
  conflictCopies: readonly EditorConflictCopy[]
  /** Server capability manifest; forwarded to useEditorSuggestions so the
   * client editor-run abort tracks the server wait. */
  capabilities: InqtrixCapabilities | null
  chatModelOptions: ChatModelOption[]
  chatModelOptionsStatus: 'available' | 'missing' | 'unresolved'
  chatModelCatalog?: ModelCatalogEntry[]
  defaultChatModel: NodeModelResolution | null
  dispatch: Dispatch<ResearchDeskAction>
  /** Authoritative body state from the persistence owner. Tiptap readiness is
   * combined with it locally before the structural boundary may publish. */
  documentBodyHydration: EditorDocumentBodyHydration
  /** Shared, idempotent body loader used by pointer/focus intent and open. */
  prefetchDocumentBody?: (
    documentId: string,
    options?: { retry?: boolean },
  ) => Promise<void>
  /** Loads attached file-asset bodies on demand before an AI run reads them,
   * so a body is fetched at use time rather than up front; forwarded to
   * useEditorSuggestions. */
  ensureAssetBodiesLoaded?: (assetIds: readonly string[]) => Promise<Map<string, string>>
  assetBodyLoadStates?: Readonly<Record<string, FileAssetBodyLoadState>>
  /** Persist the target hierarchy before a bound original-file upload. */
  ensureUploadTarget?: (sectionId: string, groupId: string | null) => Promise<boolean>
  /** Shared bound upload service used by chat, editor, and the file library. */
  serverFileUpload?: ServerFileUpload
  /** The size the server takes at most for one file; a larger attachment
   * never starts on its way. Absent: no limit is known. */
  uploadLimitBytes?: number
  /** Session-local File handles shared across upload entry points so changing
   * desks does not remove the explicit retry affordance. */
  uploadRegistry?: FileUploadRegistry
  /** Whether a ready upload can hand parsing to the shared server parser. */
  serverParserAvailable?: boolean
  /** Retry through the root-owned durable UploadOperation/byte registry. */
  onRetryAttachment?: (chip: ChatAttachmentChipModel) => void
  /** Starts the common background server parser after an accepted upload. */
  onAssetsIngested?: (assets: FileAssetRecord[]) => void
  /** Opens the parent-owned global ShareDialog after collaboration is active. */
  onShareDocument?: (
    document: EditorDocumentRecord,
    details: EditorDocumentDetailsSummary,
    /** `'share'` opened the dialog to grant access (it focuses the recipient
     * search); `'details'` only wants to read the document's facts. */
    intent: 'details' | 'share',
    returnFocusTarget?: HTMLElement | null,
  ) => void
  /** Pushes the document's current body to the server now and returns the
   * outcome: `saved` with the fresh server revisions, also after a concurrent
   * writer's version was merged in and saved; `merged` or `conflict` when a
   * further writer won that second save too (retry); `converted` when the
   * document was converted to collaboration elsewhere; `skipped` when
   * nothing could be pushed. Collaboration activation and accepting an agent
   * patch on the server both save first. With this wired, the share flow does
   * not depend on the GLOBAL project dirty flag — which server-synced
   * deployments never clear, so depending on it would leave the Share button
   * permanently disabled. */
  onFlushDocumentForShare?: (
    documentId: string,
  ) => Promise<EditorDocumentPushOutcome>
  /** Merges a version the server holds into a document's record by the rule
   * of the autosave's lost save; accepting an agent patch hands it the
   * server's text after the patch was applied. */
  onMergeServerDocument: (
    documentId: string,
    server: EditorDocumentRecord,
  ) => Promise<EditorDocumentMergeOutcome>
  onCollaborationControllerChange?: (
    registration: { controller: CollaborationProjectionController; documentId: string } | null,
  ) => void
  onRecoveryCaptureProviderChange?: (
    provider: EditorRecoveryCaptureProvider | null,
  ) => void
  onServerDocumentObserved?: (
    document: EditorDocumentRecord,
    provenance: 'exact_detail' | 'metadata',
  ) => void
  reportOptions: CompletedReportOption[]
  selectedModelTier: ChatModelTier | null
  state: ProjectState
  textImprovement: Omit<TextImprovementApiOptions, 'locale'>
  /** Canonical authenticated project namespace. This may differ from the
   * browser-local state.workspaceId on a new device or browser profile. */
  workspaceId: string
}

export type EditorDocumentDetailsSummary = {
  createdAt: string
  openCommentCount: number | null
  openSuggestionCount: number | null
  participantCount: number | null
  updatedAt: string
  wordCount: number
}

export type EditorRecoveryCaptureProvider = (
  documentId: string,
) => { contentMarkdown: string } | null

export function editorDocumentStructuralLoadPhase(
  activeDocumentId: string | null,
  hydration: EditorDocumentBodyHydration,
): StructuralLoadPhase {
  if (!activeDocumentId) return 'empty'
  return hydration.documentId === activeDocumentId
    ? hydration.phase
    : 'pending'
}

export type EditorIdentityPublication = {
  displayedIdentity: string
  visible: boolean
}

/** Keeps identity-owned editor chrome on the same committed document as the
 * body boundary. A hidden edge makes the retained chrome inert; only the
 * matching visible edge publishes the requested identity. Late edges from an
 * aborted document switch are ignored. */
export function advanceEditorIdentityPublication(
  current: EditorIdentityPublication,
  requestedIdentity: string,
  change: StructuralVisibilityChange,
): EditorIdentityPublication {
  if (change.identity !== requestedIdentity) return current
  if (!change.visible) {
    return current.visible ? { ...current, visible: false } : current
  }
  if (current.displayedIdentity === change.identity && current.visible) return current
  return { displayedIdentity: change.identity, visible: true }
}

function useEditorIdentityOwnedContent(identity: string, content: ReactNode) {
  const requestedRef = useRef({ content, identity })
  requestedRef.current = { content, identity }
  const displayedContentRef = useRef(content)
  const [publication, setPublication] = useState<EditorIdentityPublication>({
    displayedIdentity: identity,
    visible: false,
  })

  // Updates within the already published document (for example a title save
  // or collaboration status) stay live. A new document's chrome remains in
  // requestedRef until its body has reached the same visibility edge.
  if (publication.displayedIdentity === identity) {
    displayedContentRef.current = content
  }

  const handleVisibilityChange = useCallback((change: StructuralVisibilityChange) => {
    const requested = requestedRef.current
    if (change.identity !== requested.identity) return
    if (change.visible) displayedContentRef.current = requested.content
    setPublication((current) => advanceEditorIdentityPublication(
      current,
      requested.identity,
      change,
    ))
  }, [])

  return {
    content: displayedContentRef.current,
    inert: !publication.visible || publication.displayedIdentity !== identity,
    onVisibilityChange: handleVisibilityChange,
    visibleIdentity: publication.displayedIdentity,
  }
}

type EditorDocumentDropTarget = {
  folderId: string | null
  targetIndex: number
}

const EDITOR_COMMENTS_PANEL_ID = 'editor-comments-panel'
// The center column and the center+comments subtree of the nested resizable
// groups. The tree collapses in the OUTER group, the comments panel in the
// INNER group, so the two side panels never share one percentage space and
// fight during independent collapse.
const EDITOR_CENTER_COMMENTS_PANEL_ID = 'editor-center-comments-panel'

export default function EditorWorkspace({
  apiKey,
  assetBodyLoadStates = {},
  conflictCopies,
  capabilities,
  chatModelOptions,
  chatModelOptionsStatus,
  chatModelCatalog,
  defaultChatModel,
  dispatch,
  documentBodyHydration,
  ensureAssetBodiesLoaded,
  ensureUploadTarget,
  onCollaborationControllerChange,
  onFlushDocumentForShare,
  onMergeServerDocument,
  onRecoveryCaptureProviderChange,
  onShareDocument,
  onServerDocumentObserved,
  prefetchDocumentBody,
  onAssetsIngested,
  onRetryAttachment,
  reportOptions,
  selectedModelTier,
  serverFileUpload,
  serverParserAvailable = false,
  uploadLimitBytes,
  uploadRegistry,
  state,
  textImprovement,
  workspaceId,
}: EditorWorkspaceProps) {
  const { locale } = useLocale()
  const copy = editorCopy[locale]
  // The conflict copy that shows its comparison with the original, if any.
  const [comparingCopyId, setComparingCopyId] = useState<string | null>(null)
  const isDesktop = useMediaQuery(fromWidth('lg'))
  const activeDocument = selectedEditorDocument(state)
  // The original the open conflict copy is compared with; the comparison
  // ends when another document opens.
  const comparingWithOriginal = activeDocument && comparingCopyId === activeDocument.id
    ? conflictCopyOriginal(conflictCopies, state.editorDocuments, activeDocument.id)
    : null
  const collaborationFeatureAvailable =
    capabilities?.features.collaboration === true
  const activeDocumentIdRef = useRef(activeDocument?.id ?? null)
  activeDocumentIdRef.current = activeDocument?.id ?? null
  // Live mirror of the reducer's document map (the useEditorHistoryApi
  // pattern): async handlers re-read the CURRENT record instead of a
  // dialog-open snapshot, which the awaited work may already have superseded.
  const editorDocumentsRef = useRef(state.editorDocuments)
  editorDocumentsRef.current = state.editorDocuments
  const activeSurfaceIdentity = useMemo<EditorSurfaceIdentity | null>(() => (
    activeDocument
      ? {
          documentId: activeDocument.id,
          generation: activeDocument.collaboration?.generation ?? null,
        }
      : null
  ), [activeDocument?.collaboration?.generation, activeDocument?.id])
  const activeSurfaceKey = activeSurfaceIdentity
    ? `${activeSurfaceIdentity.documentId}:${activeSurfaceIdentity.generation ?? 'local'}`
    : 'editor:empty'
  const activeDocumentLoadPhase = editorDocumentStructuralLoadPhase(
    activeDocument?.id ?? null,
    documentBodyHydration,
  )
  const [editorRegistration, setEditorRegistration] = useState<EditorSurfaceRegistration | null>(null)
  const activeEditor = editorForSurfaceIdentity(editorRegistration, activeSurfaceIdentity)
  // A document a person just created takes the cursor as soon as its editor
  // stands, whichever place created it (newDocumentFocus.ts).
  useEffect(() => {
    if (!activeEditor || activeEditor.isDestroyed || !activeDocument || !activeEditor.isEditable) return
    if (!takeNewDocumentFocus(activeDocument)) return
    activeEditor.commands.focus('start')
  }, [activeDocument, activeEditor])
  const handleEditorReady = useCallback((editor: Editor | null) => {
    if (!activeSurfaceIdentity) return
    setEditorRegistration((current) => updateEditorSurfaceRegistration(
      current,
      activeSurfaceIdentity,
      editor,
    ))
  }, [activeSurfaceIdentity])
  const collaborationActive = activeDocument?.contentMode === 'collaboration'
  const collaborationSessionActive =
    collaborationActive && collaborationFeatureAvailable
  const collaboration = useCollaborationDocument({
    active: collaborationSessionActive,
    apiKey,
    document: activeDocument,
    workspaceId,
  })
  const teamComments = useCollaborationComments({
    active: collaborationSessionActive,
    apiKey,
    documentId: activeDocument?.id ?? null,
    eventVersion: collaboration.commentEventVersion,
    generation: activeDocument?.collaboration?.generation ?? null,
    initialRevision: activeDocument?.collaboration?.commentRevision ?? 0,
    locale,
    mentionEventVersion: collaboration.commentMentionEventVersion,
    workspaceId,
  })
  const recoverySnapshotsRef = useRef(new Map<string, RecoveryText & {
    commentDrafts: string[]
    generation: number
    locale: 'de' | 'en'
    title: string
    workspaceId: string
  }>())
  useEffect(() => {
    const documentId = activeDocument?.id
    const generation = activeDocument?.collaboration?.generation
    if (
      !documentId
      || generation === undefined
      || activeDocument.contentMode !== 'collaboration'
    ) return
    const commentDrafts = Object.values(teamComments.drafts)
      .filter((value) => value.trim().length > 0)
    if (
      !collaboration.hasUnconfirmedLocalChanges
      && commentDrafts.length === 0
    ) {
      recoverySnapshotsRef.current.delete(documentId)
      return
    }
    const known = recoverySnapshotsRef.current.get(documentId)
    const unconfirmed = collaboration.hasUnconfirmedLocalChanges
    recoverySnapshotsRef.current.set(documentId, {
      commentDrafts,
      documentMarkdown: unconfirmed ? known?.documentMarkdown || activeDocument.contentMarkdown : '',
      editor: unconfirmed
        ? activeEditor && !activeEditor.isDestroyed ? activeEditor : known?.editor ?? null
        : null,
      generation,
      locale,
      title: activeDocument.title,
      workspaceId,
    })
  }, [
    activeDocument,
    activeEditor,
    collaboration,
    locale,
    teamComments.drafts,
    workspaceId,
  ])
  useEffect(() => {
    if (activeEditor) trackRecoveryTextOfEditor(recoverySnapshotsRef.current, activeEditor)
  }, [activeEditor])
  const consumeRecoveryCapture = useCallback<EditorRecoveryCaptureProvider>((
    documentId,
  ) => {
    const snapshot = recoverySnapshotsRef.current.get(documentId)
    if (!snapshot) return null
    recoverySnapshotsRef.current.delete(documentId)
    const hasUnconfirmedDocumentChanges =
      collaborationDocumentLifecycleHasUnconfirmedChanges({
        documentId,
        generation: snapshot.generation,
        workspaceId: snapshot.workspaceId,
      })
    if (
      !hasUnconfirmedDocumentChanges
      && snapshot.commentDrafts.length === 0
    ) return null
    clearCollaborationCommentDrafts({
      documentId,
      generation: snapshot.generation,
      workspaceId: snapshot.workspaceId,
    })
    retireCollaborationDocumentLifecycle({
      documentId,
      generation: snapshot.generation,
      workspaceId: snapshot.workspaceId,
    })
    return {
      contentMarkdown: editorRecoveryMarkdown({
        commentDrafts: snapshot.commentDrafts,
        documentMarkdown: hasUnconfirmedDocumentChanges
          ? recoverySnapshotMarkdown(snapshot)
          : '',
        locale: snapshot.locale,
        title: snapshot.title,
      }),
    }
  }, [])
  useEffect(() => {
    onRecoveryCaptureProviderChange?.(consumeRecoveryCapture)
    return () => {
      onRecoveryCaptureProviderChange?.(
        recoverySnapshotsRef.current.size > 0 ? consumeRecoveryCapture : null,
      )
    }
  }, [consumeRecoveryCapture, onRecoveryCaptureProviderChange])
  const collaborationController = useMemo(
    () => collaborationProjectionController(
      collaboration,
      activeDocument?.id ?? null,
      activeDocument?.collaboration?.generation ?? null,
    ),
    [activeDocument?.collaboration?.generation, activeDocument?.id, collaboration],
  )
  const openCollaborationSuggestionIds = useInspectorOpenSuggestionIds(activeEditor)
  const [inspectorTab, setInspectorTab] = useState<EditorInspectorTab>('assistant')
  const [isMobileCommentsOpen, setIsMobileCommentsOpen] = useState(false)
  const [refusedAttachment, setRefusedAttachment] = useState<RefusedUpload | null>(null)
  // The activity feeds the changes tab (its history and the authors of open
  // changes); it is read only while that tab of an open inspector shows it.
  const inspectorActivityVisible = inspectorTab === 'changes'
    && (isDesktop ? state.editorUi.isCommentPanelVisible : isMobileCommentsOpen)
  const collaborationActivity = useInspectorCollaborationActivity({
    active: collaborationSessionActive,
    activityRevision: collaboration.activityRevision,
    apiKey,
    authorityRevision: collaboration.authorityRevision,
    documentId: activeDocument?.id ?? null,
    generation: activeDocument?.collaboration?.generation ?? null,
    lifecycleKey: collaboration.lifecycleKey,
    locale,
    openSuggestionIds: openCollaborationSuggestionIds,
    readAuthority: collaboration.readAuthority,
    visible: inspectorActivityVisible,
    workspaceId,
  })
  const collaborationSnapshot = useInspectorCollaborationSnapshot(
    activeEditor,
    collaboration,
    collaborationActivity.suggestionAuthors,
  )
  const [selectedTeamCommentId, setSelectedTeamCommentId] = useState<string | null>(null)
  const [changesView, setChangesView] = useState<EditorChangesView>('open')
  const [reviewDisplay, setReviewDisplay] = useState<CollaborationReviewDisplay>('simple')
  const [openChangeFilters, setOpenChangeFilters] = useState<InspectorOpenFilters>({
    authorId: null,
    type: null,
  })
  const [historyFilters, setHistoryFilters] = useState<InspectorHistoryFilters>({
    actorId: null,
    type: null,
  })
  const [selectedCollaborationChangeId, setSelectedCollaborationChangeId] = useState<string | null>(null)
  const [requestedWriteModes, setRequestedWriteModes] = useState<
    Record<string, 'comment' | 'edit' | 'suggest'>
  >({})
  const [decisionState, setDecisionState] = useState<{
    documentId: string
    error: string | null
    pending: boolean
  } | null>(null)
  const decisionInFlightRef = useRef(false)
  const [pendingPublicationFocusByDocument, setPendingPublicationFocusByDocument] = useState<
    Record<string, ReturnType<typeof beginCollaborationPublicationFocus>>
  >({})
  const [collaborationAnchorError, setCollaborationAnchorError] = useState<{
    documentId: string
    message: string
  } | null>(null)
  const [collaborationActivation, setCollaborationActivation] = useState<{
    document: EditorDocumentRecord
    error: string | null
    pending: boolean
  } | null>(null)
  const [diffAnchorOperation, setDiffAnchorOperation] = useState<{
    documentId: string
    error: string | null
    pending: boolean
  } | null>(null)
  const requestedWriteMode = activeDocument
    ? requestedWriteModes[activeDocument.id] ?? 'edit'
    : 'edit'
  const permissionWriteMode = effectiveEditorWriteMode(
    collaboration.access,
    collaboration.canEdit,
    requestedWriteMode,
  )
  // Write modes come from a collaboration permission. A document outside
  // collaboration is the person's own and is written directly; the inactive
  // handle (no access, no edit right) would read as "view" and grey out
  // undo and redo in the toolbar.
  const editorWriteMode = !collaborationActive
    ? 'edit'
    : state.editorUi.viewMode === 'source'
      ? 'view'
      : permissionWriteMode
  // The review policy gates every local transaction behind the surface. While
  // the bound surface only reconnects, the surface's own editability is the
  // input gate; the policy keeps the permission's mode then.
  const collaborationAcceptsLocalEdits = collaborationSurfaceAcceptsLocalEdits(collaboration)
  const reviewWriteMode = collaborationActive && state.editorUi.viewMode === 'source'
    ? 'view'
    : effectiveEditorWriteMode(
        collaboration.access,
        collaborationAcceptsLocalEdits,
        requestedWriteMode,
      )
  const collaborationDecisionDisabledReason = editorCollaborationActionDisabledReason(
    activeDocument,
    collaboration,
    'decision',
    locale,
  )
  const canDecideCollaborationChanges = collaborationActive
    && collaborationDecisionDisabledReason === null
  const diffAnchorAuthorityDisabledReason = editorCollaborationActionDisabledReason(
    activeDocument,
    collaboration,
    'write',
    locale,
  )
  const filteredCollaborationChanges = useMemo(
    () => filterInspectorChanges(collaborationSnapshot.changes, openChangeFilters),
    [collaborationSnapshot.changes, openChangeFilters],
  )
  const collaborationSourceViewOpen = collaborationActive
    && state.editorUi.viewMode === 'source'
  const collaborationSourceMarkdown = useMemo(
    () => collaborationSourceViewMarkdown({
      bound: isCollaborationSurfaceBound(collaboration),
      editor: activeEditor,
      fallback: activeDocument?.contentMarkdown ?? '',
      open: collaborationSourceViewOpen,
    }),
    [
      activeDocument?.contentMarkdown,
      activeEditor,
      collaboration.liveDocumentReady,
      collaborationSnapshot,
      collaborationSourceViewOpen,
    ],
  )

  useEffect(() => {
    setSelectedTeamCommentId(null)
    if (!collaborationActive) setInspectorTab('assistant')
  }, [activeDocument?.id, collaborationActive])

  useEffect(() => {
    const inspectorVisible = isDesktop
      ? state.editorUi.isCommentPanelVisible
      : isMobileCommentsOpen
    if (
      !collaborationActive
      || inspectorTab !== 'comments'
      || !inspectorVisible
      || teamComments.revision <= teamComments.lastReadRevision
    ) return
    const timer = window.setTimeout(() => {
      void teamComments.markRead()
    }, 600)
    return () => window.clearTimeout(timer)
  }, [
    collaborationActive,
    inspectorTab,
    isDesktop,
    isMobileCommentsOpen,
    state.editorUi.isCommentPanelVisible,
    teamComments.lastReadRevision,
    teamComments.markRead,
    teamComments.revision,
  ])

  useEffect(() => {
    if (!onCollaborationControllerChange) return
    if (!collaborationActive || !activeDocument || !collaborationController) {
      onCollaborationControllerChange(null)
      return
    }
    onCollaborationControllerChange({
      controller: collaborationController,
      documentId: activeDocument.id,
    })
    return () => onCollaborationControllerChange(null)
  }, [
    activeDocument?.id,
    collaborationActive,
    collaborationController,
    onCollaborationControllerChange,
  ])
  const comments = useMemo(
    () => editorCommentsForDocument(state, activeDocument?.id ?? null),
    [activeDocument?.id, state.editorComments],
  )
  const surfaceCommentAnchors = useMemo(() => {
    if (!collaborationActive || !activeEditor || !collaboration.document) {
      return { comments, degraded: false }
    }
    const resolved = comments.map((comment) => resolveCollaborationCommentAnchorWithStatus(
      activeEditor,
      collaboration.document!,
      comment,
    ))
    return {
      comments: resolved.map((item) => item.comment),
      degraded: resolved.some((item) => item.status === 'degraded'),
    }
  }, [activeEditor, collaboration.document, collaborationActive, collaborationSnapshot, comments])
  const surfaceTeamComments = useMemo(() => {
    const orphanedThreadIds = new Set<string>()
    const positionByThreadId = new Map<string, number>()
    if (!activeEditor || !collaboration.document) {
      return { orphanedThreadIds, positionByThreadId, threads: teamComments.threads }
    }
    const threads = teamComments.threads.map((thread) => {
      const resolved = resolveEditorCollaborationAnchor(
        activeEditor,
        collaboration.document!,
        thread.anchor as EditorCommentAnchorRecord,
      )
      const materialized = resolveMaterializedAnchor(activeEditor, resolved.anchor)
      if (resolved.status === 'degraded' && !materialized) {
        orphanedThreadIds.add(thread.id)
      }
      if (materialized) {
        positionByThreadId.set(thread.id, materialized.range.from)
      }
      return { ...thread, anchor: resolved.anchor }
    })
    return { orphanedThreadIds, positionByThreadId, threads }
  }, [activeEditor, collaboration.document, teamComments.threads])
  const ruleOptions = useMemo(() => chatRuleOptions(state, 'editor'), [state.chatRuleOrder, state.chatRules])
  const fileOptions = useMemo(() => fileMentionOptions(state), [state.fileAssetOrder, state.fileAssets])
  const fileGroupOptions = useMemo(() => fileGroupMentionOptions(state), [state.fileGroupOrder, state.fileGroups])
  const [attachedCommentIds, setAttachedCommentIds] = useState<string[]>([])
  // Editor attachments come from two sources: positional `[N]` pills owned by the
  // composer (files/groups) and rules/dropped files attached out-of-band. They
  // merge -- pills first -- into one deduplicated ref list, mirroring the chat.
  const [pillRefs, setPillRefs] = useState<ChatContextReferenceRecord[]>([])
  const [extraRefs, setExtraRefs] = useState<ChatContextReferenceRecord[]>([])
  const attachedRefs = useMemo(
    () => dedupeChatContextRefs([...pillRefs, ...extraRefs]),
    [pillRefs, extraRefs],
  )
  // Team threads handed over with "Use with assistant": context for the next
  // request, attached after the composer's own references and built from the
  // thread as it is when the request goes out.
  const {
    clear: clearHandedOverDiscussions,
    handOver: handOverDiscussion,
    remove: removeHandedOverDiscussion,
    threadIds: handedOverThreadIds,
  } = useHandedOverDiscussions(activeDocument?.id ?? null)
  const discussions = useMemo(
    () => handedOverDiscussions(handedOverThreadIds, teamComments.threads, locale),
    [handedOverThreadIds, locale, teamComments.threads],
  )
  const attachmentChips = useMemo(
    () => chatAttachmentChipsFromRefs(
      state,
      attachedRefs,
      { bodyLoadStates: assetBodyLoadStates },
    ),
    [assetBodyLoadStates, state, attachedRefs],
  )
  useEffect(() => {
    if (!ensureAssetBodiesLoaded) return
    const assetIds = assetIdsFromChatRefs(state, attachedRefs)
    if (assetIds.length === 0) return
    // The shared loader owns de-duplication plus visible loading/error state.
    // A prefetch rejection is represented by that state; run admission still
    // awaits the same promise and refuses an empty context.
    void ensureAssetBodiesLoaded(assetIds).catch(() => undefined)
  }, [attachedRefs, ensureAssetBodiesLoaded, state])
  const editorSelectedCard = chatModelCatalog?.find(
    (entry) => entry.model_id === state.ui.selectedChatModel,
  )?.card ?? null
  // Per-category token estimate for the editor composer meter. The whole
  // document is always sent as context, so it is the `conversation` category;
  // the composer draft is added live inside EditorAssistantComposer.
  const editorContextBase = useMemo(() => {
    const attachments = chatAttachmentsFromRefs(state, attachedRefs)
    let documents = 0
    let reports = 0
    let rules = 0
    for (const attachment of attachments) {
      const tokens = estimateTokensFromText(attachment.contentMarkdown ?? '')
      if (attachment.kind === 'research-report') reports += tokens
      else if (attachment.kind === 'chat-rule') rules += tokens
      else documents += tokens
    }
    for (const discussion of discussions) {
      documents += estimateTokensFromText(discussion.document?.content ?? '')
    }
    const conversation = estimateTokensFromText(activeDocument?.contentMarkdown ?? '')
    return { documents, reports, rules, conversation }
  }, [state, attachedRefs, activeDocument, discussions])
  const editorContextCapacity = {
    contextWindowTokens: editorSelectedCard?.context_window_tokens ?? null,
    reservedOutputTokens: editorSelectedCard?.max_output_tokens ?? 0,
  }
  const composerRef = useRef<MentionComposerHandle | null>(null)
  const [isAttachActive, setIsAttachActive] = useState(false)

  const collaborationEditorPolicy = useMemo<CollaborationEditorPolicyInput>(() => ({
      changesView,
      collaboration: collaborationActive,
      display: reviewDisplay,
      documentId: activeDocument?.id ?? null,
      inspectorTab,
      selectedChangeId: selectedCollaborationChangeId,
      visibleChanges: filteredCollaborationChanges,
      writeAuthorId: collaboration.user?.id ?? null,
      writeMode: reviewWriteMode,
  }), [
    activeDocument?.id,
    changesView,
    collaboration.user?.id,
    collaborationActive,
    filteredCollaborationChanges,
    inspectorTab,
    reviewDisplay,
    reviewWriteMode,
    selectedCollaborationChangeId,
  ])

  useLayoutEffect(() => {
    applyCollaborationEditorPolicy(activeEditor, collaborationEditorPolicy)
  }, [
    activeEditor,
    collaborationEditorPolicy,
  ])

  const handleWriteModeChange = useCallback((
    mode: 'comment' | 'edit' | 'suggest',
  ) => {
    if (!activeDocument) return
    applyCollaborationEditorPolicy(activeEditor, {
      ...collaborationEditorPolicy,
      writeMode: effectiveEditorWriteMode(
        collaboration.access,
        collaborationAcceptsLocalEdits,
        mode,
      ),
    })
    setRequestedWriteModes((current) => ({ ...current, [activeDocument.id]: mode }))
  }, [
    activeDocument,
    activeEditor,
    collaboration.access,
    collaborationAcceptsLocalEdits,
    collaborationEditorPolicy,
  ])

  const runCollaborationDecision = useCallback(async (
    decision: 'accept' | 'reject',
    patchIds: string[],
  ): Promise<void> => {
    if (!activeDocument || patchIds.length === 0) {
      throw new Error(translations[locale].editorWorkspace.noValidDecisionIs)
    }
    const documentId = activeDocument.id
    if (decisionInFlightRef.current) {
      throw new Error(translations[locale].editorWorkspace.aChangeDecisionIs)
    }
    let authorityGuard
    try {
      authorityGuard = beginEditorCollaborationAuthorityGuard(
        activeDocument,
        collaboration,
        'decision',
        locale,
      )
    } catch (error) {
      setDecisionState({
        documentId,
        error: error instanceof Error ? error.message : collaborationDecisionDisabledReason,
        pending: false,
      })
      throw error
    }
    decisionInFlightRef.current = true
    setDecisionState({ documentId, error: null, pending: true })
    try {
      await decideCollaborationPatchesAfterBarrier({
        authorityGuard,
        clientOptions: { apiKey, workspaceId },
        controller: collaborationController,
        decision,
        decisionId: createSecureUuid(),
        documentId,
        generation: activeDocument.collaboration?.generation,
        patchIds,
      })
      setDecisionState({ documentId, error: null, pending: false })
    } catch (error) {
      const decisionError = error instanceof Error
        ? error
        : new Error(translations[locale].editorWorkspace.theChangeCouldNot)
      setDecisionState({
        documentId,
        error: decisionError.message,
        pending: false,
      })
      throw decisionError
    } finally {
      decisionInFlightRef.current = false
    }
  }, [
    activeDocument,
    apiKey,
    collaboration,
    collaborationController,
    collaborationDecisionDisabledReason,
    locale,
    workspaceId,
  ])

  const handleCollaborationDecision = useCallback((
    decision: 'accept' | 'reject',
    patchIds: string[],
  ) => {
    void runCollaborationDecision(decision, patchIds).catch(() => undefined)
  }, [runCollaborationDecision])

  const handleCollaborationSuggestionUndo = useCallback(async (
    patchId: string,
  ): Promise<void> => {
    const userId = collaboration.user?.id
    const patch = collaborationSnapshot.changes.find((change) => change.id === patchId)
    if (!userId || !patch || patch.author.id !== userId) {
      throw new Error(translations[locale].editorWorkspace.theLatestLocalChange)
    }
    await runCollaborationDecision('reject', [patchId])
  }, [
    collaboration.user?.id,
    collaborationSnapshot.changes,
    locale,
    runCollaborationDecision,
  ])

  const handleShareDocument = useCallback((
    document: EditorDocumentRecord,
    intent: 'details' | 'share' = 'share',
    returnFocusTarget?: HTMLElement | null,
  ) => {
    if (!onShareDocument || document.recovery) return
    const isActiveDocument = activeDocument?.id === document.id
    const details: EditorDocumentDetailsSummary = {
      createdAt: document.createdAt,
      openCommentCount: isActiveDocument && document.contentMode === 'collaboration'
        ? teamComments.threads.filter((thread) => thread.status === 'open').length
        : null,
      openSuggestionCount: isActiveDocument && document.contentMode === 'collaboration'
        ? collaborationSnapshot.changes.length
        : null,
      participantCount: isActiveDocument && document.contentMode === 'collaboration'
        ? collaborationSnapshot.participants.length
        : null,
      updatedAt: document.updatedAt,
      wordCount: countEditorDocumentWords(document.contentMarkdown),
    }
    if (!isOwnedEditorDocument(document)) {
      onShareDocument(document, details, intent, returnFocusTarget)
      return
    }
    if (document.contentMode === 'collaboration') {
      onShareDocument(document, details, intent, returnFocusTarget)
      return
    }
    // Direct editor sharing requires an atomic Markdown-to-Yjs conversion.
    // A deployment may still expose sharing for runs/templates while its
    // collaboration module is deliberately disabled or temporarily degraded.
    // Never offer a conversion that can only end in a route-level 404/503.
    if (!collaborationFeatureAvailable) return
    // Without a flush seam the legacy gates apply: the document must already
    // be durably on the server and nothing may be pending. With the seam,
    // the confirm step flushes THIS document itself, so neither the global
    // project dirty flag nor a missing metadataRevision blocks the dialog.
    if (
      !onFlushDocumentForShare
      && (state.dirty || document.metadataRevision === undefined)
    ) {
      return
    }
    setCollaborationActivation({ document, error: null, pending: false })
  }, [
    activeDocument?.id,
    collaborationSnapshot.changes.length,
    collaborationSnapshot.participants.length,
    collaborationFeatureAvailable,
    onFlushDocumentForShare,
    onShareDocument,
    state.dirty,
    teamComments.threads,
  ])

  const handleEnableCollaboration = useCallback(async () => {
    if (!collaborationActivation || !onShareDocument || collaborationActivation.pending) return
    const document = collaborationActivation.document
    setCollaborationActivation((current) => current
      ? { ...current, error: null, pending: true }
      : null)
    try {
      let expectedRevision = document.revision
      let expectedMetadataRevision = document.metadataRevision
      if (onFlushDocumentForShare) {
        // The body is written first, so the conversion happens on the current
        // content. The flush reads the record itself, inside its lock — only
        // the id is handed over here.
        const outcome = await onFlushDocumentForShare(document.id)
        // A save that lost against another writer was merged and saved once
        // more inside the flush, which then reports `saved`. `merged` or
        // `conflict` here means a further writer won that second save too:
        // the only case in which "changed concurrently, try again" is true,
        // and the next click starts from the merged record. A conversion
        // elsewhere, nothing pushed, and every other outcome end with the
        // general message, since trying again changes nothing there.
        if (outcome.kind === 'merged' || outcome.kind === 'conflict') {
          throw new Error(collaborationActivationConflictError(locale))
        }
        if (outcome.kind !== 'saved') {
          throw new Error(collaborationActivationFallbackError(locale))
        }
        expectedRevision = outcome.revision
        expectedMetadataRevision = outcome.metadataRevision
      }
      if (expectedMetadataRevision === undefined) {
        throw new Error(collaborationActivationFallbackError(locale))
      }
      const response = await enableEditorDocumentCollaboration(
        document.id,
        {
          expected_metadata_revision: expectedMetadataRevision,
          expected_revision: expectedRevision,
          schema_version: EDITOR_SCHEMA_VERSION,
        },
        { apiKey, workspaceId },
      )
      // The dialog snapshot is only the ADDRESS — the record is re-read
      // LIVE here: a merge during the flush has already advanced
      // body/title/updatedAt, and the two observer
      // callbacks below must never republish the pre-merge snapshot
      // (a stale updatedAt fingerprint would misdescribe the server view
      // that registerOpenedServerDocument records).
      const liveDocument =
        editorDocumentsRef.current[document.id] ?? document
      const activatedDocument: EditorDocumentRecord = {
        ...liveDocument,
        collaboration: {
          commentRevision: 0,
          generation: response.generation,
          persistedSequence: response.persisted_sequence,
          projectionSequence: response.projection_sequence,
          schemaVersion: response.schema_version,
        },
        contentMode: response.content_mode,
        metadataRevision: expectedMetadataRevision + 1,
        revision: expectedRevision,
      }
      dispatch({
        collaboration: activatedDocument.collaboration!,
        documentId: activatedDocument.id,
        metadataRevision: activatedDocument.metadataRevision!,
        type: 'activateEditorDocumentCollaboration',
      })
      onServerDocumentObserved?.(activatedDocument, 'metadata')
      setCollaborationActivation(null)
      onShareDocument(activatedDocument, {
        createdAt: activatedDocument.createdAt,
        openCommentCount: 0,
        openSuggestionCount: 0,
        participantCount: 1,
        updatedAt: activatedDocument.updatedAt,
        wordCount: countEditorDocumentWords(
          activatedDocument.contentMarkdown,
        ),
      }, 'share')
    } catch (error: unknown) {
      setCollaborationActivation((current) => current
        ? {
            ...current,
            error: error instanceof Error
              ? error.message
              : collaborationActivationFallbackError(locale),
            pending: false,
          }
        : null)
    }
  }, [
    apiKey,
    collaborationActivation,
    dispatch,
    locale,
    onFlushDocumentForShare,
    onShareDocument,
    onServerDocumentObserved,
    workspaceId,
  ])

  const resolveWordExportMarkdown = useCallback(async (): Promise<string> => {
    if (!activeDocument) throw new Error(copy.exportWordFailed)
    if (activeDocument.contentMode !== 'collaboration') {
      return state.editorUi.viewMode === 'live' && activeEditor
        ? serializeEditorMarkdown(activeEditor)
        : activeDocument.contentMarkdown
    }
    try {
      const projection = await flushCollaborationProjectionBarrier({
        clientOptions: { apiKey, workspaceId },
        controller: collaborationController,
        documentId: activeDocument.id,
        generation: activeDocument.collaboration?.generation,
      })
      dispatch({
        confirmedAt: projection.confirmedAt,
        contentMarkdown: projection.markdown,
        documentId: activeDocument.id,
        sequence: projection.sequence,
        type: 'confirmEditorCollaborationProjection',
      })
      return projection.markdown
    } catch (error) {
      const fallback = confirmedProjectionFallback(activeDocument)
      if (!fallback || !confirmProjectionFallbackExport(fallback.confirmedAt, locale)) {
        throw error
      }
      return fallback.markdown
    }
  }, [
    activeDocument,
    activeEditor,
    apiKey,
    collaborationController,
    copy.exportWordFailed,
    dispatch,
    locale,
    state.editorUi.viewMode,
    workspaceId,
  ])

  const handleSetDiffAnchor = useCallback(() => {
    if (!activeDocument || diffAnchorOperation?.pending) return
    const documentId = activeDocument.id
    if (activeDocument.contentMode !== 'collaboration') {
      dispatch({
        contentMarkdown: state.editorUi.viewMode === 'live' && activeEditor
          ? serializeEditorMarkdown(activeEditor)
          : activeDocument.contentMarkdown,
        documentId,
        type: 'setEditorDiffAnchor',
      })
      setDiffAnchorOperation(null)
      return
    }
    if (!isOwnedEditorDocument(activeDocument) || activeDocument.metadataRevision === undefined) {
      setDiffAnchorOperation({
        documentId,
        error: translations[locale].editorWorkspace.onlyTheOwnerCan,
        pending: false,
      })
      return
    }
    let authorityGuard
    try {
      authorityGuard = beginEditorCollaborationAuthorityGuard(
        activeDocument,
        collaboration,
        'write',
        locale,
      )
    } catch (error) {
      setDiffAnchorOperation({
        documentId,
        error: error instanceof Error ? error.message : copy.setDiffAnchor,
        pending: false,
      })
      return
    }
    if (!authorityGuard) return
    setDiffAnchorOperation({ documentId, error: null, pending: true })
    void persistCollaborationDiffAnchor({
      authorityGuard,
      clientOptions: { apiKey, workspaceId },
      controller: collaborationController,
      documentId,
      expectedMetadataRevision: activeDocument.metadataRevision,
      locale,
      onAdoptMetadataRevision: (metadataRevision) => {
        dispatch({
          documentId,
          metadataRevision,
          type: 'adoptEditorDocumentMetadataRevision',
        })
      },
      onDocumentSaved: (document) => {
        dispatch({ document, type: 'setServerEditorDocumentDetail' })
      },
      onServerDocumentObserved: onServerDocumentObserved
        ? (document) => onServerDocumentObserved(document, 'metadata')
        : undefined,
    }).then(() => {
      setDiffAnchorOperation({ documentId, error: null, pending: false })
    }).catch((error: unknown) => {
      setDiffAnchorOperation({
        documentId,
        error: error instanceof Error ? error.message : copy.setDiffAnchor,
        pending: false,
      })
    })
  }, [
    activeDocument,
    activeEditor,
    apiKey,
    collaboration,
    collaborationController,
    copy.setDiffAnchor,
    diffAnchorOperation?.pending,
    dispatch,
    locale,
    onServerDocumentObserved,
    state.editorUi.viewMode,
    workspaceId,
  ])

  const handleCreateComment = useCallback((comment: EditorCommentThreadRecord) => {
    if (!collaborationActive) {
      dispatch({ comment, type: 'createEditorComment' })
      return
    }
    if (!activeEditor || !collaboration.document) {
      setCollaborationAnchorError({
        documentId: comment.documentId,
        message: translations[locale].editorWorkspace.theCommentCouldNot,
      })
      return
    }
    try {
      const anchoredComment = serializeCollaborationCommentAnchor(
        activeEditor,
        collaboration.document,
        comment,
      )
      setCollaborationAnchorError(null)
      dispatch({ comment: anchoredComment, type: 'createEditorComment' })
    } catch (error) {
      console.error('Inqtrix collaboration comment anchor failed.', error)
      setCollaborationAnchorError({
        documentId: comment.documentId,
        message: translations[locale].editorWorkspace.theCommentCouldNot,
      })
    }
  }, [activeEditor, collaboration.document, collaborationActive, dispatch, locale])

  const handleCreateTeamComment = useCallback((input: {
    anchor: EditorCommentAnchorRecord
    bodyMarkdown: string
    mentionUserIds: string[]
    quote: string
  }) => {
    if (
      !activeDocument
      || !activeEditor
      || !collaboration.document
      || !collaborationActive
    ) return
    try {
      const anchor = serializeEditorCollaborationAnchor(
        activeEditor,
        collaboration.document,
        input.anchor,
      )
      setCollaborationAnchorError(null)
      setInspectorTab('comments')
      if (isDesktop) {
        dispatch({ isVisible: true, type: 'setEditorCommentPanelVisible' })
      } else {
        setIsMobileCommentsOpen(true)
      }
      void teamComments.createThread({
        anchor,
        bodyMarkdown: input.bodyMarkdown,
        mentionUserIds: input.mentionUserIds,
        quote: input.quote,
      }).then((thread) => {
        setSelectedTeamCommentId(thread.id)
      }).catch((error: unknown) => {
        setCollaborationAnchorError({
          documentId: activeDocument.id,
          message: error instanceof Error
            ? error.message
            : translations[locale].editorWorkspace.theTeamCommentCould,
        })
      })
    } catch (error) {
      console.error('Inqtrix team comment anchor failed.', error)
      setCollaborationAnchorError({
        documentId: activeDocument.id,
        message: translations[locale].editorWorkspace.theTeamCommentCould2,
      })
    }
  }, [
    activeDocument,
    activeEditor,
    collaboration.document,
    collaborationActive,
    dispatch,
    isDesktop,
    locale,
    teamComments.createThread,
  ])

  const handleSelectTeamComment = useCallback((threadId: string | null) => {
    setSelectedTeamCommentId(threadId)
    if (!threadId) return
    setInspectorTab('comments')
    if (isDesktop) {
      dispatch({ isVisible: true, type: 'setEditorCommentPanelVisible' })
    } else {
      setIsMobileCommentsOpen(true)
    }
  }, [dispatch, isDesktop])

  // The thread becomes a chip beside the composer; the composer's text stays
  // the user's own, and the user writes what to do with the discussion.
  const handleUseTeamCommentWithAssistant = useCallback((
    thread: (typeof teamComments.threads)[number],
  ) => {
    handOverDiscussion(thread.id)
    if (!state.editorUi.isAssistantVisible) {
      dispatch({ isVisible: true, type: 'setEditorAssistantVisible' })
    }
    setInspectorTab('assistant')
    window.requestAnimationFrame(() => composerRef.current?.focus())
  }, [
    dispatch,
    handOverDiscussion,
    state.editorUi.isAssistantVisible,
  ])

  const addExtraRef = useCallback((ref: ChatContextReferenceRecord) => {
    setExtraRefs((prev) => dedupeChatContextRefs([...prev, ref]))
  }, [])

  const clearEditorAttachments = useCallback(() => {
    setPillRefs([])
    setExtraRefs([])
    composerRef.current?.clear()
  }, [])

  const handleRemoveEditorChip = useCallback((ref: ChatContextReferenceRecord) => {
    composerRef.current?.removeRef(ref)
    setExtraRefs((prev) => prev.filter((item) => chatContextRefKey(item) !== chatContextRefKey(ref)))
  }, [])

  const editorPillKeys = useMemo(() => pillRefs.map(chatContextRefKey), [pillRefs])
  const editorPendingKeys = useMemo(() => extraRefs.map(chatContextRefKey), [extraRefs])

  const handleReorderEditorPill = useCallback((fromIndex: number, toIndex: number) => {
    composerRef.current?.reorderPill(fromIndex, toIndex)
  }, [])

  const handleReorderEditorPending = useCallback((fromIndex: number, toIndex: number) => {
    setExtraRefs((prev) => moveItem(prev, fromIndex, toIndex))
  }, [])

  const handleCollaborationPublication = useCallback((
    documentId: string,
    publication: CollaborationSuggestionPublication,
  ) => {
    const pending = beginCollaborationPublicationFocus(documentId, publication.patchId)
    setPendingPublicationFocusByDocument((current) => (
      registerCollaborationPublicationFocus(current, documentId, publication.patchId)
    ))
    if (!isCollaborationPublicationFocusCurrent(pending, activeDocumentIdRef.current)) return
    setInspectorTab('changes')
    setChangesView('open')
    setOpenChangeFilters({ authorId: null, type: null })
    if (isDesktop) {
      dispatch({ isVisible: true, type: 'setEditorCommentPanelVisible' })
    } else {
      setIsMobileCommentsOpen(true)
    }
  }, [dispatch, isDesktop])

  const handleAttachEditorFiles = useCallback(async (chosen: File[]) => {
    if (chosen.length === 0) return
    const { fitting: files, refused } = splitByUploadLimit(chosen, uploadLimitBytes)
    setRefusedAttachment(refused)
    if (files.length === 0) return
    const existingLabels = projectFileAssets(state).map((asset) => asset.label)
    const sectionId = temporaryFileSectionId(Object.values(state.fileLibrarySections))
    const { queue, records } = createFileAssetPlaceholders(
      files,
      { kind: 'editor', sectionId },
      existingLabels,
      Boolean(serverFileUpload),
    )
    dispatch({ assets: records, type: 'ingestFileAssets' })
    for (const asset of records) addExtraRef({ fileId: asset.id, kind: 'file-asset' })
    const recordsById = new Map(records.map((record) => [record.id, record]))
    const bindings = new Map(records.map((record) => [record.id, uploadBindingForRecord(record)]))
    for (const item of queue) {
      const binding = bindings.get(item.assetId)
      if (binding) uploadRegistry?.register(item.assetId, { binding, file: item.file })
    }
    const parser = createDefaultFileParser()
    void (async () => {
      const bindingReady = serverFileUpload && ensureUploadTarget
        ? await ensureUploadTarget(sectionId, null).catch(() => false)
        : false
      await runFileIngestPipeline(queue, {
        needsClientParse: () => true,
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
        onUploadAccepted: (assetId, result) => {
          dispatch({ assetId, ...result, type: 'adoptFileAssetUploadLifecycle' })
          if (result.status !== 'ready' || !result.serverFileId) return
          uploadRegistry?.delete(assetId)
          const record = recordsById.get(assetId)
          if (record) onAssetsIngested?.([{ ...record, serverFileId: result.serverFileId }])
        },
        onUploadFailed: (assetId, message) => {
          dispatch({ assetId, message, type: 'failFileAssetUpload' })
        },
        parse: (file) => parser.parse(file),
        serverParseWillRun: (_assetId, uploaded) => uploaded && serverParserAvailable,
        upload: serverFileUpload
          ? (item) => {
              const binding = bindings.get(item.assetId)
              if (!binding) return Promise.reject(readerError('uploadBindingMissing'))
              if (!bindingReady) {
                return Promise.reject(
                  readerError('uploadTargetUnavailable'),
                )
              }
              return serverFileUpload(item.file, binding)
            }
          : undefined,
      })
    })()
  }, [
    addExtraRef,
    dispatch,
    ensureUploadTarget,
    onAssetsIngested,
    serverFileUpload,
    serverParserAvailable,
    state,
    uploadLimitBytes,
    uploadRegistry,
  ])

  const {
    aiReadOnlyReason,
    clearInstructionFeedback,
    documentSuggestions,
    handleAcceptSuggestionGroup,
    handleAcceptSuggestion,
    handleEditSuggestionProposal,
    handleGlobalRun,
    handleInstructionRun,
    handleMarkSuggestionStale,
    handleRefineSuggestion,
    handleRejectSuggestion,
    handleRejectSuggestionGroup,
    handleRunComment,
    handleStopRun,
    handleStopSuggestionRun,
    instructionFeedback,
    isGlobalRunning,
    replaceableSuggestionCount,
    runErrors,
    runningCommentIds,
    savingCommentDraftIds,
    runningSuggestionIds,
    suggestionPublishDisabledReason,
    suggestionErrors,
  } = useEditorSuggestions({
    activeDocument,
    activeEditor,
    apiKey,
    attachedCommentIds,
    attachedRefs,
    capabilities,
    collaboration,
    comments,
    dispatch,
    ensureAssetBodiesLoaded,
    flushDocument: onFlushDocumentForShare,
    handedOverDiscussions: discussions,
    locale,
    mergeServerDocument: onMergeServerDocument,
    onCollaborationPublication: handleCollaborationPublication,
    onGlobalSuccess: () => {
      setAttachedCommentIds([])
      clearEditorAttachments()
      clearHandedOverDiscussions()
      setIsAttachActive(false)
    },
    selectedModelTier,
    state,
  })
  const surfaceSuggestions = useMemo(() => {
    if (!collaborationActive || !activeEditor || !collaboration.document) {
      return documentSuggestions
    }
    return documentSuggestions.map((suggestion) => {
      const resolved = resolveEditorCollaborationAnchor(
        activeEditor,
        collaboration.document!,
        suggestion.anchor,
      )
      return resolved.status === 'relative'
        ? { ...suggestion, anchor: resolved.anchor }
        : suggestion
    })
  }, [
    activeEditor,
    collaboration.document,
    collaborationActive,
    collaborationSnapshot,
    documentSuggestions,
  ])

  const handleSelectSuggestion = useCallback((suggestionId: string) => {
    if (state.editorUi.isDiffVisible) {
      dispatch({ isVisible: false, type: 'setEditorDiffVisible' })
    }
    globalThis.setTimeout(() => {
      const escapedId = escapeCssIdentifier(suggestionId)
      const target = globalThis.document?.querySelector<HTMLElement>(
        `[data-suggestion-block-card="${escapedId}"], [data-suggestion-id="${escapedId}"]`,
      )
      if (!target) return
      target.scrollIntoView({ block: 'center', behavior: 'smooth' })
      target.classList.add('suggestion-scroll-pulse')
      globalThis.setTimeout(() => target.classList.remove('suggestion-scroll-pulse'), 900)
    }, 0)
  }, [dispatch, state.editorUi.isDiffVisible])

  const handleSelectCollaborationChange = useCallback((changeId: string | null) => {
    setSelectedCollaborationChangeId(changeId)
    if (!changeId) return
    const suggestionId = collaborationSnapshot.changes
      .find((change) => change.id === changeId)
      ?.suggestionIds[0]
    if (!suggestionId) return
    globalThis.setTimeout(() => {
      const target = globalThis.document?.querySelector<HTMLElement>(
        `[data-suggestion-id="${escapeCssIdentifier(suggestionId)}"]`,
      )
      target?.scrollIntoView({ block: 'center', behavior: 'smooth' })
    }, 0)
  }, [collaborationSnapshot.changes])

  useEffect(() => {
    const activeDocumentId = activeDocument?.id ?? null
    const pendingPublicationFocus = pendingCollaborationPublicationFocusForDocument(
      pendingPublicationFocusByDocument,
      activeDocumentId,
    )
    const result = consumeCollaborationPublicationFocus(
      pendingPublicationFocus,
      activeDocumentId,
      collaborationSnapshot.changes,
    )
    if (!result.focusId || !activeDocumentId || !pendingPublicationFocus) return
    handleSelectCollaborationChange(result.focusId)
    setPendingPublicationFocusByDocument((current) => {
      if (current[activeDocumentId]?.patchId !== pendingPublicationFocus.patchId) return current
      const next = { ...current }
      delete next[activeDocumentId]
      return next
    })
  }, [
    activeDocument?.id,
    collaborationSnapshot.changes,
    handleSelectCollaborationChange,
    pendingPublicationFocusByDocument,
  ])

  useEffect(() => {
    const collision = collaborationSnapshot.collision
    if (!collision) return
    setInspectorTab('changes')
    setChangesView('open')
    setOpenChangeFilters({ authorId: null, type: null })
    handleSelectCollaborationChange(collision.patchId)
    if (isDesktop) {
      dispatch({ isVisible: true, type: 'setEditorCommentPanelVisible' })
    } else {
      setIsMobileCommentsOpen(true)
    }
  }, [
    collaborationSnapshot.collision,
    dispatch,
    handleSelectCollaborationChange,
    isDesktop,
  ])

  // The comments panel drag-resizes and persists its width, while
  // `isCommentPanelVisible` drives collapse and expand. The document list is
  // the shell's, in the app frame's sidebar; "+ New document" sits there too.
  const reduceMotion = useReducedMotion()
  const createDocument = useCallback(() => {
    requestNewDocumentFocus()
    dispatch({ title: copy.untitledDocument, type: 'createEditorDocument' })
  }, [copy.untitledDocument, dispatch])
  useFrameNewAction({ pending: false, run: createDocument })
  // Without a document the inspector has nothing to show: it stays shut, and
  // the remembered choice comes back with the next document.
  const commentsVisible = Boolean(activeDocument) && state.editorUi.isCommentPanelVisible
  const commentsSize = state.ui.panelLayout.editorComments
  const commentsPanelMotion = useAnimatedResizablePanelCollapse({
    expanded: commentsVisible,
    expandedSize: commentsSize,
    reduceMotion,
  })
  const commentsLayout = {
    [EDITOR_CENTER_COMMENTS_PANEL_ID]: commentsVisible ? 100 - commentsSize : 100,
    [EDITOR_COMMENTS_PANEL_ID]: commentsVisible ? commentsSize : 0,
  }

  const handleCommentsVisibleChange = useCallback((isVisible: boolean) => {
    if (isDesktop) {
      dispatch({ isVisible, type: 'setEditorCommentPanelVisible' })
      return
    }
    setIsMobileCommentsOpen(isVisible)
  }, [dispatch, isDesktop])

  // The shell's document list learns from the open Editor which document an
  // AI step is working on and how to show a document's details.
  const showDocumentDetails = useCallback(
    (document: EditorDocumentRecord) => handleShareDocument(document, 'details'),
    [handleShareDocument],
  )
  useEditorListBridge({
    details: showDocumentDetails,
    outlineOf: state.editorUi.viewMode === 'live' ? activeEditor : null,
    runningDocumentId: (isGlobalRunning || runningCommentIds.length > 0 || runningSuggestionIds.length > 0)
      ? activeDocument?.id ?? null
      : null,
  })

  const assistantPanel = (
    <EditorCommentsPanel
      aiReadOnlyReason={aiReadOnlyReason}
      anchorError={collaborationAnchorError?.documentId === activeDocument?.id
        ? collaborationAnchorError?.message ?? null
        : surfaceCommentAnchors.degraded
          ? translations[locale].editorWorkspace.atLeastOneComment
          : null}
      comments={comments}
      copy={copy}
      dispatch={dispatch}
      onAcceptSuggestionGroup={handleAcceptSuggestionGroup}
      onAcceptSuggestion={handleAcceptSuggestion}
      onRejectSuggestionGroup={handleRejectSuggestionGroup}
      onRejectSuggestion={handleRejectSuggestion}
      attachedCommentIds={attachedCommentIds}
      onRunComment={handleRunComment}
      onSelectSuggestion={handleSelectSuggestion}
      onToggleCollect={(commentId) => {
        setAttachedCommentIds((current) => (current.includes(commentId)
          ? current.filter((id) => id !== commentId)
          : [...current, commentId]))
      }}
      runErrors={runErrors}
      runningCommentIds={runningCommentIds}
      savingCommentDraftIds={savingCommentDraftIds}
      selectedCommentId={state.editorUi.selectedCommentId}
      suggestionErrors={suggestionErrors}
      suggestionPublishDisabledReason={suggestionPublishDisabledReason}
      suggestions={documentSuggestions}
    />
  )
  const activeDecisionState = decisionState?.documentId === activeDocument?.id
    ? decisionState
    : null
  const collaborationChangeError = collaborationSnapshot.changesUnreadable
    ? COLLABORATION_CHANGES_UNREADABLE_COPY[locale]
    : collaborationActivity.attributionWarning
  const collaborationEditRefusal = collaborationActive
    ? localizeCollaborationEditRefusal(collaborationSnapshot.error, locale)
    : null
  const collaborationConnectionError = collaborationActive
    && !collaborationFeatureAvailable
    ? translations[locale].editorWorkspace.liveCollaborationWasDisabled
    : localizeEditorCollaborationNotice(
        collaboration.blockingFailure
          ?? collaboration.error
          ?? (collaboration.durabilityDelayed ? COLLABORATION_NOTICES.ack_delayed : null),
        locale,
      )
  const collaborationStatus = useMemo(() => buildEditorCollaborationStatusModel({
    access: collaboration.access,
    active: collaborationActive,
    canEdit: collaboration.canEdit,
    connectionStatus: collaboration.connectionStatus,
    documentId: collaboration.documentId,
    durabilityDelayed: collaboration.durabilityDelayed,
    durabilityStatus: collaboration.durabilityStatus,
    hasUnconfirmedLocalChanges: collaboration.hasUnconfirmedLocalChanges,
    nextReconnectAt: collaboration.nextReconnectAt,
    notice: collaborationConnectionError,
    participants: collaborationSnapshot.participants,
    projectionUpdatedAt: activeDocument?.collaboration?.projectionUpdatedAt,
    reconnectAttempt: collaboration.reconnectAttempt,
    recoverability: collaboration.recoverability,
    synced: isCollaborationSurfaceSynced(collaboration),
    unconfirmedSince: collaboration.unconfirmedSince,
  }), [
    activeDocument?.collaboration?.projectionUpdatedAt,
    collaboration,
    collaborationActive,
    collaborationConnectionError,
    collaborationSnapshot.participants,
  ])
  const handleCollaborationLogin = useCallback(() => {
    const next = `${window.location.pathname}${window.location.search}${window.location.hash}`
    window.location.assign(buildLoginUrl(undefined, next))
  }, [])
  // A rejected update needs only this document started over from the
  // service's state; every other reload state needs the page.
  const handleCollaborationReload = useCallback(() => {
    if (collaboration.updateRejected) {
      collaboration.reloadDocument()
      return
    }
    window.location.reload()
  }, [collaboration])
  const handleCollaborationBackupDownload = useCallback(() => {
    if (!activeEditor || activeEditor.isDestroyed || !activeDocument) return
    downloadCollaborationBackup(activeEditor, activeDocument.title, locale)
  }, [activeDocument, activeEditor, locale])
  const teamCommentsPanel = (
    <TeamCommentsPanel
      canComment={
        collaboration.canEdit
        && (collaboration.access === 'edit' || collaboration.access === 'suggest')
      }
      comments={teamComments}
      currentUserId={collaboration.user?.id ?? null}
      onSelectThread={handleSelectTeamComment}
      onUseWithAssistant={handleUseTeamCommentWithAssistant}
      orphanedThreadIds={surfaceTeamComments.orphanedThreadIds}
      positionByThreadId={surfaceTeamComments.positionByThreadId}
      selectedThreadId={selectedTeamCommentId}
    />
  )
  const commentsPanel = (
    <EditorInspector
      activeTab={inspectorTab}
      assistant={assistantPanel}
      canDecide={canDecideCollaborationChanges}
      changes={collaborationSnapshot.changes}
      changesError={collaborationChangeError}
      changesView={changesView}
      collaborationActive={collaborationActive}
      collaborationStatus={collaborationStatus}
      commentCount={teamComments.threads.length}
      comments={teamCommentsPanel}
      commentUnreadCount={teamComments.unreadCount}
      decisionError={activeDecisionState?.error ?? null}
      display={reviewDisplay}
      history={collaborationActivity.entries}
      historyError={collaborationActivity.error}
      historyFilters={historyFilters}
      historyLoading={collaborationActivity.isLoading}
      isDecisionPending={activeDecisionState?.pending ?? false}
      onActiveTabChange={setInspectorTab}
      onChangesViewChange={setChangesView}
      onClose={() => handleCommentsVisibleChange(false)}
      onDecision={handleCollaborationDecision}
      onDisplayChange={setReviewDisplay}
      onHistoryFiltersChange={setHistoryFilters}
      onLogin={handleCollaborationLogin}
      onOpenFiltersChange={setOpenChangeFilters}
      onReconnect={collaboration.retryConnection}
      onReload={handleCollaborationReload}
      onSelectedChangeIdChange={handleSelectCollaborationChange}
      openFilters={openChangeFilters}
      selectedChangeId={selectedCollaborationChangeId}
    />
  )

  const requestedDocumentHeader = activeDocument ? (
    <>
      <EditorTopBar
        collaborationAccess={collaboration.access}
        collaborationActive={collaborationActive}
        collaborationCanEdit={collaboration.canEdit}
        collaborationStatus={collaborationStatus}
        copy={copy}
        dispatch={dispatch}
        document={activeDocument}
        editor={activeEditor}
        isCommentPanelVisible={isDesktop ? state.editorUi.isCommentPanelVisible : isMobileCommentsOpen}
        isDiffVisible={state.editorUi.isDiffVisible}
        isDirty={state.dirty}
        canFlushForShare={onFlushDocumentForShare !== undefined}
        diffAnchorError={diffAnchorOperation?.documentId === activeDocument.id
          ? diffAnchorOperation.error
          : null}
        diffAnchorPending={diffAnchorOperation?.documentId === activeDocument.id
          ? diffAnchorOperation.pending
          : false}
        diffAnchorDisabledReason={diffAnchorAuthorityDisabledReason}
        onCommentPanelVisibleChange={handleCommentsVisibleChange}
        onExportWordMarkdown={resolveWordExportMarkdown}
        onSetDiffAnchor={handleSetDiffAnchor}
        onShareDocument={(document, returnFocusTarget) => {
          handleShareDocument(document, 'share', returnFocusTarget)
        }}
        onWriteModeChange={handleWriteModeChange}
        onCollaborationLogin={handleCollaborationLogin}
        onCollaborationReconnect={collaboration.retryConnection}
        onCollaborationReload={handleCollaborationReload}
        sharingAvailable={
          onShareDocument !== undefined
          && (collaborationActive || collaborationFeatureAvailable)
        }
        viewMode={state.editorUi.viewMode}
        writeMode={editorWriteMode}
      />
      <EditorDocumentRecoveryNotice
        dispatch={dispatch}
        document={activeDocument}
        documents={state.editorDocuments}
        locale={locale}
      />
      <EditorConflictCopyNotice
        comparing={comparingWithOriginal !== null}
        conflictCopies={conflictCopies}
        dispatch={dispatch}
        document={activeDocument}
        documents={state.editorDocuments}
        locale={locale}
        onCompareChange={(comparing) => setComparingCopyId(comparing ? activeDocument.id : null)}
      />
      {collaborationActive
        && collaboration.recoverability === 'retry'
        && collaboration.reconnectAttempt >= 3 ? (
          <CollaborationRecoveryBar
            hasUnconfirmedLocalChanges={collaboration.hasUnconfirmedLocalChanges}
            locale={locale}
            onReconnect={collaboration.retryConnection}
          />
        ) : null}
      {collaborationActive && collaboration.updateRejected ? (
        <CollaborationRejectionBar
          locale={locale}
          notice={localizeEditorCollaborationNotice(
            collaboration.error ?? COLLABORATION_NOTICES.update_rejected,
            locale,
          ) ?? COLLABORATION_NOTICES.update_rejected}
          onDownloadBackup={activeEditor ? handleCollaborationBackupDownload : null}
          onReload={collaboration.reloadDocument}
        />
      ) : collaborationEditRefusal ? (
        <CollaborationEditRefusalLine message={collaborationEditRefusal} />
      ) : null}
    </>
  ) : null
  const documentHeaderPublication = useEditorIdentityOwnedContent(
    activeSurfaceKey,
    requestedDocumentHeader,
  )

  const editorContent = (
    <main className="flex h-full w-full min-w-0 flex-col bg-background">
      {activeDocument ? (
        <>
          <div
            aria-hidden={documentHeaderPublication.inert || undefined}
            data-editor-document-header=""
            data-editor-requested-identity={activeSurfaceKey}
            data-editor-visible-identity={documentHeaderPublication.visibleIdentity}
            inert={documentHeaderPublication.inert || undefined}
          >
            {documentHeaderPublication.content}
          </div>
          <div className="flex min-h-0 flex-1 flex-col">
            <StructuralLoadBoundary
              className="min-h-0 flex-1"
              fallback={<EditorDocumentSkeleton />}
              identity={activeSurfaceKey}
              onVisibilityChange={documentHeaderPublication.onVisibilityChange}
              phase={activeDocumentLoadPhase}
            >
              {activeDocumentLoadPhase === 'error' ? (
                <EditorDocumentBodyError
                  error={documentBodyHydration.error}
                  locale={locale}
                  onRetry={prefetchDocumentBody
                      ? () => {
                        void prefetchDocumentBody(activeDocument.id, { retry: true })
                      }
                    : undefined}
                />
              ) : activeDocumentLoadPhase === 'pending' ? (
                <div aria-hidden className="min-h-0 flex-1" />
              ) : (
                <div
                  className="relative min-h-0 flex-1"
                  data-editor-open-document-id={surfaceDocumentId({
                    activeDocumentId: activeDocument.id,
                    collaborationActive,
                    collaborationDocumentId: collaboration.documentId,
                  }) ?? undefined}
                >
                  <div
                    aria-hidden={collaborationActive && state.editorUi.viewMode === 'source'}
                    className={cn(
                      'absolute inset-0 flex min-h-0 flex-col',
                      collaborationActive && state.editorUi.viewMode === 'source'
                        && 'invisible pointer-events-none',
                    )}
                  >
                    <EditorDocumentSurfaceReadiness ready={activeEditor !== null}>
                      <MarkdownEditorSurface
                        collaboration={collaborationActive ? collaboration : null}
                        collaborationReviewPolicy={collaborationEditorPolicyUpdate(collaborationEditorPolicy)}
                        comments={inspectorTab === 'assistant' ? surfaceCommentAnchors.comments : []}
                        copy={copy}
                        document={activeDocument}
                        diffAnchorMarkdown={comparingWithOriginal
                          ? comparingWithOriginal.contentMarkdown
                          : activeDocument.diffAnchorMarkdown ?? null}
                        isDiffVisible={comparingWithOriginal !== null || state.editorUi.isDiffVisible}
                        mode={state.editorUi.viewMode}
                        onChange={(contentMarkdown, baseContentMarkdown) => {
                          dispatch({
                            baseContentMarkdown,
                            contentMarkdown,
                            documentId: activeDocument.id,
                            type: 'updateEditorDocumentMarkdown',
                          })
                        }}
                        onCreateComment={handleCreateComment}
                        onCreateTeamComment={collaborationActive
                          ? handleCreateTeamComment
                          : undefined}
                        onCollaborationSuggestionUndo={collaborationActive
                          ? handleCollaborationSuggestionUndo
                          : undefined}
                        onEditorReady={handleEditorReady}
                        onAcceptSuggestion={handleAcceptSuggestion}
                        onEditSuggestion={handleEditSuggestionProposal}
                        onMarkSuggestionStale={handleMarkSuggestionStale}
                        onRefineSuggestion={handleRefineSuggestion}
                        onRejectSuggestion={handleRejectSuggestion}
                        onSelectComment={(commentId) => dispatch({ commentId, type: 'selectEditorComment' })}
                        onSelectTeamComment={handleSelectTeamComment}
                        onStopSuggestion={handleStopSuggestionRun}
                        onTeamCommentDraftChange={(value) => teamComments.setDraft('new', value)}
                        runningSuggestionIds={runningSuggestionIds}
                        selectedCommentId={inspectorTab === 'assistant' ? state.editorUi.selectedCommentId : null}
                        suggestionActionsDisabled={Boolean(suggestionPublishDisabledReason)}
                        suggestionErrors={suggestionErrors}
                        suggestions={inspectorTab === 'assistant'
                          ? surfaceSuggestions.filter((suggestion) => suggestion.status === 'pending')
                          : []}
                        selectedTeamCommentId={inspectorTab === 'comments'
                          ? selectedTeamCommentId
                          : null}
                        teamCommentParticipants={teamComments.participants}
                        teamCommentDraft={teamComments.drafts.new ?? ''}
                        teamComments={surfaceTeamComments.threads}
                        textImprovement={textImprovement}
                      />
                    </EditorDocumentSurfaceReadiness>
                  </div>
                  {collaborationSourceViewOpen ? (
                    <ScrollArea className="absolute inset-0 bg-background">
                      <pre
                        aria-label={copy.sourceEditor}
                        className="t-body min-h-full whitespace-pre-wrap break-words px-10 py-8 font-mono text-foreground"
                      >
                        {collaborationSourceMarkdown}
                      </pre>
                    </ScrollArea>
                  ) : null}
                </div>
              )}
            </StructuralLoadBoundary>
            <EditorAssistantComposer
              aiReadOnlyReason={aiReadOnlyReason}
              attachedCommentIds={attachedCommentIds}
              attachmentChips={attachmentChips}
              chatModelOptions={chatModelOptions}
              chatModelOptionsStatus={chatModelOptionsStatus}
              comments={comments}
              composerRef={composerRef}
              copy={copy}
              defaultChatModel={defaultChatModel}
              dispatch={dispatch}
              draft={state.editorUi.assistantDraft}
              fileGroupOptions={fileGroupOptions}
              fileOptions={fileOptions}
              handedOverDiscussions={discussions}
              reportOptions={reportOptions}
              isAttachActive={isAttachActive}
              instructionFeedback={instructionFeedback}
              isRunning={isGlobalRunning}
              isVisible={state.editorUi.isAssistantVisible}
              isWideCanvas={isDesktop ? !state.editorUi.isCommentPanelVisible : true}
              onAttachFiles={(files) => void handleAttachEditorFiles(files)}
              uploadRefusal={(
                <UploadRefusal
                  className="mb-2 px-1"
                  onDismiss={() => setRefusedAttachment(null)}
                  refused={refusedAttachment}
                />
              )}
              onAttachRule={(ruleId) => addExtraRef({ kind: 'chat-rule', ruleId })}
              onRefsChange={setPillRefs}
              onReorderPending={handleReorderEditorPending}
              onReorderPill={handleReorderEditorPill}
              onRemoveAttachedComment={(commentId) =>
                setAttachedCommentIds((prev) => prev.filter((id) => id !== commentId))}
              onRemoveChip={handleRemoveEditorChip}
              onRemoveHandedOverDiscussion={removeHandedOverDiscussion}
              onRetryAttachment={onRetryAttachment}
              pendingKeys={editorPendingKeys}
              pillKeys={editorPillKeys}
              replaceableSuggestionCount={replaceableSuggestionCount}
              onToggleAttach={() => {
                const openIds = comments
                  .filter((comment) => comment.status === 'open' && isAuthoredComment(comment))
                  .map((comment) => comment.id)
                setAttachedCommentIds(isAttachActive ? [] : openIds)
                setIsAttachActive(!isAttachActive)
              }}
              onDismissInstructionFeedback={clearInstructionFeedback}
              onSend={() => {
                const instruction = composerRef.current?.getInstructionText().trim() ?? ''
                const hasAttachedComments = comments.some((comment) =>
                  comment.status === 'open'
                  && isAuthoredComment(comment)
                  && attachedCommentIds.includes(comment.id))
                if (hasAttachedComments) {
                  void handleGlobalRun(instruction)
                } else {
                  void handleInstructionRun(instruction)
                }
              }}
              onStop={handleStopRun}
              ruleOptions={ruleOptions}
              selectedModelTier={selectedModelTier}
              chatModelCatalog={chatModelCatalog}
              selectedModel={state.ui.selectedChatModel}
              selectedEffort={state.ui.selectedChatEffort}
              editorContextBase={editorContextBase}
              editorContextCapacity={editorContextCapacity}
              textImprovement={textImprovement}
            />
          </div>
        </>
      ) : (
        <div className="relative flex min-h-0 flex-1 bg-background">
          <EditorEmptyState copy={copy} dispatch={dispatch} />
        </div>
      )}
    </main>
  )

  return (
    <div className="relative flex h-full min-h-0 min-w-0 overflow-hidden bg-canvas text-foreground">
      <ResizablePanelGroup
        className="min-h-0 min-w-0 flex-1 overflow-hidden"
        defaultLayout={commentsLayout}
        elementRef={commentsPanelMotion.groupRef}
        onLayoutChanged={(layout) => {
          const size = layout[EDITOR_COMMENTS_PANEL_ID]
          if (
            commentsVisible
            && !commentsPanelMotion.isProgrammaticLayoutChange()
            && Number.isFinite(size)
            && size > 0
          ) {
            dispatch({ key: 'editorComments', size, type: 'setPanelLayoutSize' })
          }
        }}
        orientation="horizontal"
      >
        <ResizablePanel
          className="min-h-0 min-w-0 overflow-hidden"
          defaultSize={commentsLayout[EDITOR_CENTER_COMMENTS_PANEL_ID]}
          id={EDITOR_CENTER_COMMENTS_PANEL_ID}
          // Identity anchor — must stay unconditional so the TipTap editor
          // (instance, selection, undo history) survives the desktop/mobile flip.
          key={EDITOR_CENTER_COMMENTS_PANEL_ID}
          minSize="50%"
        >
          {editorContent}
        </ResizablePanel>
        {isDesktop && (
          <>
            <AnimatedResizableHandle aria-label={copy.resizeComments} expanded={commentsVisible} />
            <ResizablePanel
              className="min-h-0 min-w-0 overflow-hidden"
              collapsedSize="0%"
              collapsible
              defaultSize={commentsLayout[EDITOR_COMMENTS_PANEL_ID]}
              id={EDITOR_COMMENTS_PANEL_ID}
              maxSize="38%"
              minSize={commentsVisible ? '20%' : '0%'}
              panelRef={commentsPanelMotion.panelRef}
            >
              <AnimatedPanelBody expanded={commentsVisible} side="right">
                {commentsPanel}
              </AnimatedPanelBody>
            </ResizablePanel>
          </>
        )}
      </ResizablePanelGroup>
      {!isDesktop && (
        <ResponsiveSidePanel
          closeLabel={copy.hideAssistant}
          controlsId={EDITOR_COMMENTS_PANEL_ID}
          onOpenChange={setIsMobileCommentsOpen}
          open={Boolean(activeDocument) && isMobileCommentsOpen}
          showHeader={false}
          side="right"
          title={copy.assistant}
        >
          {commentsPanel}
        </ResponsiveSidePanel>
      )}
      <CollaborationActivationDialog
        error={collaborationActivation?.error ?? null}
        onCancel={() => {
          if (!collaborationActivation?.pending) setCollaborationActivation(null)
        }}
        onConfirm={() => {
          void handleEnableCollaboration()
        }}
        open={collaborationActivation !== null}
        pending={collaborationActivation?.pending ?? false}
      />
    </div>
  )
}

/**
 * The Editor's documents as the shell draws them in the sidebar, on every
 * page and in the phone's drawer. Opening a document or creating one in a
 * folder opens the Editor (the reducer does) and reports back through
 * `onChoose`, so the shell closes the drawer. Details exist only while the
 * Editor is open.
 */
const COLLAPSED_EDITOR_FOLDERS_KEY = 'inqtrix.researchDesk.editorCollapsedFolders'

/** What the keyboard walks in the file tree: a document's row and a folder's toggle. */
const TREE_ROW_SELECTOR = '[data-explorer-cells], [data-explorer-folder-toggle]'

/** The folders the person closed in the file area, as the browser kept them. */
function readCollapsedEditorFolders(): ReadonlySet<string> {
  try {
    const stored: unknown = JSON.parse(window.localStorage.getItem(COLLAPSED_EDITOR_FOLDERS_KEY) ?? '[]')
    return new Set(Array.isArray(stored) ? stored.filter((id): id is string => typeof id === 'string') : [])
  } catch {
    return new Set()
  }
}

function storeCollapsedEditorFolders(folderIds: ReadonlySet<string>) {
  try {
    window.localStorage.setItem(COLLAPSED_EDITOR_FOLDERS_KEY, JSON.stringify([...folderIds]))
  } catch {
    // Without storage every folder is open again on the next visit.
  }
}

export function EditorFileTree({
  activeDocumentId,
  copy,
  dispatch,
  documents,
  folders,
  onChoose,
  onDocumentDetails,
  onPrefetchDocument,
  pinnedDocumentIds,
  reportOptions,
  runningDocumentId,
  sortMode,
}: {
  activeDocumentId: string | null
  copy: EditorCopy
  dispatch: Dispatch<ResearchDeskAction>
  documents: EditorDocumentRecord[]
  folders: EditorFolderRecord[]
  /** After a document was opened or created from the list. */
  onChoose?: () => void
  /** The open Editor's details; absent on a page, where the action hides. */
  onDocumentDetails?: (document: EditorDocumentRecord) => void
  onPrefetchDocument?: (documentId: string) => void
  pinnedDocumentIds: readonly string[]
  reportOptions: CompletedReportOption[]
  runningDocumentId: string | null
  sortMode: ExplorerSortMode
}) {
  const { locale, t } = useLocale()
  // A folder is open unless the person closed it; the browser keeps which
  // ones they closed, so a change of the folder list reopens none of them.
  const [collapsedFolderIds, setCollapsedFolderIds] = useState<ReadonlySet<string>>(readCollapsedEditorFolders)
  const allFoldersCollapsed = folders.length > 0 && folders.every((folder) => collapsedFolderIds.has(folder.id))
  const changeCollapsedFolders = (change: (current: ReadonlySet<string>) => ReadonlySet<string>) => {
    setCollapsedFolderIds((current) => {
      const next = change(current)
      storeCollapsedEditorFolders(next)
      return next
    })
  }
  // One menu for the whole tree: at the pointer after a right click, at the
  // row from the keyboard or from a folder's own button.
  const [treeMenu, setTreeMenu] = useState<
    | { at: MenuPlace; documentId: string; kind: 'document' }
    | { at: MenuPlace; folderId: string; kind: 'folder' }
    | null
  >(null)
  const treeMenuReturnRef = useRef<HTMLElement | null>(null)
  // Deleting asks first: a document is gone for good, and a folder sets its
  // documents loose.
  const [pendingDelete, setPendingDelete] = useState<
    | { document: EditorDocumentRecord; kind: 'document' }
    | { folder: EditorFolderRecord; kind: 'folder' }
    | null
  >(null)
  const [visibleDocumentCounts, setVisibleDocumentCounts] = useState<Record<string, number>>({})
  const [draggedDocumentId, setDraggedDocumentId] = useState<string | null>(null)
  const [draggedFolderId, setDraggedFolderId] = useState<string | null>(null)
  const [documentDropTarget, setDocumentDropTarget] = useState<EditorDocumentDropTarget | null>(null)
  const [editingDocumentId, setEditingDocumentId] = useState<string | null>(null)
  const [editingFolderId, setEditingFolderId] = useState<string | null>(null)
  const [folderDropTargetIndex, setFolderDropTargetIndex] = useState<number | null>(null)
  const [documentTitleDraft, setDocumentTitleDraft] = useState('')
  const [folderTitleDraft, setFolderTitleDraft] = useState('')
  const documentTitleInputRef = useRef<HTMLInputElement | null>(null)
  const folderTitleInputRef = useRef<HTMLInputElement | null>(null)
  const listRef = useRef<HTMLDivElement | null>(null)
  const suppressDocumentOpenClickRef = useRef(false)
  const suppressFolderToggleClickRef = useRef(false)
  const pinnedDocumentIdSet = new Set(pinnedDocumentIds)
  const partitionedDocuments = partitionEditorDocumentsByAccess(documents)
  // Sort order: automatic modes order every section here (documents by
  // activity/name, folders alphabetical); manual keeps the explicit
  // arrays and the user's drag placement.
  const documentTime = (document: EditorDocumentRecord) => document.updatedAt
  const documentTitle = (document: EditorDocumentRecord) => document.title
  const orderedOwned = sortExplorerItems(partitionedDocuments.owned, sortMode, documentTime, documentTitle)
  const orderedFolders = sortExplorerFolders(folders, sortMode, (folder) => folder.title)
  const sharedDocuments = sortExplorerItems(partitionedDocuments.shared, sortMode, documentTime, documentTitle)
  const pinnedDocuments = orderPinnedExplorerItems(
    orderedOwned.filter((document) => pinnedDocumentIdSet.has(document.id)),
    pinnedDocumentIds,
    sortMode,
    (document) => document.id,
  )
  const treeDocuments = orderedOwned.filter((document) => !pinnedDocumentIdSet.has(document.id))
  const ungroupedDocuments = treeDocuments.filter((document) => !document.folderId || !folders.some((folder) => folder.id === document.folderId))
  const hasFolders = folders.length > 0
  const adoptVisibleOrderIfAutomatic = () => {
    if (sortMode === 'manual') return
    dispatch({
      desk: 'editor',
      folderIds: orderedFolders.map((folder) => folder.id),
      itemIds: [
        ...pinnedDocuments.map((document) => document.id),
        ...orderedFolders.flatMap((folder) =>
          treeDocuments.filter((document) => document.folderId === folder.id).map((document) => document.id)),
        ...ungroupedDocuments.map((document) => document.id),
        // The shared section stands below the tree; adopt its sorted order
        // too, or it reshuffles at the manual switch.
        ...sharedDocuments.map((document) => document.id),
      ],
      type: 'adoptExplorerOrder',
    })
  }
  const adoptVisibleOrderRef = useRef(adoptVisibleOrderIfAutomatic)
  adoptVisibleOrderRef.current = adoptVisibleOrderIfAutomatic
  // The file area has no search of its own: the corner's lens opens the
  // app's search window, which finds documents by their titles.

  function visibleDocumentCount(sectionId: string) {
    return visibleDocumentCounts[sectionId] ?? EXPLORER_SECTION_REVEAL_STEP
  }

  function showMoreDocuments(sectionId: string, total: number) {
    setVisibleDocumentCounts((current) => ({
      ...current,
      [sectionId]: Math.min((current[sectionId] ?? EXPLORER_SECTION_REVEAL_STEP) + EXPLORER_SECTION_REVEAL_STEP, total),
    }))
  }

  function showLessDocuments(sectionId: string) {
    setVisibleDocumentCounts((current) => ({
      ...current,
      [sectionId]: EXPLORER_SECTION_REVEAL_STEP,
    }))
  }

  useLayoutEffect(() => {
    if (!editingDocumentId) return
    documentTitleInputRef.current?.focus()
    documentTitleInputRef.current?.select()
  }, [editingDocumentId])

  useLayoutEffect(() => {
    if (!editingFolderId) return
    folderTitleInputRef.current?.focus()
    folderTitleInputRef.current?.select()
  }, [editingFolderId])

  function toggleFolder(folderId: string) {
    if (suppressFolderToggleClickRef.current) {
      suppressFolderToggleClickRef.current = false
      return
    }
    changeCollapsedFolders((current) => {
      const next = new Set(current)
      if (next.has(folderId)) {
        next.delete(folderId)
      } else {
        next.add(folderId)
      }
      return next
    })
  }

  function toggleAllFolders() {
    changeCollapsedFolders(() => (allFoldersCollapsed ? new Set() : new Set(folders.map((folder) => folder.id))))
  }

  /** A new document lands in the folder of the open one, or loose without one. */
  function createDocumentBesideOpenOne() {
    const openDocument = documents.find((document) => document.id === activeDocumentId)
    const folderId = openDocument?.folderId && folders.some((folder) => folder.id === openDocument.folderId)
      ? openDocument.folderId
      : null
    if (folderId) changeCollapsedFolders((current) => new Set([...current].filter((id) => id !== folderId)))
    requestNewDocumentFocus()
    dispatch({ folderId, title: copy.untitledDocument, type: 'createEditorDocument' })
    onChoose?.()
  }

  /** Opens the folder of the open document, shows it past a folder's cap and
   * brings its row into view. */
  function revealOpenDocument() {
    const openDocument = documents.find((document) => document.id === activeDocumentId)
    if (!openDocument) return
    const folderId = openDocument.folderId
    if (folderId) {
      changeCollapsedFolders((current) => new Set([...current].filter((id) => id !== folderId)))
      const position = treeDocuments.filter((document) => document.folderId === folderId).findIndex((document) => document.id === openDocument.id)
      setVisibleDocumentCounts((current) => ({ ...current, [folderId]: Math.max(current[folderId] ?? EXPLORER_SECTION_REVEAL_STEP, position + 1) }))
    }
    window.requestAnimationFrame(() => {
      const rows = listRef.current?.querySelectorAll<HTMLElement>('[data-editor-document-id]') ?? []
      const row = [...rows].find((candidate) => candidate.dataset.editorDocumentId === openDocument.id)
      row?.scrollIntoView({ block: 'nearest' })
      row?.querySelector<HTMLElement>('button')?.focus({ preventScroll: true })
    })
  }

  function openDocumentMenu(documentId: string, at: MenuPlace, from: HTMLElement | null) {
    treeMenuReturnRef.current = from
    setTreeMenu({ at, documentId, kind: 'document' })
  }

  function openFolderMenu(folderId: string, at: MenuPlace, from: HTMLElement | null) {
    treeMenuReturnRef.current = from
    setTreeMenu({ at, folderId, kind: 'folder' })
  }

  /** Moves a document to the end of a folder, or out of every folder. */
  function moveDocumentTo(documentId: string, folderId: string | null) {
    const siblings = folderId
      ? treeDocuments.filter((document) => document.folderId === folderId)
      : ungroupedDocuments
    if (folderId) changeCollapsedFolders((current) => new Set([...current].filter((id) => id !== folderId)))
    dispatch({
      documentId,
      folderId,
      targetIndex: siblings.filter((document) => document.id !== documentId).length,
      type: 'moveEditorDocumentToFolder',
    })
  }

  function confirmPendingDelete() {
    if (pendingDelete?.kind === 'document') dispatch({ documentId: pendingDelete.document.id, type: 'deleteEditorDocument' })
    if (pendingDelete?.kind === 'folder') dispatch({ folderId: pendingDelete.folder.id, type: 'deleteEditorFolder' })
    setPendingDelete(null)
  }

  /**
   * The keyboard in the tree. Up and down walk the visible rows, Home and End
   * reach the first and the last. Right opens a folder or steps into it, left
   * closes it or steps from a document to its folder. F2 renames, Delete asks
   * to delete, and the menu key (or Shift+F10) opens the row's menu at the row.
   * Enter and Space are the row's own click.
   */
  function handleTreeKeyDown(event: ReactKeyboardEvent<HTMLDivElement>) {
    if (!(event.target instanceof HTMLElement) || event.altKey || event.ctrlKey || event.metaKey) return
    const row = event.target.closest<HTMLElement>(TREE_ROW_SELECTOR)
    if (!row || row !== event.target) return
    const rows = [...(listRef.current?.querySelectorAll<HTMLElement>(TREE_ROW_SELECTOR) ?? [])]
    const index = rows.indexOf(row)
    const documentId = row.closest<HTMLElement>('[data-editor-document-id]')?.dataset.editorDocumentId
    const treeDocument = documentId ? documents.find((candidate) => candidate.id === documentId) : undefined
    const folderId = row.closest<HTMLElement>('[data-editor-folder-id]')?.dataset.editorFolderId
    const folder = !treeDocument && folderId ? folders.find((candidate) => candidate.id === folderId) : undefined
    const go = (next: HTMLElement | null | undefined) => {
      if (!next) return
      event.preventDefault()
      next.focus()
    }
    const menuKey = event.key === 'ContextMenu' || (event.shiftKey && event.key === 'F10')
    if (menuKey) {
      event.preventDefault()
      if (treeDocument) openDocumentMenu(treeDocument.id, menuPlaceBelow(row), row)
      else if (folder) openFolderMenu(folder.id, menuPlaceBelow(row), row)
      return
    }
    if (event.shiftKey) return
    switch (event.key) {
      case 'ArrowDown':
        go(rows[index + 1])
        break
      case 'ArrowUp':
        go(rows[index - 1])
        break
      case 'Home':
        go(rows[0])
        break
      case 'End':
        go(rows[rows.length - 1])
        break
      case 'ArrowRight':
        if (!folder) break
        event.preventDefault()
        if (collapsedFolderIds.has(folder.id)) toggleFolder(folder.id)
        else if (rows[index + 1]?.closest('[data-editor-folder-id]') === row.closest('[data-editor-folder-id]')) rows[index + 1].focus()
        break
      case 'ArrowLeft':
        if (folder) {
          if (collapsedFolderIds.has(folder.id)) break
          event.preventDefault()
          toggleFolder(folder.id)
        } else {
          go(row.closest('[data-editor-folder-id]')?.querySelector<HTMLElement>('[data-explorer-folder-toggle]'))
        }
        break
      case 'F2':
        if (treeDocument && editorDocumentRailCapabilities(treeDocument).canRename) {
          event.preventDefault()
          startDocumentTitleEdit(treeDocument)
        } else if (folder) {
          event.preventDefault()
          startFolderTitleEdit(folder)
        }
        break
      case 'Delete':
        if (treeDocument && editorDocumentRailCapabilities(treeDocument).canDelete) {
          event.preventDefault()
          setPendingDelete({ document: treeDocument, kind: 'document' })
        } else if (folder) {
          event.preventDefault()
          setPendingDelete({ folder, kind: 'folder' })
        }
        break
      default:
    }
  }

  function openDocumentFromTree(documentId: string) {
    if (suppressDocumentOpenClickRef.current) {
      suppressDocumentOpenClickRef.current = false
      return
    }
    dispatch({ documentId, type: 'openEditorDocument' })
    onChoose?.()
  }

  function startDocumentTitleEdit(document: EditorDocumentRecord) {
    setEditingDocumentId(document.id)
    setDocumentTitleDraft(document.title)
  }

  function commitDocumentTitleEdit() {
    if (!editingDocumentId) return
    const title = documentTitleDraft.trim()
    if (title) {
      dispatch({ documentId: editingDocumentId, title, type: 'renameEditorDocument' })
    }
    setEditingDocumentId(null)
    setDocumentTitleDraft('')
  }

  function cancelDocumentTitleEdit() {
    setEditingDocumentId(null)
    setDocumentTitleDraft('')
  }

  function startFolderTitleEdit(folder: EditorFolderRecord) {
    setEditingFolderId(folder.id)
    setFolderTitleDraft(folder.title)
  }

  function commitFolderTitleEdit() {
    if (!editingFolderId) return
    const title = folderTitleDraft.trim()
    if (title) {
      dispatch({ folderId: editingFolderId, title, type: 'renameEditorFolder' })
    }
    setEditingFolderId(null)
    setFolderTitleDraft('')
  }

  function cancelFolderTitleEdit() {
    setEditingFolderId(null)
    setFolderTitleDraft('')
  }

  function readFolderDropTarget(clientY: number, excludedFolderId = draggedFolderId) {
    const container = listRef.current
    if (!container) return null
    const folderElements = Array.from(container.querySelectorAll<HTMLElement>('[data-editor-draggable-folder-id]'))
      .filter((folderElement) => (
        folderElement.dataset.editorDraggableFolderId !== excludedFolderId
        && folderElement.getBoundingClientRect().height > 0
      ))
    for (const [index, folderElement] of folderElements.entries()) {
      const rect = folderElement.getBoundingClientRect()
      if (clientY < rect.top + rect.height / 2) return index
    }
    return folderElements.length
  }

  function beginFolderDrag(event: ReactPointerEvent<HTMLElement>, folderId: string) {
    if (event.button !== 0 || isExplorerActionTarget(event.target)) return
    const startX = event.clientX
    const startY = event.clientY
    let didStartDrag = false

    function startDrag(moveEvent: PointerEvent) {
      didStartDrag = true
      suppressFolderToggleClickRef.current = true
      setDraggedFolderId(folderId)
      setFolderDropTargetIndex(readFolderDropTarget(moveEvent.clientY, folderId))
    }

    function handlePointerMove(moveEvent: PointerEvent) {
      if (!didStartDrag) {
        if (!isPastExplorerDragThreshold(startX, startY, moveEvent)) return
        startDrag(moveEvent)
      }
      moveEvent.preventDefault()
      setFolderDropTargetIndex(readFolderDropTarget(moveEvent.clientY, folderId))
    }

    function finishPointerDrag(upEvent: PointerEvent) {
      const nextDropTarget = didStartDrag ? readFolderDropTarget(upEvent.clientY, folderId) : null
      cleanupPointerDrag()
      if (nextDropTarget === null) return
      adoptVisibleOrderRef.current()
      dispatch({ folderId, targetIndex: nextDropTarget, type: 'moveEditorFolder' })
    }

    function cleanupPointerDrag() {
      document.removeEventListener('pointermove', handlePointerMove)
      document.removeEventListener('pointerup', finishPointerDrag)
      document.removeEventListener('pointercancel', cleanupPointerDrag)
      setDraggedFolderId(null)
      setFolderDropTargetIndex(null)
      if (didStartDrag) {
        window.setTimeout(() => {
          suppressFolderToggleClickRef.current = false
        }, 0)
      }
    }

    document.addEventListener('pointermove', handlePointerMove)
    document.addEventListener('pointerup', finishPointerDrag)
    document.addEventListener('pointercancel', cleanupPointerDrag)
  }

  function readDocumentDropTarget(clientY: number, excludedDocumentId = draggedDocumentId): EditorDocumentDropTarget | null {
    const container = listRef.current
    if (!container) return null
    const sectionElements = Array.from(container.querySelectorAll<HTMLElement>('[data-editor-document-section]'))
      .filter((sectionElement) => sectionElement.getBoundingClientRect().height > 0)
    if (sectionElements.length === 0) return null
    const sectionElement = sectionElements.find((candidate) => {
      const rect = candidate.getBoundingClientRect()
      return clientY >= rect.top - 8 && clientY <= rect.bottom + 8
    }) ?? sectionElements.reduce((nearest, candidate) => {
      const nearestRect = nearest.getBoundingClientRect()
      const candidateRect = candidate.getBoundingClientRect()
      const nearestDistance = Math.min(Math.abs(clientY - nearestRect.top), Math.abs(clientY - nearestRect.bottom))
      const candidateDistance = Math.min(Math.abs(clientY - candidateRect.top), Math.abs(clientY - candidateRect.bottom))
      return candidateDistance < nearestDistance ? candidate : nearest
    })
    const folderKey = sectionElement.dataset.editorFolderId ?? '__ungrouped__'
    const folderId = folderKey === '__ungrouped__' ? null : folderKey
    const documentElements = Array.from(sectionElement.querySelectorAll<HTMLElement>('[data-editor-document-id]'))
      .filter((documentElement) => (
        documentElement.dataset.editorDocumentId !== excludedDocumentId
        && documentElement.getBoundingClientRect().height > 0
      ))
    for (const [index, documentElement] of documentElements.entries()) {
      const rect = documentElement.getBoundingClientRect()
      if (clientY < rect.top + rect.height / 2) return { folderId, targetIndex: index }
    }
    return { folderId, targetIndex: documentElements.length }
  }

  function beginDocumentDrag(event: ReactPointerEvent<HTMLElement>, documentId: string) {
    if (event.button !== 0 || isExplorerActionTarget(event.target)) return
    const startX = event.clientX
    const startY = event.clientY
    let didStartDrag = false

    function startDrag(moveEvent: PointerEvent) {
      didStartDrag = true
      suppressDocumentOpenClickRef.current = true
      setDraggedDocumentId(documentId)
      setDocumentDropTarget(readDocumentDropTarget(moveEvent.clientY, documentId))
    }

    function handlePointerMove(moveEvent: PointerEvent) {
      if (!didStartDrag) {
        if (!isPastExplorerDragThreshold(startX, startY, moveEvent)) return
        startDrag(moveEvent)
      }
      moveEvent.preventDefault()
      setDocumentDropTarget(readDocumentDropTarget(moveEvent.clientY, documentId))
    }

    function finishPointerDrag(upEvent: PointerEvent) {
      const nextDropTarget = didStartDrag ? readDocumentDropTarget(upEvent.clientY, documentId) : null
      cleanupPointerDrag()
      if (!nextDropTarget) return
      adoptVisibleOrderRef.current()
      dispatch({
        documentId,
        folderId: nextDropTarget.folderId,
        targetIndex: nextDropTarget.targetIndex,
        type: 'moveEditorDocumentToFolder',
      })
    }

    function cleanupPointerDrag() {
      document.removeEventListener('pointermove', handlePointerMove)
      document.removeEventListener('pointerup', finishPointerDrag)
      document.removeEventListener('pointercancel', cleanupPointerDrag)
      setDraggedDocumentId(null)
      setDocumentDropTarget(null)
      if (didStartDrag) {
        window.setTimeout(() => {
          suppressDocumentOpenClickRef.current = false
        }, 0)
      }
    }

    document.addEventListener('pointermove', handlePointerMove)
    document.addEventListener('pointerup', finishPointerDrag)
    document.addEventListener('pointercancel', cleanupPointerDrag)
  }

  // A new document starts from the sidebar's "+ New document" (the frame), so
  // the list only carries what fills and orders it: a report import, sorting
  // and new folders.
  const menuDocument = treeMenu?.kind === 'document' ? documents.find((document) => document.id === treeMenu.documentId) : undefined
  const menuFolder = treeMenu?.kind === 'folder' ? folders.find((folder) => folder.id === treeMenu.folderId) : undefined
  const menuCapabilities = menuDocument ? editorDocumentRailCapabilities(menuDocument) : null
  const menuDocumentPinned = menuDocument ? pinnedDocumentIdSet.has(menuDocument.id) : false

  return (
    <aside aria-label={copy.documents} className="inqtrix-contained-panel flex h-full w-full min-w-0 flex-col">
      {/* The file area's own row of tools: what it holds, and what one does
          to all of it. Creating a document lives here, not in the frame. */}
      <ExplorerListHead
        data-editor-tree-toolbar
        actions={(
          <>
            <TooltipButton label={t.frame.newDocument} onClick={createDocumentBesideOpenOne}>
              <FilePlus className="icon-md" />
            </TooltipButton>
            <TooltipButton label={copy.createFolder} onClick={() => dispatch({ title: copy.createFolder, type: 'createEditorFolder' })}>
              <FolderPlus className="icon-md" />
            </TooltipButton>
            <ExplorerSortMenu
              mode={sortMode}
              onChangeMode={(mode) => dispatch({ desk: 'editor', mode, type: 'setExplorerSortMode' })}
            />
            <TooltipButton
              disabled={!hasFolders}
              label={allFoldersCollapsed ? copy.expandAllFolders : copy.collapseAllFolders}
              onClick={toggleAllFolders}
            >
              {allFoldersCollapsed ? <UnfoldVertical className="icon-md" /> : <FoldVertical className="icon-md" />}
            </TooltipButton>
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button aria-label={copy.treeMore} className="shrink-0" size="icon" type="button" variant="ghost">
                  <MoreHorizontal className="icon-md" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="w-max max-w-72">
                <DropdownMenuItem disabled={!activeDocumentId} onSelect={revealOpenDocument}>
                  <Crosshair className="text-muted-foreground" />
                  {copy.revealOpenDocument}
                </DropdownMenuItem>
                <DropdownMenuSub>
                  <DropdownMenuSubTrigger>
                    <BookOpen className="text-muted-foreground" />
                    {copy.importReport}
                  </DropdownMenuSubTrigger>
                  <DropdownMenuSubContent className="max-h-80 w-64 overflow-y-auto">
                    {reportOptions.length === 0 ? (
                      <p className="px-2 py-1.5 t-meta text-muted-foreground">{copy.noReports}</p>
                    ) : reportOptions.map((report) => (
                      <DropdownMenuItem
                        key={report.runId}
                        onSelect={() => dispatch({ runId: report.runId, type: 'importResearchReportToEditor' })}
                      >
                        <span className="min-w-0">
                          <span className="block truncate">@research:{report.label}</span>
                          <span className="block truncate t-meta-sm text-muted-foreground">{report.title}</span>
                        </span>
                      </DropdownMenuItem>
                    ))}
                  </DropdownMenuSubContent>
                </DropdownMenuSub>
              </DropdownMenuContent>
            </DropdownMenu>
          </>
        )}
      >
        {copy.documents}
      </ExplorerListHead>
      <ScrollArea className="min-h-0 flex-1">
        <div className="inqtrix-explorer-list space-y-0.5 px-2 pb-2" onKeyDown={handleTreeKeyDown} ref={listRef}>
          {pinnedDocuments.length > 0 ? (
            <section className="space-y-0.5">
              <ExplorerSectionLabel className="pt-0">{copy.pinned}</ExplorerSectionLabel>
              {pinnedDocuments.map((document) => (
                <EditorDocumentTreeItem
                  beginDocumentDrag={beginDocumentDrag}
                  cancelTitleEdit={cancelDocumentTitleEdit}
                  commitTitleEdit={commitDocumentTitleEdit}
                  copy={copy}
                  document={document}
                  isActive={activeDocumentId === document.id}
                  isDragging={draggedDocumentId === document.id}
                  isEditing={editingDocumentId === document.id}
                  isNested={false}
                  isPinned
                  isRunning={runningDocumentId === document.id}
                  key={document.id}
                  onDelete={() => setPendingDelete({ document, kind: 'document' })}
                  onDetails={onDocumentDetails ? () => onDocumentDetails(document) : undefined}
                  onDraftChange={setDocumentTitleDraft}
                  onMenu={(at, from) => openDocumentMenu(document.id, at, from)}
                  onOpen={() => openDocumentFromTree(document.id)}
                  onPrefetch={() => onPrefetchDocument?.(document.id)}
                  onTogglePinned={() => dispatch({ documentId: document.id, type: 'togglePinnedEditorDocument' })}
                  showAfterIndicator={false}
                  showBeforeIndicator={false}
                  startTitleEdit={startDocumentTitleEdit}
                  titleDraft={documentTitleDraft}
                  titleInputRef={documentTitleInputRef}
                />
              ))}
            </section>
          ) : null}
          <div className="space-y-0.5" data-editor-owned-documents>
            {/* The toolbar names the file area; the tree needs a title of its
                own only below another section. */}
            {pinnedDocuments.length > 0 ? (
              <ExplorerSectionLabel>
                {translations[locale].editorWorkspace.myDocuments}
              </ExplorerSectionLabel>
            ) : null}
          {orderedFolders.map((folder, folderIndex) => {
            const isExpanded = !collapsedFolderIds.has(folder.id)
            const isDraggingFolder = draggedFolderId === folder.id
            const showFolderBeforeIndicator = folderDropTargetIndex === folderIndex
            const showFolderAfterIndicator = folderDropTargetIndex === folders.length && folderIndex === folders.length - 1
            const showDropFrame = documentDropTarget?.folderId === folder.id
            const folderDocuments = treeDocuments.filter((document) => document.folderId === folder.id)
            const visibleCount = visibleDocumentCount(folder.id)
            return (
              <section
                className={cn(
                  'relative transition-colors',
                  showDropFrame && 'bg-brand-subtle/45',
                  isDraggingFolder && 'scale-[0.995] opacity-80 shadow-float ring-1 ring-ring/40',
                )}
                data-editor-document-section
                data-editor-draggable-folder-id={folder.id}
                data-editor-folder-id={folder.id}
                key={folder.id}
              >
                {showFolderBeforeIndicator ? <DropIndicator className="-top-1" /> : null}
                {showFolderAfterIndicator ? <DropIndicator className="-bottom-1" /> : null}
                <ExplorerFolderRow
                  onPointerDown={(event) => beginFolderDrag(event, folder.id)}
                  actions={(
                    <Button
                      aria-label={`${copy.options}: ${folder.title}`}
                      className="shrink-0"
                      onClick={(event) => openFolderMenu(folder.id, menuPlaceBelow(event.currentTarget), event.currentTarget)}
                      size="icon"
                      type="button"
                      variant="ghost"
                    >
                      <MoreHorizontal className="icon-sm" />
                    </Button>
                  )}
                  onContextMenu={(event) => {
                    event.preventDefault()
                    openFolderMenu(folder.id, { x: event.clientX, y: event.clientY }, event.currentTarget.querySelector<HTMLElement>('[data-explorer-folder-toggle]'))
                  }}
                >
                  {editingFolderId === folder.id ? (
                    <span className="flex min-w-0 items-center gap-2" data-explorer-action>
                      <ExplorerRowIcon><FolderOpen className="icon-sm" /></ExplorerRowIcon>
                      <input
                        aria-label={copy.renameFolder}
                        className="min-w-0 flex-1 rounded-sm border-0 bg-background/85 px-1.5 py-0.5 t-list text-foreground outline-none focus-visible:ring-1 focus-visible:ring-ring"
                        onBlur={commitFolderTitleEdit}
                        onChange={(event) => setFolderTitleDraft(event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === 'Enter') {
                            event.preventDefault()
                            commitFolderTitleEdit()
                          }
                          if (event.key === 'Escape') {
                            event.preventDefault()
                            cancelFolderTitleEdit()
                          }
                        }}
                        ref={folderTitleInputRef}
                        value={folderTitleDraft}
                      />
                    </span>
                  ) : (
                    <ExplorerFolderToggle
                      expanded={isExpanded}
                      icon={isExpanded ? <FolderOpen className="icon-sm shrink-0" /> : <Folder className="icon-sm shrink-0" />}
                      label={`${isExpanded ? copy.hideTree : copy.showTree}: ${folder.title}`}
                      onDoubleClick={(event) => {
                        event.preventDefault()
                        startFolderTitleEdit(folder)
                      }}
                      onToggle={() => toggleFolder(folder.id)}
                      title={folder.title}
                    />
                  )}
                </ExplorerFolderRow>
                {isExpanded ? (
                  <ExplorerBranch level={1}>
                    {folderDocuments.slice(0, visibleCount).map((document, index) => (
                      <EditorDocumentTreeItem
                        beginDocumentDrag={beginDocumentDrag}
                        cancelTitleEdit={cancelDocumentTitleEdit}
                        commitTitleEdit={commitDocumentTitleEdit}
                        copy={copy}
                        document={document}
                        isActive={activeDocumentId === document.id}
                        isDragging={draggedDocumentId === document.id}
                        isEditing={editingDocumentId === document.id}
                        isNested
                        isPinned={false}
                        isRunning={runningDocumentId === document.id}
                        key={document.id}
                        onDelete={() => setPendingDelete({ document, kind: 'document' })}
                        onDetails={onDocumentDetails ? () => onDocumentDetails(document) : undefined}
                        onDraftChange={setDocumentTitleDraft}
                        onMenu={(at, from) => openDocumentMenu(document.id, at, from)}
                        onOpen={() => openDocumentFromTree(document.id)}
                        onPrefetch={() => onPrefetchDocument?.(document.id)}
                        onTogglePinned={() => dispatch({ documentId: document.id, type: 'togglePinnedEditorDocument' })}
                        showAfterIndicator={documentDropTarget?.folderId === folder.id && documentDropTarget.targetIndex === Math.min(visibleCount, folderDocuments.length) && index === Math.min(visibleCount, folderDocuments.length) - 1}
                        showBeforeIndicator={documentDropTarget?.folderId === folder.id && documentDropTarget.targetIndex === index}
                        startTitleEdit={startDocumentTitleEdit}
                        titleDraft={documentTitleDraft}
                        titleInputRef={documentTitleInputRef}
                      />
                    ))}
                    <ExplorerRevealControls
                      onShowLess={() => showLessDocuments(folder.id)}
                      onShowMore={() => showMoreDocuments(folder.id, folderDocuments.length)}
                      showLessLabel={copy.showLess}
                      showMoreLabel={copy.showMore}
                      total={folderDocuments.length}
                      visibleCount={visibleCount}
                    />
                    {/* An empty folder says so under its name, and while a
                        document is carried, what dropping it here does. */}
                    {folderDocuments.length === 0 ? (
                      <p
                        className="flex min-h-control-sm items-center pl-15 t-meta text-muted-foreground"
                        data-editor-folder-empty
                      >
                        {draggedDocumentId ? copy.dropIntoFolder : copy.emptyFolder}
                      </p>
                    ) : null}
                  </ExplorerBranch>
                ) : null}
              </section>
            )
          })}
          {ungroupedDocuments.length > 0 || documents.length === 0 || hasFolders ? (
            <section
              className={cn('relative space-y-0.5 rounded-md', documentDropTarget?.folderId === null && 'bg-brand-subtle/30')}
              data-editor-document-section
              data-editor-folder-id="__ungrouped__"
            >
              {/* No cap: the ungrouped list is the rail itself. */}
              {ungroupedDocuments.map((document, index) => (
                <EditorDocumentTreeItem
                  beginDocumentDrag={beginDocumentDrag}
                  cancelTitleEdit={cancelDocumentTitleEdit}
                  commitTitleEdit={commitDocumentTitleEdit}
                  copy={copy}
                  document={document}
                  isActive={activeDocumentId === document.id}
                  isDragging={draggedDocumentId === document.id}
                  isEditing={editingDocumentId === document.id}
                  isNested={false}
                  isPinned={false}
                  isRunning={runningDocumentId === document.id}
                  key={document.id}
                  onDelete={() => setPendingDelete({ document, kind: 'document' })}
                  onDetails={onDocumentDetails ? () => onDocumentDetails(document) : undefined}
                  onDraftChange={setDocumentTitleDraft}
                  onMenu={(at, from) => openDocumentMenu(document.id, at, from)}
                  onOpen={() => openDocumentFromTree(document.id)}
                  onPrefetch={() => onPrefetchDocument?.(document.id)}
                  onTogglePinned={() => dispatch({ documentId: document.id, type: 'togglePinnedEditorDocument' })}
                  showAfterIndicator={documentDropTarget?.folderId === null && documentDropTarget.targetIndex === ungroupedDocuments.length && index === ungroupedDocuments.length - 1}
                  showBeforeIndicator={documentDropTarget?.folderId === null && documentDropTarget.targetIndex === index}
                  startTitleEdit={startDocumentTitleEdit}
                  titleDraft={documentTitleDraft}
                  titleInputRef={documentTitleInputRef}
                />
              ))}
              {documents.length === 0 ? (
                <p className="px-2 py-6 text-center text-xs text-muted-foreground">{copy.noDocuments}</p>
              ) : null}
            </section>
          ) : null}
          </div>
          {sharedDocuments.length > 0 ? (
            <section className="space-y-0.5" data-editor-shared-documents>
              <ExplorerSectionLabel
                actions={(
                  <span className="t-hint tabular-nums text-muted-foreground">
                    <span aria-hidden="true">{sharedDocuments.length}</span>
                    <span className="sr-only">
                      {sharedDocuments.length} {t.sharing.sharedBadge}
                    </span>
                  </span>
                )}
              >
                {t.sharing.sharedWithMe}
              </ExplorerSectionLabel>
              {/* No cap: shared documents are their own list, not a folder. */}
              {sharedDocuments.map((document) => (
                  <EditorDocumentTreeItem
                    beginDocumentDrag={beginDocumentDrag}
                    cancelTitleEdit={cancelDocumentTitleEdit}
                    commitTitleEdit={commitDocumentTitleEdit}
                    copy={copy}
                    document={document}
                    isActive={activeDocumentId === document.id}
                    isDragging={false}
                    isEditing={false}
                    isNested={false}
                    isPinned={false}
                    isRunning={runningDocumentId === document.id}
                    key={document.id}
                    onDelete={() => undefined}
                    onDetails={onDocumentDetails ? () => onDocumentDetails(document) : undefined}
                    onDraftChange={setDocumentTitleDraft}
                    onMenu={(at, from) => openDocumentMenu(document.id, at, from)}
                    onOpen={() => openDocumentFromTree(document.id)}
                    onPrefetch={() => onPrefetchDocument?.(document.id)}
                    onTogglePinned={() => undefined}
                    showAfterIndicator={false}
                    showBeforeIndicator={false}
                    startTitleEdit={startDocumentTitleEdit}
                    titleDraft={documentTitleDraft}
                    titleInputRef={documentTitleInputRef}
                  />
                ))}
            </section>
          ) : null}
        </div>
      </ScrollArea>
      <EditorOutlineSection copy={copy} onJump={onChoose} />
      <PointerMenu
        at={treeMenu?.at ?? null}
        className="w-max min-w-48 max-w-72"
        label={menuDocument?.title ?? menuFolder?.title ?? copy.documents}
        onClose={() => setTreeMenu(null)}
        returnFocus={() => treeMenuReturnRef.current}
      >
        {menuDocument && menuCapabilities ? (
          <>
            <DropdownMenuItem onSelect={() => openDocumentFromTree(menuDocument.id)}>
              <FileText className="text-muted-foreground" />
              {copy.openDocument}
            </DropdownMenuItem>
            {menuCapabilities.canRename ? (
              <DropdownMenuItem onSelect={() => startDocumentTitleEdit(menuDocument)}>
                <PencilLine className="text-muted-foreground" />
                {copy.renameDocument}
                <DropdownMenuShortcut>F2</DropdownMenuShortcut>
              </DropdownMenuItem>
            ) : null}
            {menuCapabilities.canDelete ? (
              <DropdownMenuItem onSelect={() => dispatch({ documentId: menuDocument.id, type: 'togglePinnedEditorDocument' })}>
                {menuDocumentPinned ? <PinOff className="text-muted-foreground" /> : <Pin className="text-muted-foreground" />}
                {menuDocumentPinned ? copy.unpinDocument : copy.pinDocument}
              </DropdownMenuItem>
            ) : null}
            {menuCapabilities.canDrag && hasFolders ? (
              <DropdownMenuSub>
                <DropdownMenuSubTrigger>
                  <FolderOpen className="text-muted-foreground" />
                  {copy.moveDocument}
                </DropdownMenuSubTrigger>
                <DropdownMenuSubContent className="max-h-80 w-max min-w-40 max-w-64 overflow-y-auto">
                  {orderedFolders.map((folder) => (
                    <DropdownMenuItem
                      disabled={menuDocument.folderId === folder.id}
                      key={folder.id}
                      onSelect={() => moveDocumentTo(menuDocument.id, folder.id)}
                    >
                      <Folder className="text-muted-foreground" />
                      <span className="min-w-0 truncate">{folder.title}</span>
                    </DropdownMenuItem>
                  ))}
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    disabled={!menuDocument.folderId || !folders.some((folder) => folder.id === menuDocument.folderId)}
                    onSelect={() => moveDocumentTo(menuDocument.id, null)}
                  >
                    {copy.moveOutOfFolders}
                  </DropdownMenuItem>
                </DropdownMenuSubContent>
              </DropdownMenuSub>
            ) : null}
            {menuCapabilities.canOpenDetails && onDocumentDetails ? (
              <DropdownMenuItem onSelect={() => onDocumentDetails(menuDocument)}>
                <Info className="text-muted-foreground" />
                {translations[locale].editorWorkspace.documentDetails}
              </DropdownMenuItem>
            ) : null}
            {menuCapabilities.canDelete ? (
              <>
                <DropdownMenuSeparator />
                <DropdownMenuItem
                  className="text-destructive focus:text-destructive"
                  onSelect={() => setPendingDelete({ document: menuDocument, kind: 'document' })}
                >
                  <Trash2 />
                  {copy.deleteDocument}
                  <DropdownMenuShortcut>{copy.deleteKey}</DropdownMenuShortcut>
                </DropdownMenuItem>
              </>
            ) : null}
          </>
        ) : menuFolder ? (
          <>
            <DropdownMenuItem
              onSelect={() => {
                changeCollapsedFolders((current) => new Set([...current].filter((id) => id !== menuFolder.id)))
                requestNewDocumentFocus()
                dispatch({ folderId: menuFolder.id, title: copy.untitledDocument, type: 'createEditorDocument' })
                onChoose?.()
              }}
            >
              <FilePlus className="text-muted-foreground" />
              {t.frame.newDocument}
            </DropdownMenuItem>
            <DropdownMenuItem onSelect={() => startFolderTitleEdit(menuFolder)}>
              <PencilLine className="text-muted-foreground" />
              {copy.renameFolder}
              <DropdownMenuShortcut>F2</DropdownMenuShortcut>
            </DropdownMenuItem>
            <DropdownMenuSeparator />
            <DropdownMenuItem
              className="text-destructive focus:text-destructive"
              onSelect={() => setPendingDelete({ folder: menuFolder, kind: 'folder' })}
            >
              <Trash2 />
              {copy.deleteFolder}
              <DropdownMenuShortcut>{copy.deleteKey}</DropdownMenuShortcut>
            </DropdownMenuItem>
          </>
        ) : null}
      </PointerMenu>
      <EditorDeleteDialog
        locale={locale}
        onCancel={() => setPendingDelete(null)}
        onConfirm={confirmPendingDelete}
        target={pendingDelete?.kind === 'folder'
          ? { kind: 'folder', title: pendingDelete.folder.title }
          : pendingDelete ? { kind: 'document', title: pendingDelete.document.title } : null}
      />
    </aside>
  )
}

/**
 * Asks once before a document or a folder is deleted: a document is gone for
 * good, and a folder sets its documents loose.
 */
function EditorDeleteDialog({
  locale,
  onCancel,
  onConfirm,
  target,
}: {
  locale: 'de' | 'en'
  onCancel: () => void
  onConfirm: () => void
  target: { kind: 'document' | 'folder'; title: string } | null
}) {
  const copy = editorCopy[locale]
  return (
    <Dialog
      closeLabel={translations[locale].common.close}
      footer={(
        <>
          <Button onClick={onCancel} type="button" variant="outline">{copy.cancel}</Button>
          <Button data-editor-confirm-delete onClick={onConfirm} type="button" variant="destructive">{copy.deleteConfirm}</Button>
        </>
      )}
      onClose={onCancel}
      open={target !== null}
      title={target?.kind === 'folder' ? copy.deleteFolderQuestion : copy.deleteDocumentQuestion}
    >
      <p className="t-body text-foreground">
        {target
          ? fill(target.kind === 'folder' ? copy.deleteFolderConsequence : copy.deleteDocumentConsequence, { title: target.title })
          : null}
      </p>
    </Dialog>
  )
}

function EditorDocumentTreeItem({
  beginDocumentDrag,
  cancelTitleEdit,
  commitTitleEdit,
  copy,
  document,
  isActive,
  isDragging,
  isEditing,
  isNested,
  isPinned,
  isRunning,
  onDelete,
  onDetails,
  onDraftChange,
  onMenu,
  onOpen,
  onPrefetch,
  onTogglePinned,
  showAfterIndicator,
  showBeforeIndicator,
  startTitleEdit,
  titleDraft,
  titleInputRef,
}: {
  beginDocumentDrag: (event: ReactPointerEvent<HTMLElement>, documentId: string) => void
  cancelTitleEdit: () => void
  commitTitleEdit: () => void
  copy: EditorCopy
  document: EditorDocumentRecord
  isActive: boolean
  isDragging: boolean
  isEditing: boolean
  isNested: boolean
  isPinned: boolean
  isRunning: boolean
  onDelete: () => void
  onDetails?: () => void
  onDraftChange: (value: string) => void
  /** Opens the tree's menu for this document at a place of the window. */
  onMenu: (at: MenuPlace, from: HTMLElement | null) => void
  onOpen: () => void
  onPrefetch?: () => void
  onTogglePinned: () => void
  showAfterIndicator: boolean
  showBeforeIndicator: boolean
  startTitleEdit: (document: EditorDocumentRecord) => void
  titleDraft: string
  titleInputRef: RefObject<HTMLInputElement | null>
}) {
  const { locale, t } = useLocale()
  const permission = sharePermissionLabel(document.access?.permission ?? 'view', locale, {
    edit: t.sharing.permissionEdit,
    view: t.sharing.permissionView,
  })
  const ownerName = document.access?.owner?.name
    ?? (translations[locale].editorWorkspace.unknownUser)
  const shareDetails = fill(t.sharing.sharedBy, { name: ownerName })
    .concat(` · ${permission}`)
  // One grammar for every row: the leading icon says who is involved, the
  // trailing hover actions say what can be done — and the details action
  // appears exactly where a details page exists.
  const rowKind = editorDocumentRowKind(document)
  const railCapabilities = editorDocumentRailCapabilities(document)
  const detailsLabel = translations[locale].editorWorkspace.documentDetails
  const title = (
    <span
      className="flex min-w-0 items-center gap-1.5"
      title={document.recovery
        ? translations[locale].editorWorkspace.localRecoveryArtifact
        : rowKind === 'shared-with-me' ? shareDetails : undefined}
    >
      <span className="min-w-0 truncate">{document.title}</span>
      {document.recovery ? (
        <span className="shrink-0 rounded-sm border border-warning/40 bg-warning-subtle px-1 py-0.5 t-hint text-foreground">
          Recovery
        </span>
      ) : null}
    </span>
  )
  // The icon at the start tells a document from a folder; who else is
  // involved stands at the row's end, where a document's states stand.
  const sharedSign = railCapabilities.leadingRole === 'file' ? null : (
    <Users
      aria-label={rowKind === 'owned-shared' ? t.sharing.collaborationBadge : t.sharing.sharedBadge}
      className="icon-sm shrink-0 text-muted-foreground"
    />
  )
  const detailsAction = onDetails ? {
    ariaLabel: `${detailsLabel}: ${document.title}`,
    icon: <Info className="icon-sm" />,
    label: detailsLabel,
    onSelect: onDetails,
  } : null
  const ownerActions = [
    // A private document has no details page — offering the icon would open
    // an unrelated activation gate, so it only appears once details exist.
    ...(railCapabilities.canOpenDetails && detailsAction ? [detailsAction] : []),
    {
      ariaLabel: `${isPinned ? copy.unpinDocument : copy.pinDocument}: ${document.title}`,
      icon: isPinned ? <PinOff className="icon-sm" /> : <Pin className="icon-sm" />,
      label: isPinned ? copy.unpinDocument : copy.pinDocument,
      onSelect: onTogglePinned,
    },
    {
      ariaLabel: `${copy.deleteDocument}: ${document.title}`,
      destructive: true,
      icon: <Trash2 className="icon-sm" />,
      label: copy.deleteDocument,
      onSelect: onDelete,
    },
  ]

  return (
    <div
      className="group/editor-document relative"
      data-editor-document-id={document.id}
      onContextMenu={(event) => {
        // The menu of the row replaces the browser's, but not inside the
        // field that renames the document.
        if (event.target instanceof HTMLInputElement) return
        event.preventDefault()
        onMenu({ x: event.clientX, y: event.clientY }, event.currentTarget.querySelector<HTMLElement>('[data-explorer-cells]'))
      }}
      onFocusCapture={onPrefetch}
      onPointerEnter={onPrefetch}
    >
      {showBeforeIndicator ? <DropIndicator className="-top-1" /> : null}
      {showAfterIndicator ? <DropIndicator className="-bottom-1" /> : null}
      <ExplorerHistoryRow
        actions={railCapabilities.canDelete ? ownerActions : detailsAction ? [detailsAction] : []}
        active={isActive}
        dragging={isDragging}
        indicator={isRunning || sharedSign ? (
          <>
            {sharedSign}
            {isRunning ? <ExplorerRunningIndicator label={copy.runningSuggestion} /> : null}
          </>
        ) : undefined}
        leading={<ExplorerRowIcon><FileText aria-hidden="true" className="icon-sm" /></ExplorerRowIcon>}
        level={isNested ? 2 : 1}
        onPointerDown={railCapabilities.canDrag
          ? (event) => beginDocumentDrag(event, document.id)
          : undefined}
        onSelect={onOpen}
        onStartRename={railCapabilities.canRename ? () => startTitleEdit(document) : undefined}
        renameEditor={railCapabilities.canRename && isEditing ? (
          <ExplorerHistoryTitleInput
            inputRef={titleInputRef}
            label={copy.renameDocument}
            onCancel={cancelTitleEdit}
            onChange={onDraftChange}
            onCommit={commitTitleEdit}
            value={titleDraft}
          />
        ) : undefined}
        renameLabel={railCapabilities.canRename ? copy.renameDocument : undefined}
        // Like the sidebar's other rows a document shows its title alone.
        timeLabel=""
        title={title}
      />
    </div>
  )
}

function DropIndicator({ className }: { className?: string }) {
  return (
    <span className={cn('pointer-events-none absolute left-1 right-1 z-20 h-0.5 rounded-full bg-brand shadow-[0_0_0_1px_var(--background)]', className)} />
  )
}

function countEditorDocumentWords(markdown: string): number {
  return markdown.match(/[\p{L}\p{N}]+(?:['’\u2010-\u2015][\p{L}\p{N}]+)*/gu)
    ?.length ?? 0
}

/**
 * The header control that collapses and expands the comments panel. It stays
 * at the trailing edge of the editor header across the document/empty-state
 * swap, so it never moves and a collapsed panel always has a reopen path.
 */
function EditorCommentsToggle({
  copy,
  dispatch,
  onToggle,
  visible,
}: {
  copy: EditorCopy
  dispatch: Dispatch<ResearchDeskAction>
  onToggle?: (visible: boolean) => void
  visible: boolean
}) {
  return (
    <PanelToggle
      collapseLabel={copy.hideComments}
      controlsId={EDITOR_COMMENTS_PANEL_ID}
      expandLabel={copy.showComments}
      expanded={visible}
      onToggle={(next) => {
        if (onToggle) {
          onToggle(next)
          return
        }
        dispatch({ isVisible: next, type: 'setEditorCommentPanelVisible' })
      }}
      side="right"
    />
  )
}

export function editorRecoveryMarkdown({
  commentDrafts,
  documentMarkdown,
  locale,
  title,
}: {
  commentDrafts: readonly string[]
  documentMarkdown: string
  locale: 'de' | 'en'
  title: string
}): string {
  const normalizedTitle = title.replace(/\s+/g, ' ').trim()
  const body = documentMarkdown.trim()
    || `# ${normalizedTitle || (translations[locale].editorWorkspace.recoveredDocument)}`
  if (commentDrafts.length === 0) return body
  const sectionTitle = translations[locale].editorWorkspace.unsentCommentDrafts
  const drafts = commentDrafts.map((draft, index) => (
    `### ${translations[locale].editorWorkspace.draft} ${index + 1}\n\n${draft}`
  ))
  return `${body}\n\n---\n\n## ${sectionTitle}\n\n${drafts.join('\n\n')}`
}

/** What an export into a Word template wants the user to know. A menu is closed by then, so it has its own bar. */
function EditorWordTemplateNotice({
  copy,
  messages,
  onDismiss,
}: {
  copy: EditorCopy
  messages: string[]
  onDismiss: () => void
}) {
  return (
    <div
      className="flex flex-wrap items-center gap-2 border-b border-warning/40 bg-warning-subtle px-3 py-2"
      data-editor-word-template-notice
      role="alert"
    >
      <AlertTriangle className="icon-sm shrink-0 text-warning" />
      <div className="t-meta min-w-64 flex-1 text-foreground">
        {messages.map((message) => <p key={message}>{message}</p>)}
      </div>
      <Button onClick={onDismiss} size="sm" type="button" variant="ghost">
        {copy.exportTemplateNoticeDismiss}
      </Button>
    </div>
  )
}

/** A local recovery copy: why it exists, and the two decisions it offers. */
export function EditorRecoveryBar({
  locale,
  onDiscard,
  onSaveAsNew,
  reason,
}: {
  locale: 'de' | 'en'
  onDiscard: () => void
  onSaveAsNew: () => void
  reason: EditorDocumentRecoveryReason
}) {
  const copy = editorCopy[locale]
  return (
    <div
      className="flex flex-wrap items-center gap-2 border-b border-warning/40 bg-warning-subtle px-3 py-2"
      data-editor-recovery-artifact={reason}
      role="alert"
    >
      <AlertTriangle className="icon-sm shrink-0 text-warning" />
      <p className="t-meta min-w-64 flex-1 text-foreground">
        {reason === 'generation_replaced'
          ? copy.recoveryGenerationReplaced
          : copy.recoveryRemoteDeleted}
      </p>
      <Button onClick={onSaveAsNew} size="sm" type="button" variant="outline">
        {copy.recoverySaveAsNew}
      </Button>
      <Button onClick={onDiscard} size="sm" type="button" variant="ghost">
        {copy.recoveryDiscard}
      </Button>
    </div>
  )
}

/** What an open document says about local recovery copies: a recovery copy
 * shows its own bar; the original of a replaced generation whose unsaved
 * state became a copy shows the notice that opens it; every other document
 * shows nothing. */
export function EditorDocumentRecoveryNotice({
  dispatch,
  document,
  documents,
  locale,
}: {
  dispatch: Dispatch<ResearchDeskAction>
  document: EditorDocumentRecord
  documents: Readonly<Record<string, EditorDocumentRecord>>
  locale: 'de' | 'en'
}) {
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const recoveryCopy = useMemo(() => (
    document.recovery ? null : replacedGenerationRecoveryCopy(documents, document.id)
  ), [document.id, document.recovery, documents])
  if (document.recovery) {
    return (
      <>
        <EditorRecoveryBar
          locale={locale}
          reason={document.recovery.reason}
          onDiscard={() => setConfirmingDelete(true)}
          onSaveAsNew={() => dispatch({
            documentId: document.id,
            type: 'promoteEditorRecoveryDocument',
          })}
        />
        <EditorDeleteDialog
          locale={locale}
          onCancel={() => setConfirmingDelete(false)}
          onConfirm={() => {
            setConfirmingDelete(false)
            dispatch({ documentId: document.id, type: 'deleteEditorDocument' })
          }}
          target={confirmingDelete ? { kind: 'document', title: document.title } : null}
        />
      </>
    )
  }
  if (!recoveryCopy) return null
  return (
    <CollaborationRecoveryCopyNotice
      locale={locale}
      onOpenCopy={() => dispatch({
        documentId: recoveryCopy.id,
        type: 'openEditorDocument',
      })}
    />
  )
}

/** The original a conflict copy is compared with: the document whose
 * version the copy's text could not be merged with, as it is now. `null`
 * when `documentId` names no conflict copy of this session, or its original
 * is gone. */
export function conflictCopyOriginal(
  conflictCopies: readonly EditorConflictCopy[],
  documents: Readonly<Record<string, EditorDocumentRecord>>,
  documentId: string,
): EditorDocumentRecord | null {
  const entry = conflictCopies.find((candidate) => candidate.copyDocumentId === documentId)
  return entry ? documents[entry.originalDocumentId] ?? null : null
}

/** What an open document says about the conflict copies of this session.
 * A copy shows a bar: whose version it holds, a comparison with the
 * original's current text, and deleting the copy. An original whose own
 * version went to a copy shows a calm notice that opens the newest copy;
 * the notice shows whenever that original is opened. Every other document
 * shows nothing. */
export function EditorConflictCopyNotice({
  comparing,
  conflictCopies,
  dispatch,
  document,
  documents,
  locale,
  onCompareChange,
}: {
  /** Whether the copy shows the comparison with its original. */
  comparing: boolean
  conflictCopies: readonly EditorConflictCopy[]
  dispatch: Dispatch<ResearchDeskAction>
  document: EditorDocumentRecord
  documents: Readonly<Record<string, EditorDocumentRecord>>
  locale: 'de' | 'en'
  onCompareChange: (comparing: boolean) => void
}) {
  const copy = editorCopy[locale]
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const asCopy = conflictCopies.find((entry) => entry.copyDocumentId === document.id)
  if (asCopy) {
    const original = conflictCopyOriginal(conflictCopies, documents, document.id)
    if (!original) return null
    return (
      <div
        className="flex min-h-9 flex-wrap items-center gap-x-2 gap-y-1 border-b border-border bg-muted/40 px-3 py-1"
        data-editor-conflict-copy="copy"
        role="status"
      >
        <Info aria-hidden className="icon-sm shrink-0 text-muted-foreground" />
        <p className="t-meta min-w-64 flex-1 text-foreground">
          {editorConflictCopyNotice(locale, asCopy.reason, 'copy', original.title)}
        </p>
        {/* The label says what a click does; a toggle state on top would
            read "close comparison, pressed". */}
        <Button
          onClick={() => onCompareChange(!comparing)}
          size="sm"
          type="button"
          variant="outline"
        >
          {comparing ? copy.conflictCopyCompareClose : copy.conflictCopyCompare}
        </Button>
        <Button
          onClick={() => setConfirmingDelete(true)}
          size="sm"
          type="button"
          variant="ghost"
        >
          {copy.conflictCopyDelete}
        </Button>
        <EditorDeleteDialog
          locale={locale}
          onCancel={() => setConfirmingDelete(false)}
          onConfirm={() => {
            setConfirmingDelete(false)
            dispatch({ documentId: document.id, type: 'deleteEditorDocument' })
          }}
          target={confirmingDelete ? { kind: 'document', title: document.title } : null}
        />
      </div>
    )
  }
  const newest = conflictCopies
    .filter((entry) => entry.originalDocumentId === document.id)
    .at(-1)
  const newestCopy = newest ? documents[newest.copyDocumentId] : undefined
  if (!newest || !newestCopy) return null
  return (
    <div
      className="flex min-h-9 flex-wrap items-center gap-x-2 border-b border-border bg-muted/40 px-3 py-1"
      data-editor-conflict-copy="original"
      role="status"
    >
      <Info aria-hidden className="icon-sm shrink-0 text-muted-foreground" />
      <p className="t-meta min-w-0 flex-1 text-foreground">
        {editorConflictCopyNotice(locale, newest.reason, 'original', newestCopy.title)}
      </p>
      <Button
        className="px-1"
        onClick={() => dispatch({ documentId: newestCopy.id, type: 'openEditorDocument' })}
        size="sm"
        type="button"
        variant="link"
      >
        {copy.conflictCopyOpen}
      </Button>
    </div>
  )
}

function CollaborationRecoveryBar({
  hasUnconfirmedLocalChanges,
  locale,
  onReconnect,
}: {
  hasUnconfirmedLocalChanges: boolean
  locale: 'de' | 'en'
  onReconnect: () => Promise<void>
}) {
  const [pending, setPending] = useState(false)
  const reconnect = () => {
    if (pending) return
    setPending(true)
    void onReconnect().finally(() => setPending(false))
  }
  return (
    <div
      className="flex min-h-9 items-center gap-2 border-b border-border bg-warning-subtle px-3 py-1"
      role="alert"
    >
      <AlertTriangle className="icon-sm shrink-0 text-warning" />
      <p className="t-meta min-w-0 flex-1 text-foreground">
        {locale === 'de'
          ? hasUnconfirmedLocalChanges
            ? 'Die Verbindung ist unterbrochen. Nicht bestätigte Änderungen bleiben erhalten.'
            : 'Die Verbindung konnte mehrfach nicht wiederhergestellt werden.'
          : hasUnconfirmedLocalChanges
            ? 'The connection is interrupted. Unconfirmed changes remain preserved.'
            : 'The connection could not be restored after several attempts.'}
      </p>
      <Button
        disabled={pending}
        onClick={reconnect}
        size="sm"
        type="button"
        variant="outline"
      >
        <RefreshCw className={pending ? 'animate-spin' : undefined} />
        {translations[locale].editorWorkspace.reconnectNow}
      </Button>
    </div>
  )
}

export function EditorTopBar({
  collaborationAccess,
  collaborationActive,
  collaborationCanEdit,
  collaborationStatus,
  copy,
  canFlushForShare,
  diffAnchorError,
  diffAnchorDisabledReason,
  diffAnchorPending,
  dispatch,
  document,
  editor,
  isCommentPanelVisible,
  isDiffVisible,
  isDirty,
  onCommentPanelVisibleChange,
  onCollaborationLogin,
  onCollaborationReconnect,
  onCollaborationReload,
  onExportWordMarkdown,
  onSetDiffAnchor,
  onShareDocument,
  onWriteModeChange,
  sharingAvailable,
  viewMode,
  writeMode,
}: {
  /** The share flow flushes the document itself before converting, so the
   * dirty/server-ready gates on the Share button do not apply. */
  canFlushForShare: boolean
  collaborationAccess: 'comment' | 'edit' | 'suggest' | 'view' | null
  collaborationActive: boolean
  collaborationCanEdit: boolean
  collaborationStatus: EditorCollaborationStatusModel
  copy: EditorCopy
  diffAnchorError: string | null
  diffAnchorDisabledReason: string | null
  diffAnchorPending: boolean
  dispatch: Dispatch<ResearchDeskAction>
  document: EditorDocumentRecord
  editor: Editor | null
  isCommentPanelVisible: boolean
  isDiffVisible: boolean
  isDirty: boolean
  onCommentPanelVisibleChange?: (visible: boolean) => void
  onCollaborationLogin?: () => void
  onCollaborationReconnect?: () => Promise<void>
  onCollaborationReload?: () => void
  onExportWordMarkdown: () => Promise<string>
  onSetDiffAnchor: () => void
  onShareDocument: (
    document: EditorDocumentRecord,
    returnFocusTarget?: HTMLElement | null,
  ) => void
  onWriteModeChange: (mode: 'comment' | 'edit' | 'suggest') => void
  sharingAvailable: boolean
  viewMode: ProjectState['editorUi']['viewMode']
  writeMode: 'comment' | 'edit' | 'suggest' | 'view'
}) {
  const [isEditingTitle, setIsEditingTitle] = useState(false)
  const [titleDraft, setTitleDraft] = useState(document.title)
  const titleInputRef = useRef<HTMLInputElement | null>(null)
  const overflowTriggerRef = useRef<HTMLButtonElement | null>(null)
  const shareDialogRequestedRef = useRef(false)
  const [isExporting, setIsExporting] = useState(false)
  const [confirmingDelete, setConfirmingDelete] = useState(false)
  const [exportError, setExportError] = useState<string | null>(null)
  const templateInputRef = useRef<HTMLInputElement | null>(null)
  const [templateNotice, setTemplateNotice] = useState<{
    documentId: string
    messages: string[]
  } | null>(null)
  const ownerControls = isOwnedEditorDocument(document)
  const { locale } = useLocale()

  useLayoutEffect(() => {
    if (!isEditingTitle) return
    titleInputRef.current?.focus()
    titleInputRef.current?.select()
  }, [isEditingTitle])

  useEffect(() => {
    if (isEditingTitle) return
    setTitleDraft(document.title)
  }, [document.title, isEditingTitle])

  function commitTitleEdit() {
    const title = titleDraft.trim()
    if (title) {
      dispatch({ documentId: document.id, title, type: 'renameEditorDocument' })
    } else {
      setTitleDraft(document.title)
    }
    setIsEditingTitle(false)
  }

  async function handleExportWord() {
    if (isExporting) return
    setExportError(null)
    setIsExporting(true)
    try {
      const { exportMarkdownToDocx } = await import('./export/docxExport')
      const markdown = await onExportWordMarkdown()
      await exportMarkdownToDocx(markdown, document.title, locale)
    } catch (error) {
      setExportError(error instanceof Error ? error.message : copy.exportWordFailed)
      console.error('Inqtrix Word export failed.', error)
    } finally {
      setIsExporting(false)
    }
  }

  async function handleExportWordTemplate(file: File) {
    if (isExporting) return
    setTemplateNotice(null)
    setIsExporting(true)
    try {
      const { exportMarkdownToDocxTemplate } = await import('./export/docxTemplateExport')
      const markdown = await onExportWordMarkdown()
      const notices = await exportMarkdownToDocxTemplate(file, markdown, document.title, locale)
      if (notices.length > 0) {
        setTemplateNotice({
          documentId: document.id,
          messages: notices.map((notice) => templateExportNoticeText(notice, copy)),
        })
      }
    } catch (error) {
      setTemplateNotice({
        documentId: document.id,
        messages: [templateExportErrorText(error, copy)],
      })
      if (!(error instanceof TemplateExportError)) {
        console.error('Inqtrix Word template export failed.', error)
      }
    } finally {
      setIsExporting(false)
    }
  }

  const provenanceLabel = document.sourceRunId
    ? document.source === 'agent-artifact'
      ? copy.importedFromAgent
      : document.source === 'imported-research-report'
        ? copy.importedFrom
        : null
    : null
  const documentStatusText = provenanceLabel
    ? `${provenanceLabel} ${document.sourceRunId} · ${copy.updated} ${formatTimeOfDay(document.updatedAt, locale)}`
    : `${copy.updated} ${formatTimeOfDay(document.updatedAt, locale)}`
  const shareDisabled = editorDocumentShareDisabled({
    canFlushForShare,
    document,
    isDirty,
    sharingAvailable,
  })
  const diffAnchorDisabled = !ownerControls
    || diffAnchorPending
    || Boolean(diffAnchorDisabledReason)
  const overflowLabel = translations[locale].editorWorkspace.moreDocumentActions
  const shareLabel = translations[locale].editorWorkspace.shareDocument

  return (
    <>
    <EditorTopBarLayout
      actions={(
        <>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                aria-label={overflowLabel}
                className="shrink-0"
                data-editor-topbar-overflow
                ref={overflowTriggerRef}
                size="icon"
                title={overflowLabel}
                type="button"
                variant="ghost"
              >
                <MoreHorizontal className="icon-sm" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent
              align="end"
              className="w-max min-w-56 max-w-80"
              onCloseAutoFocus={(event) => {
                if (!shareDialogRequestedRef.current) return
                shareDialogRequestedRef.current = false
                event.preventDefault()
              }}
            >
              {ownerControls ? (
                <DropdownMenuItem
                  disabled={shareDisabled}
                  onSelect={() => {
                    shareDialogRequestedRef.current = true
                    overflowTriggerRef.current?.focus({ preventScroll: true })
                    onShareDocument(document, overflowTriggerRef.current)
                  }}
                >
                  <Share2 />
                  {shareLabel}
                </DropdownMenuItem>
              ) : null}
              <DropdownMenuItem
                onSelect={() => dispatch({
                  mode: viewMode === 'source' ? 'live' : 'source',
                  type: 'setEditorViewMode',
                })}
              >
                {viewMode === 'source' ? <Eye /> : <Code2 />}
                {viewMode === 'source' ? copy.live : copy.source}
              </DropdownMenuItem>
              <DropdownMenuItem disabled={diffAnchorDisabled} onSelect={onSetDiffAnchor}>
                <Anchor />
                {diffAnchorError ?? diffAnchorDisabledReason ?? copy.setDiffAnchor}
              </DropdownMenuItem>
              <DropdownMenuItem
                onSelect={() => dispatch({
                  isVisible: !isDiffVisible,
                  type: 'setEditorDiffVisible',
                })}
              >
                <Scale />
                {isDiffVisible ? copy.hideDiff : copy.showDiff}
              </DropdownMenuItem>
              <DropdownMenuItem
                disabled={isExporting}
                onSelect={() => { void handleExportWord() }}
              >
                <FileDown />
                {exportError ?? copy.exportWord}
              </DropdownMenuItem>
              <DropdownMenuItem
                data-editor-word-template-export
                disabled={isExporting}
                onSelect={() => templateInputRef.current?.click()}
              >
                <FileText />
                {copy.exportWordTemplate}
              </DropdownMenuItem>
              {ownerControls ? (
                <>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem
                    className="text-destructive focus:text-destructive"
                    onSelect={() => setConfirmingDelete(true)}
                  >
                    <Trash2 />
                    {copy.deleteDocument}
                  </DropdownMenuItem>
                </>
              ) : null}
            </DropdownMenuContent>
          </DropdownMenu>
          <EditorDeleteDialog
            locale={locale}
            onCancel={() => setConfirmingDelete(false)}
            onConfirm={() => {
              setConfirmingDelete(false)
              dispatch({ documentId: document.id, type: 'deleteEditorDocument' })
            }}
            target={confirmingDelete ? { kind: 'document', title: document.title } : null}
          />
          <EditorCommentsToggle
            copy={copy}
            dispatch={dispatch}
            onToggle={onCommentPanelVisibleChange}
            visible={isCommentPanelVisible}
          />
        </>
      )}
      leading={(
        <>
        <div className="min-w-0" data-editor-topbar-title title={documentStatusText}>
          <div className="flex min-w-0 items-center gap-1.5">
            {isEditingTitle ? (
              <input
                aria-label={copy.renameDocument}
                className="t-section min-w-0 flex-1 rounded-sm border-0 bg-transparent px-0 text-foreground outline-none focus-visible:ring-1 focus-visible:ring-ring"
                onBlur={commitTitleEdit}
                onChange={(event) => setTitleDraft(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter') {
                    event.preventDefault()
                    commitTitleEdit()
                  }
                  if (event.key === 'Escape') {
                    event.preventDefault()
                    setTitleDraft(document.title)
                    setIsEditingTitle(false)
                  }
                }}
                ref={titleInputRef}
                value={titleDraft}
              />
            ) : (
              <button
                className={cn(
                  't-section min-w-0 flex-1 truncate rounded-sm text-left focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
                  ownerControls && 'hover:text-brand',
                )}
                disabled={!ownerControls}
                onDoubleClick={() => {
                  if (ownerControls) setIsEditingTitle(true)
                }}
                title={`${copy.renameDocument} · ${documentStatusText}`}
                type="button"
              >
                {document.title}
              </button>
            )}
            {editorDocumentShowsUnsavedMarker({ canFlushForShare, isDirty }) ? (
              // role makes the label count: a bare span carries no name for
              // assistive technology, so "unsaved changes" existed only as a
              // coloured dot. status also announces the change when it appears.
              <span
                className="size-1.5 shrink-0 rounded-full bg-brand"
                role="status"
                aria-label={copy.unsavedChanges}
              />
            ) : null}
          </div>
        </div>
        </>
      )}
      primary={(
        <>
          <EditorWriteModeControl
            access={collaborationAccess}
            canEdit={collaborationCanEdit}
            collaborationActive={collaborationActive}
            mode={writeMode}
            onModeChange={onWriteModeChange}
            sourceReadOnly={viewMode === 'source'}
          />
          {collaborationActive ? (
            <EditorCollaborationStatus
              collaborationExpected
              model={collaborationStatus}
              onLogin={onCollaborationLogin}
              onReconnect={onCollaborationReconnect}
              onReload={onCollaborationReload}
              variant="topbar"
            />
          ) : null}
        </>
      )}
      toolbar={(
        <EditorCommandToolbar
          editor={editor}
          isSource={viewMode === 'source' || writeMode === 'comment' || writeMode === 'view'}
          redoLabel={copy.redo}
          undoLabel={copy.undo}
        />
      )}
    />
    <input
      accept=".docx,.dotx"
      aria-hidden="true"
      className="hidden"
      data-editor-word-template-input
      onChange={(event) => {
        const file = event.target.files?.[0]
        event.target.value = ''
        if (file) void handleExportWordTemplate(file)
      }}
      ref={templateInputRef}
      tabIndex={-1}
      type="file"
    />
    {templateNotice?.documentId === document.id ? (
      <EditorWordTemplateNotice
        copy={copy}
        messages={templateNotice.messages}
        onDismiss={() => setTemplateNotice(null)}
      />
    ) : null}
    </>
  )
}

/** What the read-only source view of a collaboration document shows. The bound
 * editor holds the live document even while it reconnects; the projection is
 * older than what the editor shows then. Nothing else reads this, and it
 * serializes the whole document on every change of it, so a closed view asks
 * for nothing. */
type RecoveryText = {
  documentMarkdown: string
  editor: Editor | null
}

/** The text of a recovery copy: the live document while its editor lives,
 * otherwise the last text known. */
export function recoverySnapshotMarkdown(snapshot: RecoveryText): string {
  return snapshot.editor && !snapshot.editor.isDestroyed
    ? serializeEditorMarkdown(snapshot.editor)
    : snapshot.documentMarkdown
}

/** A recovery copy can outlive its editor, so its text is written out when the
 * editor goes away, and not for every keystroke, which would serialize the
 * whole document each time. The listener ends with the editor: the workspace
 * unmounts before the editor it leaves behind is destroyed. */
export function trackRecoveryTextOfEditor(
  snapshots: ReadonlyMap<string, RecoveryText>,
  editor: Editor,
): void {
  editor.on('destroy', () => {
    for (const snapshot of snapshots.values()) {
      if (snapshot.editor !== editor) continue
      snapshot.documentMarkdown = serializeEditorMarkdown(editor)
      snapshot.editor = null
    }
  })
}

export function collaborationSourceViewMarkdown({
  bound,
  editor,
  fallback,
  open,
}: {
  bound: boolean
  editor: Editor | null
  fallback: string
  open: boolean
}): string {
  if (!open) return ''
  return editor && bound ? serializeEditorFinalProjectionMarkdown(editor) : fallback
}

/** The dirty flag belongs to the project file. A server-synced desk saves each
 * document on its own and never clears that flag, so there it says nothing
 * about the open document. */
export function editorDocumentShowsUnsavedMarker({
  canFlushForShare,
  isDirty,
}: {
  canFlushForShare: boolean
  isDirty: boolean
}): boolean {
  return isDirty && !canFlushForShare
}

export function editorDocumentShareDisabled({
  canFlushForShare,
  document,
  isDirty,
  sharingAvailable,
}: {
  canFlushForShare: boolean
  document: EditorDocumentRecord
  isDirty: boolean
  sharingAvailable: boolean
}): boolean {
  return !isOwnedEditorDocument(document)
    || document.recovery !== undefined
    || (!canFlushForShare && isDirty)
    || (!canFlushForShare && document.metadataRevision === undefined)
    || !sharingAvailable
}

function EditorCommandToolbar({
  editor,
  isSource,
  redoLabel,
  undoLabel,
}: {
  editor: Editor | null
  isSource: boolean
  redoLabel: string
  undoLabel: string
}) {
  const disabled = !editor || isSource
  const undoDisabled = disabled
    || !canRunEditorHistoryCommand(editor, 'undo')
  const redoDisabled = disabled
    || !canRunEditorHistoryCommand(editor, 'redo')

  return (
    <div className="flex min-w-0 items-center justify-center gap-0.5 px-1">
      <ToolbarButton
        disabled={undoDisabled}
        icon={Undo2}
        label={undoLabel}
        onClick={() => runEditorHistoryCommand(editor, 'undo')}
      />
      <ToolbarButton
        disabled={redoDisabled}
        icon={Redo2}
        label={redoLabel}
        onClick={() => runEditorHistoryCommand(editor, 'redo')}
      />
    </div>
  )
}

export function EditorAssistantComposer({
  aiReadOnlyReason,
  attachedCommentIds,
  attachmentChips,
  chatModelOptions,
  chatModelOptionsStatus,
  comments,
  composerRef,
  copy,
  defaultChatModel,
  dispatch,
  draft,
  fileGroupOptions,
  fileOptions,
  handedOverDiscussions,
  reportOptions,
  isAttachActive,
  instructionFeedback,
  isRunning,
  isVisible,
  isWideCanvas,
  onAttachFiles,
  onAttachRule,
  onRefsChange,
  onReorderPending,
  onReorderPill,
  onRemoveAttachedComment,
  onRemoveChip,
  onRemoveHandedOverDiscussion,
  onRetryAttachment,
  pendingKeys,
  pillKeys,
  replaceableSuggestionCount,
  onSend,
  onDismissInstructionFeedback,
  onStop,
  onToggleAttach,
  ruleOptions,
  selectedModelTier,
  chatModelCatalog,
  selectedModel,
  selectedEffort,
  editorContextBase,
  editorContextCapacity,
  textImprovement,
  uploadRefusal,
}: {
  aiReadOnlyReason: string | null
  attachedCommentIds: string[]
  attachmentChips: ChatAttachmentChipModel[]
  chatModelOptions: ChatModelOption[]
  chatModelOptionsStatus: 'available' | 'missing' | 'unresolved'
  comments: EditorCommentThreadRecord[]
  composerRef: RefObject<MentionComposerHandle | null>
  copy: EditorCopy
  defaultChatModel: NodeModelResolution | null
  dispatch: Dispatch<ResearchDeskAction>
  draft: string
  fileGroupOptions: FileGroupMentionOption[]
  fileOptions: FileMentionOption[]
  /** Team threads handed over with "Use with assistant". They are context,
   * not a request: they never make the composer sendable on their own. */
  handedOverDiscussions: readonly HandedOverDiscussion[]
  reportOptions: CompletedReportOption[]
  isAttachActive: boolean
  instructionFeedback: EditorInstructionFeedback | null
  isRunning: boolean
  isVisible: boolean
  isWideCanvas: boolean
  onAttachFiles: (files: File[]) => void
  onAttachRule: (ruleId: string) => void
  onRefsChange: (refs: ChatContextReferenceRecord[]) => void
  onReorderPending: (fromIndex: number, toIndex: number) => void
  onReorderPill: (fromIndex: number, toIndex: number) => void
  onRemoveAttachedComment: (commentId: string) => void
  onRemoveChip: (ref: ChatContextReferenceRecord) => void
  onRemoveHandedOverDiscussion: (threadId: string) => void
  onRetryAttachment?: (chip: ChatAttachmentChipModel) => void
  pendingKeys: string[]
  pillKeys: string[]
  /** The open suggestions the next instruction replaces, named above the
   * input while the assistant may write. */
  replaceableSuggestionCount: number
  onSend: () => void
  onDismissInstructionFeedback: () => void
  onStop: () => void
  onToggleAttach: () => void
  ruleOptions: ChatRuleOption[]
  selectedModelTier: ChatModelTier | null
  chatModelCatalog?: ModelCatalogEntry[]
  selectedModel: string | null
  selectedEffort: string | null
  editorContextBase: { documents: number; reports: number; rules: number; conversation: number }
  editorContextCapacity: { contextWindowTokens: number | null; reservedOutputTokens: number }
  textImprovement: Omit<TextImprovementApiOptions, 'locale'>
  /** The line that names attachments left behind for their size. */
  uploadRefusal?: ReactNode
}) {
  const { locale, t } = useLocale()
  const reduceMotion = useReducedMotion()
  const fileInputRef = useRef<HTMLInputElement | null>(null)
  const [improveError, setImproveError] = useState<string | null>(null)
  const deferredDraft = useDeferredValue(draft)
  const composerTokens = useMemo(() => estimateTokensFromText(deferredDraft), [deferredDraft])
  const contextTokenModel = buildContextTokenModel(
    [
      { key: 'documents', tone: 'file', tokens: editorContextBase.documents },
      { key: 'reports', tone: 'success', tokens: editorContextBase.reports },
      { key: 'rules', tone: 'success', tokens: editorContextBase.rules },
      { key: 'conversation', tone: 'warning', tokens: editorContextBase.conversation },
      { key: 'composer', tone: 'brand', tokens: composerTokens },
    ] satisfies ContextCategoryInput[],
    editorContextCapacity,
  )
  // Confirm-on-overflow guard, mirroring the chat composer: fire only on a real
  // estimated overflow (capacity already nets out reserved output + safety).
  const contextOverflow =
    contextTokenModel.usedFraction != null && contextTokenModel.usedFraction > 1
  const contextOverflowPct = Math.round((contextTokenModel.usedFraction ?? 0) * 100)
  const [overflowConfirmOpen, setOverflowConfirmOpen] = useState(false)
  const assistantTextImprove = useTextImprovement({
    ...textImprovement,
    locale,
    messages: {
      requestFailed: (message) => `${t.textImprove.requestFailed}: ${message}`,
      sensitiveText: t.textImprove.sensitiveText,
      unavailable: t.textImprove.unavailable,
    },
  })

  const attachedComments = comments.filter(
    (comment) => comment.status === 'open'
      && isAuthoredComment(comment)
      && attachedCommentIds.includes(comment.id),
  )
  const hasUnreadyAttachment = attachmentChips.some((chip) => chip.readiness !== 'ready')
  const canEditorSend = !aiReadOnlyReason
    && (
      isRunning
      || (!hasUnreadyAttachment && (attachedComments.length > 0 || draft.trim().length > 0))
    )
  const guardedSend = () => {
    if (aiReadOnlyReason) return
    if (!isRunning && hasUnreadyAttachment) return
    if (!isRunning && contextOverflow && canEditorSend) {
      setOverflowConfirmOpen(true)
      return
    }
    onSend()
  }
  const commentNumbers = buildCommentNumbers(comments)
  const mentionCategoryLabels: MentionCategoryLabels = {
    files: t.chat.mentionFilesCategory,
    filegroups: t.chat.mentionFilegroupsCategory,
    research: t.chat.mentionResearchCategory,
    rules: t.chat.mentionRulesCategory,
  }
  const mentionSources: MentionSources = { fileGroupOptions, fileOptions, reportOptions, ruleOptions }
  const resolveMentionLabel: LabelResolver = (kind, label) => {
    if (kind === 'file-asset') {
      const option = fileOptions.find((file) => file.label === label)
      return option ? { id: option.fileId, label: option.label } : null
    }
    if (kind === 'file-group') {
      const option = fileGroupOptions.find((group) => group.label === label)
      return option ? { id: option.groupId, label: option.label } : null
    }
    const option = reportOptions.find((report) => report.label === label)
    return option ? { id: option.runId, label: option.label } : null
  }

  function handleComposerChange() {
    dispatch({ draft: composerRef.current?.getMentionText() ?? '', type: 'setEditorAssistantDraft' })
    setImproveError(null)
    assistantTextImprove.clearProposal()
  }

  async function improveDraft() {
    setImproveError(null)
    if (aiReadOnlyReason) {
      setImproveError(aiReadOnlyReason)
      return
    }
    try {
      await assistantTextImprove.improve('chat_input', composerRef.current?.getMentionText() ?? draft)
    } catch (error) {
      setImproveError(messageFromUnknown(error))
    }
  }

  function acceptDraftImprovement(text: string) {
    // The composer can hold text the user did not write (a paste): the
    // model's text references only what the composer did.
    const next = improvedMentionText(text, composerRef.current?.getMentionText() ?? draft)
    composerRef.current?.setMentionText(next)
    dispatch({ draft: composerRef.current?.getMentionText() ?? next, type: 'setEditorAssistantDraft' })
    assistantTextImprove.clearProposal()
    setImproveError(null)
    window.requestAnimationFrame(() => composerRef.current?.focus())
  }

  // Restore the persisted draft (with its `[N]` pills) whenever the composer
  // editor mounts: the assistant draft survives hiding/showing the panel and
  // switching documents, mirroring the previous textarea behaviour. Hiding
  // unmounts the editor, so the next showing mounts an empty one again.
  const didRestoreRef = useRef(false)
  useEffect(() => {
    if (!isVisible) {
      didRestoreRef.current = false
      return
    }
    if (didRestoreRef.current) return
    didRestoreRef.current = true
    if (draft) composerRef.current?.setMentionText(draft)
  }, [draft, composerRef, isVisible])

  if (!isVisible) {
    return (
      <div className="shrink-0 px-4 pb-4 pt-2">
        <Button
          onClick={() => dispatch({ isVisible: true, type: 'setEditorAssistantVisible' })}
          size="sm"
          type="button"
          variant="outline"
        >
          <PanelBottomOpen className="size-4" />
          {copy.showAssistant}
        </Button>
      </div>
    )
  }

  return (
    <div className="relative z-10 shrink-0 px-4 pb-2 pt-2">
      {isWideCanvas ? (
        <>
          <div
            aria-hidden="true"
            className="pointer-events-none absolute bottom-0 left-4 top-2 hidden rounded-r-xl bg-background/30 backdrop-blur-xl xl:block xl:right-[calc(50%+28rem)]"
          />
          <div
            aria-hidden="true"
            className="pointer-events-none absolute bottom-0 right-4 top-2 hidden rounded-l-xl bg-background/30 backdrop-blur-xl xl:left-[calc(50%+28rem)] xl:block"
          />
        </>
      ) : null}
      <div className="relative mx-auto max-w-4xl">
        {aiReadOnlyReason ? (
          <p className="t-meta-sm mb-2 flex items-center gap-1.5 text-muted-foreground" role="note">
            <Eye className="icon-sm shrink-0" />
            <span>{aiReadOnlyReason}</span>
          </p>
        ) : null}
        <AnimatePresence initial={false}>
          {/* Notes collected one by one on their cards count as attached as
              well, so the input lists them, not only for "attach all". */}
          {isAttachActive || attachedComments.length > 0 ? (
            <motion.div
              animate={{ height: 'auto', opacity: 1 }}
              className="mb-2 overflow-hidden rounded-md border border-brand/30 bg-brand-subtle/30"
              exit={{ height: 0, opacity: 0 }}
              initial={{ height: 0, opacity: 0 }}
              transition={{ duration: 0.18 }}
            >
              <div className="flex items-center gap-1.5 px-3 pb-1 pt-2 t-meta-sm font-semibold text-brand">
                <MessagesSquare className="size-3.5" />
                {countLabel(attachedComments.length, copy.attachedCommentsOne, copy.attachedComments)}
              </div>
              <div className="flex flex-wrap gap-1.5 px-3 pb-2.5">
                <AnimatePresence initial={false}>
                  {attachedComments.map((comment) => (
                    <motion.span
                      animate={{ opacity: 1, scale: 1 }}
                      className="inline-flex max-w-full items-center gap-1 rounded-full border border-brand/30 bg-background px-2 py-0.5 t-meta-sm text-foreground"
                      exit={{ opacity: 0, scale: 0.85 }}
                      initial={{ opacity: 0, scale: 0.85 }}
                      key={comment.id}
                      layout
                      transition={{ duration: 0.15 }}
                    >
                      <span className="grid size-4 shrink-0 place-items-center rounded-[4px] bg-brand-subtle t-hint font-semibold tabular-nums text-brand">
                        {commentNumbers.get(comment.id) ?? 0}
                      </span>
                      <span className="max-w-40 truncate text-muted-foreground">“{comment.anchor.selectedText}”</span>
                      <button
                        aria-label={copy.removeFromQueue}
                        className="text-muted-foreground hover:text-destructive"
                        onClick={() => onRemoveAttachedComment(comment.id)}
                        type="button"
                      >
                        <X className="size-3" />
                      </button>
                    </motion.span>
                  ))}
                </AnimatePresence>
              </div>
            </motion.div>
          ) : null}
        </AnimatePresence>
        <AnimatePresence initial={false}>
          {handedOverDiscussions.length > 0 ? (
            <motion.div
              animate={{ height: 'auto', opacity: 1 }}
              aria-label={copy.handedOverDiscussions}
              className="mb-2 overflow-hidden rounded-md border border-brand/30 bg-brand-subtle/30"
              exit={{ height: 0, opacity: 0 }}
              initial={{ height: 0, opacity: 0 }}
              role="group"
              transition={{ duration: 0.18 }}
            >
              <div className="flex flex-wrap gap-1.5 px-3 py-2">
                <AnimatePresence initial={false}>
                  {handedOverDiscussions.map((discussion) => (
                    <motion.span
                      animate={{ opacity: 1, scale: 1 }}
                      className="inline-flex max-w-full items-center gap-1 rounded-full border border-brand/30 bg-background px-2 py-0.5 t-meta-sm text-foreground"
                      exit={{ opacity: 0, scale: 0.85 }}
                      initial={{ opacity: 0, scale: 0.85 }}
                      key={discussion.threadId}
                      layout
                      transition={{ duration: 0.15 }}
                    >
                      <MessagesSquare className="size-3.5 shrink-0 text-brand" />
                      <span className="shrink-0 font-semibold text-brand">{discussion.label}</span>
                      {discussion.document ? (
                        <>
                          <span className="max-w-40 truncate text-muted-foreground">“{discussion.quote}”</span>
                          <span className="shrink-0 tabular-nums text-muted-foreground">
                            {countLabel(
                              discussion.messageCount,
                              copy.handedOverDiscussionMessagesOne,
                              copy.handedOverDiscussionMessages,
                            )}
                          </span>
                        </>
                      ) : (
                        <span className="shrink-0 text-destructive">{copy.handedOverDiscussionGone}</span>
                      )}
                      <button
                        aria-label={`${copy.removeHandedOverDiscussion}: ${discussion.label}`}
                        className="text-muted-foreground hover:text-destructive"
                        onClick={() => onRemoveHandedOverDiscussion(discussion.threadId)}
                        type="button"
                      >
                        <X className="size-3" />
                      </button>
                    </motion.span>
                  ))}
                </AnimatePresence>
              </div>
            </motion.div>
          ) : null}
        </AnimatePresence>
        <EditorInstructionFeedbackCard
          feedback={instructionFeedback}
          labels={{
            assistantDone: copy.assistantDone,
            assistantThinking: copy.assistantThinking,
            dismiss: copy.reject,
            hide: copy.hideAssistant,
            show: copy.showAssistant,
          }}
          onDismiss={onDismissInstructionFeedback}
        />
        <AnimatePresence initial={false}>
          {replaceableSuggestionCount > 0 && !aiReadOnlyReason ? (
            <motion.p
              animate={{ height: 'auto', opacity: 1 }}
              className="mb-2 overflow-hidden px-1 t-meta text-muted-foreground"
              exit={{ height: 0, opacity: 0 }}
              initial={{ height: 0, opacity: 0 }}
              role="status"
              transition={{ duration: 0.18 }}
            >
              {countLabel(
                replaceableSuggestionCount,
                copy.assistantReplacesSuggestionsOne,
                copy.assistantReplacesSuggestions,
              )}
            </motion.p>
          ) : null}
        </AnimatePresence>
        {uploadRefusal}
        <input
          className="hidden"
          multiple
          onChange={(event) => {
            const files = Array.from(event.target.files ?? [])
            if (files.length > 0) onAttachFiles(files)
            event.target.value = ''
          }}
          ref={fileInputRef}
          type="file"
        />
        <Dropzone disabled={isRunning} label={t.chat.dropFiles} onFiles={onAttachFiles}>
        <div className="relative rounded-xl border border-border bg-card px-3 py-2 shadow-float transition-[border-color,box-shadow] duration-150 focus-within:border-brand/60 focus-within:ring-2 focus-within:ring-brand/15">
          <TextImproveFloatingLayer
            labels={{
              accept: t.textImprove.accept,
              changes: t.textImprove.changes,
              noChanges: t.textImprove.noChanges,
              reject: t.textImprove.reject,
              title: t.textImprove.title,
              warnings: t.textImprove.warnings,
            }}
            onAccept={acceptDraftImprovement}
            onReject={assistantTextImprove.clearProposal}
            proposal={assistantTextImprove.proposal}
            reduceMotion={reduceMotion}
          />
          <ContextChipLegend
            chips={attachmentChips}
            labels={{
              attachmentFailed: t.chat.attachmentContextFailed,
              attachmentSourceMissing: t.chat.attachmentContextSourceMissing,
              attachmentPending: t.chat.attachmentContextPending,
              attachmentRetry: t.chat.attachmentContextRetry,
              removeContext: copy.removeFromQueue,
              reorderHint: t.chat.reorderContextHint,
            }}
            onRemove={onRemoveChip}
            onReorderPending={onReorderPending}
            onReorderPill={onReorderPill}
            onRetry={onRetryAttachment}
            pendingKeys={pendingKeys}
            pillKeys={pillKeys}
          />
          <MentionComposer
            ariaLabel={copy.assistantPlaceholder}
            categoryLabels={mentionCategoryLabels}
            contentClassName="min-h-16 pb-2 pl-2 pr-9 pt-2 text-sm leading-6"
            enabledKinds={['research', 'rules', 'files', 'filegroups']}
            maxRows={6}
            mentionSources={mentionSources}
            onAttachRule={onAttachRule}
            onChange={handleComposerChange}
            onRefsChange={onRefsChange}
            onSubmit={guardedSend}
            placeholder={handedOverDiscussions.length > 0
              ? copy.handedOverDiscussionPlaceholder
              : copy.assistantPlaceholder}
            ref={composerRef}
            resolveLabel={resolveMentionLabel}
          />
          <TextImproveButton
            className="absolute right-3 top-2"
            disabled={Boolean(aiReadOnlyReason) || !draft.trim() || isRunning}
            isLoading={assistantTextImprove.isImproving}
            label={t.textImprove.improve}
            loadingLabel={t.textImprove.improving}
            onClick={() => void improveDraft()}
            reduceMotion={reduceMotion}
          />
          {improveError ? (
            <p className="t-meta-sm mb-1 rounded-md border border-destructive/20 bg-destructive/5 px-2 py-1 text-destructive">
              {improveError}
            </p>
          ) : null}
          <div className="flex items-center justify-between gap-2 border-t border-border/70 pt-1.5">
            <div className="flex min-w-0 items-center gap-1">
              <ComposerIconButton
                icon={PanelBottomClose}
                label={copy.hideAssistant}
                onClick={() => dispatch({ isVisible: false, type: 'setEditorAssistantVisible' })}
              />
              <ComposerIconButton
                active={isAttachActive}
                icon={MessageSquareText}
                label={copy.attachComments}
                onClick={onToggleAttach}
              />
              <ComposerIconButton
                icon={Paperclip}
                label={t.chat.attachFiles}
                onClick={() => fileInputRef.current?.click()}
              />
              <ModelTierPicker
                defaultModel={defaultChatModel}
                disabled={false}
                onChange={(tier) => dispatch({ tier, type: 'setSelectedChatModelTier' })}
                options={chatModelOptions}
                optionsStatus={chatModelOptionsStatus}
                selectedTier={selectedModelTier}
                modelCatalog={chatModelCatalog}
                selectedModel={selectedModel}
                selectedEffort={selectedEffort}
                onModelChange={(model) => dispatch({ model, type: 'setSelectedChatModel' })}
                onEffortChange={(effort) => dispatch({ effort, type: 'setSelectedChatEffort' })}
              />
            </div>
            <div className="flex shrink-0 items-center gap-1">
              <QuotaMeter />
              <ContextTokenMeter
                conversationLabel={t.chat.contextCatDocument}
                disabled={false}
                model={contextTokenModel}
              />
            {!isRunning && contextOverflow && canEditorSend ? (
              <DropdownMenu onOpenChange={setOverflowConfirmOpen} open={overflowConfirmOpen}>
                <DropdownMenuTrigger asChild>
                  <Button aria-label={copy.send} size="icon" type="button">
                    <SendHorizontal />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end" className="w-64 p-0" side="top" sideOffset={8}>
                  <div className="px-2.5 py-2">
                    <p className="flex items-center gap-1.5 t-meta-sm font-medium text-warning">
                      <AlertTriangle className="size-3.5 shrink-0" />
                      {t.chat.contextOverflowConfirmTitle(contextOverflowPct)}
                    </p>
                    <p className="mt-1 t-hint text-muted-foreground/80">
                      {t.chat.contextOverflowConfirmBody}
                    </p>
                  </div>
                  <div className="flex items-center justify-end gap-1.5 border-t border-border px-2 py-1.5">
                    <Button onClick={() => setOverflowConfirmOpen(false)} size="sm" type="button" variant="ghost">
                      {t.chat.contextOverflowCancel}
                    </Button>
                    <Button
                      onClick={() => {
                        setOverflowConfirmOpen(false)
                        guardedSend()
                      }}
                      size="sm"
                      type="button"
                    >
                      {t.chat.contextOverflowConfirmSend}
                    </Button>
                  </div>
                </DropdownMenuContent>
              </DropdownMenu>
            ) : (
              isRunning ? (
                <ComposerStopButton label={copy.stopRun} onClick={onStop} />
              ) : (
                <Button
                  aria-label={copy.send}
                  className={cn(
                    attachedComments.length === 0 && draft.trim().length === 0 && 'text-muted-foreground/45',
                  )}
                  disabled={Boolean(aiReadOnlyReason) || (attachedComments.length === 0 && draft.trim().length === 0)}
                  onClick={guardedSend}
                  size="icon"
                  type="button"
                  variant={attachedComments.length === 0 && draft.trim().length === 0 ? 'ghost' : 'default'}
                >
                  <SendHorizontal className="size-4" />
                </Button>
              )
            )}
            </div>
          </div>
        </div>
        </Dropzone>
        <ComposerDisclosureHint />
      </div>
    </div>
  )
}


function EditorCommentsPanel({
  aiReadOnlyReason,
  anchorError,
  attachedCommentIds,
  comments,
  copy,
  dispatch,
  onAcceptSuggestionGroup,
  onAcceptSuggestion,
  onRejectSuggestionGroup,
  onRejectSuggestion,
  onRunComment,
  onSelectSuggestion,
  onToggleCollect,
  runErrors,
  runningCommentIds,
  savingCommentDraftIds,
  selectedCommentId,
  suggestionErrors,
  suggestionPublishDisabledReason,
  suggestions,
}: {
  aiReadOnlyReason: string | null
  anchorError: string | null
  attachedCommentIds: string[]
  comments: EditorCommentThreadRecord[]
  copy: EditorCopy
  dispatch: Dispatch<ResearchDeskAction>
  onAcceptSuggestionGroup: (groupId: string) => void
  onAcceptSuggestion: (suggestion: EditorSuggestionRecord) => void
  onRejectSuggestionGroup: (groupId: string) => void
  onRejectSuggestion: (suggestionId: string) => void
  onRunComment: (comment: EditorCommentThreadRecord) => void
  onToggleCollect: (commentId: string) => void
  onSelectSuggestion: (suggestionId: string) => void
  runErrors: Record<string, string>
  runningCommentIds: readonly string[]
  savingCommentDraftIds: readonly string[]
  suggestionErrors: Record<string, string>
  selectedCommentId: string | null
  suggestionPublishDisabledReason: string | null
  suggestions: EditorSuggestionRecord[]
}) {
  const { locale } = useLocale()
  const [statusTab, setStatusTab] = useState<'open' | 'resolved'>('open')

  // Maschinentraeger sind keine Notizen des Nutzers. Sie existieren nur,
  // damit ein privater Entwurf einen Anker hat, und gehoeren weder in die
  // Liste noch in die Zaehler -- sonst faende der Nutzer nach jedem
  // Assistentenlauf N Eintraege vor, die er nie geschrieben hat.
  const authoredComments = comments.filter(isAuthoredComment)
  const openComments = authoredComments.filter((comment) => comment.status !== 'resolved')
  const resolvedComments = authoredComments.filter((comment) => comment.status === 'resolved')
  // No kind filter: with one kind there is nothing to filter BY, and the
  // status tabs above already split the list the only way that carries
  // meaning.
  const visibleComments = statusTab === 'open' ? openComments : resolvedComments
  const commentNumbers = buildCommentNumbers(authoredComments)
  // The changes that belong to no note of the user's: the suggestions of
  // instruction runs, without a commentId in Markdown mode ('global_run') and
  // on a machine carrier row in collaboration mode ('assistant_edit'), and
  // those mirrored from agent patches, which carry the Markdown run's origin.
  // The agent patches are listed on purpose, one group per patch, which is
  // decided there as a whole; the next instruction run still does not replace
  // them, as its rule tells them apart by their `serverPatch`
  // (isReplacedByNextInstructionRun). A 'global_run' WITH a commentId comes
  // from a note of the user's and belongs on that note's card: here it would
  // show a second time, with a second accept button.
  const documentChangeSuggestions = suggestions
    .filter((suggestion) =>
      (suggestion.status === 'pending' || suggestion.status === 'stale')
      && (
        suggestion.origin.kind === 'assistant_edit'
        || (suggestion.origin.kind === 'global_run' && !suggestion.origin.commentId)
      ))
    .sort((a, b) => a.createdAt.localeCompare(b.createdAt))
  const actionRestriction = aiReadOnlyReason ?? (
    suggestions.some((suggestion) => suggestion.status === 'pending')
      ? suggestionPublishDisabledReason
      : null
  )

  return (
    <div className="flex h-full w-full min-w-0 flex-col bg-background">
      <div className="border-b border-border px-3 py-2">
        <div className="flex items-center gap-1.5 t-meta font-semibold text-foreground">
          <LockKeyhole className="icon-sm text-muted-foreground" />
          <span>{copy.comments}</span>
        </div>
        <p className="mt-0.5 t-hint text-muted-foreground">
          {translations[locale].editorWorkspace.visibleOnlyToMe}
        </p>
      </div>
      <div className="flex flex-col gap-2 border-b border-border px-3 py-2">
        <div className="grid h-control-sm grid-cols-2 gap-0.5 rounded-md bg-accent p-0.5">
          <CommentStatusTab active={statusTab === 'open'} count={openComments.length} label={copy.tabOpen} onClick={() => setStatusTab('open')} />
          <CommentStatusTab active={statusTab === 'resolved'} count={resolvedComments.length} label={copy.tabResolved} onClick={() => setStatusTab('resolved')} />
        </div>
        {anchorError ? (
          <p className="t-meta flex items-start gap-1.5 text-destructive" role="alert">
            <AlertTriangle className="icon-sm mt-0.5 shrink-0" />
            <span>{anchorError}</span>
          </p>
        ) : null}
        {actionRestriction ? (
          <p className="t-meta flex items-start gap-1.5 text-muted-foreground" role="note">
            <Eye className="icon-sm mt-0.5 shrink-0" />
            <span>{actionRestriction}</span>
          </p>
        ) : null}
      </div>
      <ScrollArea className="min-h-0 flex-1">
        <div className="space-y-2 p-3">
          <EditorDocumentChangesSection
            labels={{
              accept: copy.accept,
              acceptAll: copy.acceptAll,
              documentChanges: copy.documentChanges,
              proposedChange: copy.proposedChange,
              reject: copy.reject,
              rejectAll: copy.rejectAll,
              stale: copy.suggestionStale,
            }}
            onAcceptGroup={onAcceptSuggestionGroup}
            onAcceptSuggestion={onAcceptSuggestion}
            onRejectGroup={onRejectSuggestionGroup}
            onRejectSuggestion={onRejectSuggestion}
            onSelectSuggestion={onSelectSuggestion}
            publishDisabledReason={suggestionPublishDisabledReason}
            suggestionErrors={suggestionErrors}
            suggestions={documentChangeSuggestions}
          />
          {visibleComments.length === 0 ? (
            <p className="rounded-md border border-dashed border-border p-4 text-sm text-muted-foreground">{copy.noComments}</p>
          ) : visibleComments.map((comment) => {
            const commentSuggestion = activeSuggestionFor(suggestions, comment.id)
            return (
              <EditorCommentCard
                aiReadOnlyReason={aiReadOnlyReason}
                comment={comment}
                commentNumber={commentNumbers.get(comment.id) ?? 0}
                copy={copy}
                dispatch={dispatch}
                isCollected={attachedCommentIds.includes(comment.id)}
                isRunning={runningCommentIds.includes(comment.id)}
                isSavingDraft={savingCommentDraftIds.includes(comment.id)}
                isSelected={selectedCommentId === comment.id}
                key={comment.id}
                onAcceptSuggestion={onAcceptSuggestion}
                onRejectSuggestion={onRejectSuggestion}
                onRunComment={onRunComment}
                onToggleCollect={onToggleCollect}
                runError={runErrors[comment.id]}
                suggestion={commentSuggestion}
                suggestionError={commentSuggestion ? suggestionErrors[commentSuggestion.id] : undefined}
                suggestionPublishDisabledReason={suggestionPublishDisabledReason}
              />
            )
          })}
        </div>
      </ScrollArea>
    </div>
  )
}

function CommentStatusTab({ active, count, label, onClick }: {
  active: boolean
  count: number
  label: string
  onClick: () => void
}) {
  return (
    <button
      className={cn(
        'flex h-full items-center justify-center gap-1.5 rounded-sm text-xs font-medium transition-colors inqtrix-focus',
        active ? 'bg-card text-foreground shadow-thumb' : 'text-muted-foreground hover:text-foreground',
      )}
      onClick={onClick}
      type="button"
    >
      {label}
      <span className="t-hint tabular-nums text-muted-foreground/80">{count}</span>
    </button>
  )
}

function EditorCommentCard({
  aiReadOnlyReason,
  comment,
  commentNumber,
  copy,
  dispatch,
  isCollected,
  isRunning,
  isSavingDraft,
  isSelected,
  onAcceptSuggestion,
  onRejectSuggestion,
  onRunComment,
  onToggleCollect,
  runError,
  suggestion,
  suggestionError,
  suggestionPublishDisabledReason,
}: {
  aiReadOnlyReason: string | null
  comment: EditorCommentThreadRecord
  commentNumber: number
  copy: EditorCopy
  dispatch: Dispatch<ResearchDeskAction>
  isCollected: boolean
  isRunning: boolean
  isSavingDraft: boolean
  isSelected: boolean
  onAcceptSuggestion: (suggestion: EditorSuggestionRecord) => void
  onRejectSuggestion: (suggestionId: string) => void
  onRunComment: (comment: EditorCommentThreadRecord) => void
  onToggleCollect: (commentId: string) => void
  runError?: string
  suggestion?: EditorSuggestionRecord
  suggestionError?: string
  suggestionPublishDisabledReason: string | null
}) {
  const { locale } = useLocale()
  const isResolved = comment.status === 'resolved'
  const [isEditing, setIsEditing] = useState(false)
  const [editDraft, setEditDraft] = useState(comment.commentMarkdown)
  const editTextareaRef = useRef<HTMLTextAreaElement | null>(null)

  useLayoutEffect(() => {
    if (!isEditing) return
    resizeTextareaToRows(editTextareaRef.current, 6)
  }, [editDraft, isEditing])

  function startEditing() {
    setEditDraft(comment.commentMarkdown)
    setIsEditing(true)
    dispatch({ commentId: comment.id, type: 'selectEditorComment' })
  }

  function saveEdit() {
    dispatch({ commentId: comment.id, contentMarkdown: editDraft, type: 'updateEditorCommentText' })
    setIsEditing(false)
  }

  // A note is a QUOTE and a SENTENCE; everything else is chrome, and rows of
  // decoration make the panel read as long instead of compact. The row reads
  // number · time, the quote sits behind a quiet rule like an indented reply,
  // and the per-note buttons appear only while the note is open — the same
  // shape as a comment thread, not a settings card.
  return (
    <div
      className={cn(
        'group/note rounded-lg border px-2.5 py-2 text-sm transition-colors',
        isSelected
          ? 'border-brand/45 bg-brand-subtle/20'
          : 'border-border/70 bg-card hover:border-border',
        isResolved && 'opacity-60',
      )}
      onClick={() => dispatch({ commentId: comment.id, type: 'selectEditorComment' })}
    >
      <div className="flex items-center gap-1.5">
        <span className="t-hint shrink-0 tabular-nums text-muted-foreground/70">
          {commentNumber}
        </span>
        <span className="t-hint shrink-0 text-muted-foreground/70">
          {formatTimeOfDay(comment.updatedAt, locale)}
        </span>
        <div className={cn(
          'ml-auto flex items-center gap-0.5 transition-opacity',
          isSelected ? 'opacity-100' : 'opacity-0 group-hover/note:opacity-100',
        )}
        >
          <Button
            aria-label={copy.editComment}
            className="shrink-0"
            onClick={(event) => {
              event.stopPropagation()
              startEditing()
            }}
            size="icon"
            type="button"
            variant="ghost"
          >
            <PencilLine className="size-3.5" />
          </Button>
          <Button
            aria-label={isResolved ? copy.reopen : copy.resolve}
            className="shrink-0"
            onClick={(event) => {
              event.stopPropagation()
              dispatch({ commentId: comment.id, status: isResolved ? 'open' : 'resolved', type: 'setEditorCommentStatus' })
            }}
            size="icon"
            type="button"
            variant="ghost"
          >
            {isResolved ? <Undo2 className="size-3.5" /> : <Check className="size-3.5" />}
          </Button>
          <Button
            aria-label={copy.deleteComment}
            className="shrink-0 hover:text-destructive"
            onClick={(event) => {
              event.stopPropagation()
              dispatch({ commentId: comment.id, type: 'deleteEditorComment' })
            }}
            size="icon"
            type="button"
            variant="ghost"
          >
            <Trash2 className="size-3.5" />
          </Button>
        </div>
      </div>
      <div className="pt-0.5">
        <p className={cn(
          'border-l border-border pl-2 t-meta text-muted-foreground/80',
          isSelected ? 'line-clamp-2' : 'line-clamp-1',
        )}
        >
          {compactCommentQuote(comment.anchor.selectedText, isSelected ? 180 : 96)}
        </p>
        {isEditing ? (
          <div className="mt-1.5" onClick={(event) => event.stopPropagation()}>
            <Textarea
              autoFocus
              className="t-body min-h-16 resize-none [scrollbar-width:thin]"
              onChange={(event) => setEditDraft(event.target.value)}
              ref={editTextareaRef}
              value={editDraft}
            />
            <div className="mt-1.5 flex items-center justify-end gap-1.5">
              <Button onClick={() => setIsEditing(false)} size="sm" type="button" variant="ghost">
                {copy.cancel}
              </Button>
              <Button disabled={!editDraft.trim()} onClick={saveEdit} size="sm" type="button">
                {copy.save}
              </Button>
            </div>
          </div>
        ) : (
          <p className={cn('mt-1 text-foreground', isSelected ? 'whitespace-pre-wrap' : 'line-clamp-1')}>
            {comment.commentMarkdown}
          </p>
        )}
        {isSelected && !isEditing ? (
          isRunning ? (
            <div className="mt-2.5 flex items-center justify-center gap-2 rounded-md border border-brand/25 bg-brand-subtle/30 py-2 t-meta-sm font-medium text-brand">
              <LoaderCircle className="size-3.5 animate-spin" />
              {isSavingDraft ? copy.savingPrivateDraft : copy.runningSuggestion}
            </div>
          ) : suggestion && suggestion.status === 'pending' ? (
            <SuggestionReview
              copy={copy}
              error={suggestionError}
              onAccept={onAcceptSuggestion}
              onReject={onRejectSuggestion}
              publishDisabledReason={suggestionPublishDisabledReason}
              suggestion={suggestion}
            />
          ) : suggestion && suggestion.status === 'stale' ? (
            <div
              className="mt-2.5 rounded-md border border-warning/30 bg-warning-subtle/40 p-2.5"
              onClick={(event) => event.stopPropagation()}
            >
              <div className="t-meta-sm flex items-center gap-1.5 text-warning">
                <AlertTriangle className="size-3.5 shrink-0" />
                {copy.suggestionStale}
              </div>
              <div className="mt-2 flex items-center justify-end gap-1.5">
                <Button onClick={() => onRejectSuggestion(suggestion.id)} size="sm" type="button" variant="ghost">
                  <X className="size-3.5" />
                  {copy.reject}
                </Button>
                {(
                  <Button disabled={Boolean(aiReadOnlyReason)} onClick={() => onRunComment(comment)} size="sm" type="button" variant="outline">
                    <Sparkles className="size-3.5" />
                    {copy.regenerate}
                  </Button>
                )}
              </div>
            </div>
          ) : (
            <>
              {runError ? (
                <div
                  className="t-meta-sm mt-2.5 rounded-md border border-destructive/30 bg-destructive-subtle/40 p-2 text-destructive"
                  onClick={(event) => event.stopPropagation()}
                >
                  {runError}
                </div>
              ) : null}
              {/* Both actions sit on the FINISHED note: collect it for the
                  assistant, or run it right away. Neither is a property of the
                  note, so neither has to be decided before the first word is
                  typed. They read as two words, not two blocks — the note is
                  the content here. */}
              <div className="mt-1.5 flex items-center gap-3">
                <button
                  aria-pressed={isCollected}
                  className={cn(
                    't-meta-sm font-medium transition-colors',
                    isCollected ? 'text-brand' : 'text-muted-foreground hover:text-foreground',
                  )}
                  onClick={(event) => {
                    event.stopPropagation()
                    onToggleCollect(comment.id)
                  }}
                  type="button"
                >
                  {isCollected ? copy.collected : copy.collect}
                </button>
                <button
                  className="t-meta-sm font-medium text-muted-foreground transition-colors hover:text-foreground disabled:opacity-50 disabled:hover:text-muted-foreground"
                  disabled={Boolean(aiReadOnlyReason)}
                  onClick={(event) => {
                    event.stopPropagation()
                    onRunComment(comment)
                  }}
                  type="button"
                >
                  {copy.runSuggestion}
                </button>
              </div>
            </>
          )
        ) : null}
      </div>
    </div>
  )
}

function buildCommentNumbers(comments: EditorCommentThreadRecord[]): Map<string, number> {
  const ordered = [...comments].sort((a, b) =>
    a.anchor.from - b.anchor.from || a.createdAt.localeCompare(b.createdAt))
  return new Map(ordered.map((comment, index) => [comment.id, index + 1]))
}

function compactCommentQuote(value: string, maxLength: number): string {
  const text = value.replace(/\s+/g, ' ').trim()
  if (text.length <= maxLength) return text
  return `${text.slice(0, Math.max(0, maxLength - 1)).trimEnd()}…`
}

function activeSuggestionFor(
  suggestions: EditorSuggestionRecord[],
  commentId: string,
): EditorSuggestionRecord | undefined {
  return suggestions
    .filter((suggestion) =>
      (suggestion.status === 'pending' || suggestion.status === 'stale')
      && suggestion.origin.commentId === commentId)
    .sort((a, b) => b.createdAt.localeCompare(a.createdAt))[0]
}

function SuggestionReview({ copy, error, onAccept, onReject, publishDisabledReason, suggestion }: {
  copy: EditorCopy
  error: string | undefined
  onAccept: (suggestion: EditorSuggestionRecord) => void
  onReject: (suggestionId: string) => void
  publishDisabledReason: string | null
  suggestion: EditorSuggestionRecord
}) {
  const plan = suggestionDiffPlan(suggestion.originalText, suggestion.proposedText)
  const reviewInEditor = plan.reviewSurface === 'editor'
  return (
    <div
      className="mt-2.5 rounded-md border border-brand/25 bg-brand-subtle/30 p-2.5"
      onClick={(event) => event.stopPropagation()}
    >
      <div className="flex items-center gap-1.5 t-meta-sm font-medium text-brand">
        <Sparkles className="size-3.5 shrink-0" />
        {reviewInEditor ? copy.reviewInEditor : copy.reviewInPanel}
      </div>
      {suggestion.privateDraft ? (
        <div
          className="mt-1.5 flex items-center gap-1.5 t-caption text-success"
          data-private-suggestion-draft-saved="true"
          role="status"
        >
          <Check className="size-3 shrink-0" />
          {copy.privateDraftSaved}
        </div>
      ) : null}
      <div className="mt-2 rounded-md border border-success/20 bg-success-subtle/25 p-2">
        <div className="t-caption text-success">{copy.proposedText}</div>
        <p className="t-meta mt-1 line-clamp-4 whitespace-pre-wrap text-foreground">{suggestion.proposedText}</p>
      </div>
      {suggestion.changeSummary?.length ? (
        <div className="mt-2 border-t border-border/60 pt-1.5">
          <div className="t-caption text-muted-foreground">{copy.changeSummary}</div>
          <ul className="mt-1 space-y-0.5">
            {suggestion.changeSummary.map((item, index) => (
              <li className="t-meta text-muted-foreground" key={`${index}-${item}`}>{item}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {suggestion.warnings?.length ? (
        <div className="mt-2 rounded-md border border-warning/25 bg-warning-subtle/35 p-2">
          <div className="t-caption flex items-center gap-1.5 text-warning">
            <AlertTriangle className="size-3" />
            {copy.warnings}
          </div>
          <ul className="mt-1 space-y-0.5">
            {suggestion.warnings.map((item, index) => (
              <li className="t-meta text-warning" key={`${index}-${item}`}>{item}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {reviewInEditor ? null : (
        <>
          {/* Der Fehlschlag steht bei den Knoepfen, die ihn ausloesen. Bei
              reviewInEditor traegt die Blockkarte im Editor beide. */}
          {error ? <SuggestionErrorLine message={error} /> : null}
        <div className="mt-2 flex items-center justify-end gap-1.5">
          <Button
            disabled={Boolean(publishDisabledReason)}
            onClick={() => onReject(suggestion.id)}
            size="sm"
            title={publishDisabledReason ?? undefined}
            type="button"
            variant="ghost"
          >
            <X className="size-3.5" />
            {copy.reject}
          </Button>
          <Button
            disabled={Boolean(publishDisabledReason)}
            onClick={() => onAccept(suggestion)}
            size="sm"
            title={publishDisabledReason ?? undefined}
            type="button"
          >
            <Check className="size-3.5" />
            {copy.accept}
          </Button>
        </div>
        </>
      )}
    </div>
  )
}

/** The editor without an open document: what is missing, in one sentence,
 * and the one action that leads on. A report of a research comes in through
 * the menu of the file area. */
function EditorEmptyState({
  copy,
  dispatch,
}: {
  copy: EditorCopy
  dispatch: Dispatch<ResearchDeskAction>
}) {
  return (
    <div className="flex min-h-0 w-full flex-1 items-center justify-center bg-background px-6 py-8">
      <EmptyState
        action={(
          <Button
            onClick={() => {
              requestNewDocumentFocus()
              dispatch({ title: copy.untitledDocument, type: 'createEditorDocument' })
            }}
            type="button"
          >
            <SquarePen />
            {copy.createDocument}
          </Button>
        )}
        body={copy.emptyBody}
        data-editor-empty
        icon={FileText}
        title={copy.emptyTitle}
      />
    </div>
  )
}

function ToolbarButton({
  active,
  disabled,
  icon: Icon,
  label,
  onClick,
}: {
  active?: boolean
  disabled?: boolean
  icon: typeof Bold
  label: string
  onClick: () => void
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          aria-label={label}
          aria-pressed={active}
          className={cn(active && 'bg-brand-subtle text-brand')}
          disabled={disabled}
          onClick={onClick}
          size="icon"
          type="button"
          variant="ghost"
        >
          <Icon className="size-3.5" />
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  )
}

function TooltipButton({
  children,
  className,
  disabled = false,
  label,
  onClick,
}: {
  children: ReactNode
  className?: string
  disabled?: boolean
  label: string
  onClick: () => void
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          aria-label={label}
          className={cn('shrink-0', className)}
          disabled={disabled}
          onClick={onClick}
          size="icon"
          type="button"
          variant="ghost"
        >
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  )
}

function confirmProjectionFallbackExport(
  confirmedAt: string,
  locale: 'de' | 'en',
): boolean {
  const timestamp = new Date(confirmedAt).toLocaleString(intlLocale(locale))
  return window.confirm(fill(translations[locale].editorWorkspace.theLiveProjectionIs, { timestamp }))
}

function messageFromUnknown(error: unknown) {
  if (error instanceof Error) return error.message
  return String(error)
}

/** Keeps the boundary staged until the matching Tiptap instance has committed.
 * The data body is checked before this child mounts, so an editor can never
 * initialise from a metadata-only empty string and become visible as ready. */
function EditorDocumentSurfaceReadiness({
  children,
  ready,
}: {
  children: ReactNode
  ready: boolean
}) {
  useStructuralRenderBlocker(!ready)
  return children
}

function EditorDocumentBodyError({
  error,
  locale,
  onRetry,
}: {
  error: string | null
  locale: 'de' | 'en'
  onRetry?: () => void
}) {
  return (
    <div
      className="flex min-h-0 flex-1 items-center justify-center bg-background px-8 py-10"
      data-editor-document-body-error=""
      role="alert"
    >
      <div className="flex max-w-md flex-col items-center gap-3 text-center">
        <AlertTriangle aria-hidden="true" className="size-5 text-warning" />
        <p className="t-body font-medium text-foreground">
          {translations[locale].editorWorkspace.theDocumentBodyCould}
        </p>
        {error ? <p className="t-meta text-muted-foreground">{error}</p> : null}
        {onRetry ? (
          <Button onClick={onRetry} size="sm" type="button" variant="outline">
            <RefreshCw aria-hidden="true" className="icon-sm" />
            {translations[locale].common.retry}
          </Button>
        ) : null}
      </div>
    </div>
  )
}

/** Document-shaped placeholder for the scrollable body only, using the live
 * surface's padding. It appears only after the shared structural delay; the
 * top bar, explorer, inspector, and composer remain stable. */
function EditorDocumentSkeleton() {
  const paragraph = (key: number, widths: readonly string[]) => (
    <div className="flex flex-col gap-2.5" key={key}>
      {widths.map((width, index) => (
        <Skeleton className={cn('h-4', width)} key={index} />
      ))}
    </div>
  )
  return (
    <div aria-hidden className="flex min-h-0 flex-1 flex-col gap-6 overflow-hidden px-10 py-8">
      <Skeleton className="h-7 w-1/2" />
      {paragraph(0, ['w-[94%]', 'w-[88%]', 'w-[91%]', 'w-[60%]'])}
      {paragraph(1, ['w-[85%]', 'w-[90%]', 'w-[93%]', 'w-[72%]'])}
      <Skeleton className="h-5 w-1/3" />
      {paragraph(2, ['w-[90%]', 'w-[86%]', 'w-[94%]', 'w-[64%]'])}
      {paragraph(3, ['w-[92%]', 'w-[87%]', 'w-[55%]'])}
      <Skeleton className="h-5 w-2/5" />
      {paragraph(4, ['w-[89%]', 'w-[93%]', 'w-[84%]', 'w-[68%]'])}
      {paragraph(5, ['w-[91%]', 'w-[88%]', 'w-[76%]'])}
    </div>
  )
}
