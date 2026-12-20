import {
  useCallback,
  useDeferredValue,
  useEffect,
  useLayoutEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  useSyncExternalStore,
} from 'react'
import { createPortal } from 'react-dom'
import { useReducedMotion } from 'motion/react'
import {
  uploadServerFile,
  reserveServerFileUpload,
  fetchKnowledgeDocumentText,
  fetchServerFileContent,
  fetchServerFileInfo,
  hasHttpStatus,
  listResearchRuns,
  loginLocal,
  saveAssetGroup,
  saveAssetSection,
  searchKnowledge,
  setExpectedUserIdentity,
  type AuthConfig,
  type ClientOptions,
} from '@/api/inqtrixClient'
import {
  type AuthMode,
  type GatewayAction,
  deskAuthMode,
  isCookieSessionMode,
  isGatewayMode,
  isKnownAuthMode,
} from '@/features/auth/authMode'
import { AuthLockScreen } from './components/AuthLockScreen'
import { useSessionTitle } from '@/features/sessionTitle/useSessionTitle'
import { clearPendingInputs, createCanvasSaveRegistry, type TabSends } from '@/features/agent'
import { updateTitleDraftIdentity } from '@/features/sessionTitle/draftStorage'
import { hydrateSharedEditorTarget } from '@/features/sharing/sharedEditorTarget'
import { useEditorHistoryApi } from '@/features/editor/useEditorHistoryApi'
import {
  confirmedProjectionFallback,
  flushCollaborationProjectionBarrier,
  type CollaborationProjectionController,
} from '@/features/editor/collaborationProjection'
import { useAssetHistoryApi } from '@/features/fileLibrary/useAssetHistoryApi'
import { useVectorIndexHistoryApi } from '@/features/fileLibrary/useVectorIndexHistoryApi'
import { preferencesWithLastChoicesKept } from '@/features/account/accountPreferencesSync'
import { useAccountPreferences } from '@/features/account/useAccountPreferences'
import { useProjectServerImport } from '@/features/project/useProjectServerImport'
import { prepareProjectFileImport } from '@/features/project/detachedImport'
import EditorWorkspace, {
  EditorFileTree,
  type EditorDocumentDetailsSummary,
  type EditorRecoveryCaptureProvider,
} from '@/features/editor/EditorWorkspace'
import { editorCopy } from '@/features/editor/editorCopy'
import { EditorListBridgeContext, type EditorListBridge } from '@/features/editor/editorListBridge'
import { createEditorOutlineChannel } from '@/features/editor/editorOutline'
import { exportProject, loadProject, saveProject } from '@/features/project/fileSystem'
import {
  chatRuleOptionsFromRules,
  mentionableReportOptions,
  projectAgentTargetEditorDocuments,
  projectChatRules,
  projectEditorDocuments,
  projectEditorFolders,
  projectFileAssets,
  projectResearchJobs,
  projectVectorIndexes,
  selectedEditorDocument,
  type ChatAttachmentChipModel,
} from '@/features/project/selectors'
import type {
  EmbedModelDescriptor,
  EditorDocumentRecord,
  ProjectPreferences,
  ProjectState,
} from '@/features/project/types'
import { EMBED_MODELS } from '@/features/project/types'
import { ANSWER_DELTA_TYPE, createEventContractGate, useBrowserEventStream } from '@/features/researchRuns'
import { RunStillCancellingError, useResearchRunApi } from '@/features/researchRuns/useResearchRunApi'
import { useResearchRunImport } from '@/features/researchRuns/useResearchRunImport'
import { useServerDiscovery } from '@/features/researchRuns/useServerDiscovery'
import { isMissingServerTimeouts } from '@/features/researchRuns/clientTimeouts'
import type {
  ChatModelOption,
  ChatModelTier,
  NodeModelResolution,
  ResearchRunEvent,
  ResearchRunResult,
  ResearchRunSummary,
} from '@/features/researchRuns/types'
import { SettingsWindow, type SettingsRequest } from '@/features/settings/SettingsWindow'
import { AgentSessionList } from '@/features/agent/AgentSessionList'
import { AgentWorkspace } from '@/features/agent/AgentWorkspace'
import {
  browserStorage,
  createRunEventCoalescer,
  DEMO_OPERATION_DESCRIPTORS,
  readLastAgentSession,
  registerEventCatalog,
  registerOperationDescriptors,
  registerWorkflowPhases,
  rememberLastAgentSession,
} from '@/features/agent'
import type { AgentSessionRecord } from '@/features/agent'
import { useAgentSessionsApi } from '@/features/agent/useAgentSessionsApi'
import { emptyAgentComposerDraft, hasUnsentAgentDraft } from '@/features/agent/composerDraft'
import { effectiveAgentAutonomy } from '@/features/agent/agentStatusOverview'
import { reportComposedCharsMax } from '@/features/agent/reportRequirement'
import { createAgentDemo } from '@/features/agent/demo'
import { agentRuleSources } from '@/features/agent/contextCategories'
import {
  createDemoKnowledgeDataSource,
} from '@/features/knowledge/demo'
import type { KnowledgeCollectionOption, KnowledgeDataSource } from '@/features/knowledge/types'
import { isAdminRole } from '@/features/auth/roleAccess'
import { readGatewaySignedOut, reloadApplication, useAuthSession } from '@/features/auth/useAuthSession'
import { flushActiveCollaborationDocuments } from '@/features/editor/useCollaborationDocument'
import { useReplacedGenerationRecovery } from '@/features/editor/collaborationRecovery'
import {
  knowledgeCollectionOptions,
  useKnowledgeCollectionsApi,
} from '@/features/knowledge/useKnowledgeCollectionsApi'
import { QuotaMeterProvider } from '@/features/quota/QuotaMeterContext'
import {
  carryToNewSession,
  collectionIdsForSession,
  withSessionCollectionIds,
} from '@/features/agent/sessionComposer'
import { ShareDialog } from '@/features/sharing/ShareDialog'
import { DEMO_OWNER } from '@/features/sharing/demoShares'
import { isSharingEnabled } from '@/features/sharing/gate'
import { openAt, type OpenTarget } from './frame/openAt'
import { placeOfShare } from './frame/places'
import { servedStack } from './servedStack'
import { useSharingInbox } from '@/features/sharing/useSharingInbox'
import { refreshTokenFor, useUserInvalidationEvents } from '@/features/sharing/useUserInvalidationEvents'
import type { InboxShare } from '@/features/sharing/types'
import { seedDemoStack } from '@/features/admin/demo'
import { useTemplateSync } from '@/features/promptLibrary/useTemplateSync'
import { researchTiers } from '@/features/agent'
import { DeepResearchWorkspace } from '@/features/deepResearch/DeepResearchWorkspace'
import { useOpenResearch } from '@/features/deepResearch/openResearch'
import { useResearchActivity } from '@/features/deepResearch/researchActivity'
import { researchLibraryEntries } from '@/features/deepResearch/researchLibrary'
import { setStartMode } from '@/features/deepResearch/startMode'
import { TEMPLATE_KINDS, templateItems } from '@/features/promptLibrary/templates'
import { actionItems, searchActions } from '@/features/search/searchActions'
import { RECENT_GROUPS, RECENT_ROWS, recentItems, type SearchGroup, type SearchItem } from '@/features/search/searchModel'
import { searchShortcut, settingsShortcut, useAppShortcuts } from '@/features/search/searchShortcut'
import {
  collectionItems,
  documentItems,
  fileItems,
  indexItems,
  researchItems,
  sessionItems,
  settingsItems,
  templateSearchItems,
} from '@/features/search/searchSources'
import { focusWhatOpened, SearchWindow } from '@/features/search/SearchWindow'
import {
  SETTINGS_GROUPS,
  sectionAvailability,
  sectionsOf,
  type SettingsSectionId,
  type SettingsWindowKind,
} from '@/features/settings/settingsSections'
import { countLabel } from '@/i18n/plural'
import { FileLibraryWorkspace } from '@/features/fileLibrary/FileLibraryWorkspace'
import { resourceActivity } from '@/features/fileLibrary/resourcesModel'
import { useDemoIndexRuns } from '@/features/fileLibrary/useDemoIndexRuns'
import {
  assetRecordFromServer,
  serverGroupPayload,
  serverSectionPayload,
  serverUploadBinding,
} from '@/features/fileLibrary/assetSync'
import { PromptLibraryWorkspace } from '@/features/promptLibrary/PromptLibraryWorkspace'
import { useSkillsApi } from '@/features/skills/useSkillsApi'
import {
  createFileUploadRegistry,
  serverUploadFailureMessage,
  type ServerFileUpload,
  type FileUploadRegistry,
  type UploadBinding,
} from '@/features/files/ingest'
import { useLocale } from '@/i18n/LocaleProvider'
import { fromWidth } from '@/styles/breakpoints'
import { useTheme } from '@/theme/ThemeProvider'
import { ActionErrorBand, SyncErrorBand } from './frame/ActionErrorBand'
import { AppFrame, type FrameControls } from './frame/AppFrame'
import { FrameSurfaceContext } from './frame/frameSidebarSlot'
import { useMediaQuery } from './hooks/useMediaQuery'
import { FRAME_VIEWS } from './types'
import {
  initializeResearchDeskState,
  researchDeskReducer,
  stackOptions,
} from './state'
import { carriedErrorText, messageFromError, readerTexts } from '@/api/requestErrorText'
import { intlLocale } from '@/lib/time'
import { translations } from '@/i18n/translations'
import { fill } from '@/i18n/fill'

type ChatModelOptionsState = {
  options: ChatModelOption[]
  status: 'available' | 'missing' | 'unresolved'
}

type SharedOpenTarget = Pick<InboxShare, 'resource_id' | 'resource_type'>

export function ResearchDesk({
  authConfig = null,
}: { authConfig?: AuthConfig | null } = {}) {
  const { locale, setLocale, t } = useLocale()
  const {
    agentMemoryEnabled,
    agentModelTier,
    chatModelTier,
    contrastMode,
    lastAgentTier,
    lastResearchProfile,
    modelProvider,
    preset: themePreset,
    setAgentMemoryEnabled,
    setAgentModelTier,
    setChatModelTier,
    setContrastMode,
    setLastAgentTier,
    setLastResearchProfile,
    setModelProvider,
    setPreset: setThemePreset,
    setTheme,
    setUserBubbleTone,
    theme,
    userBubbleTone,
  } = useTheme()
  const reduceMotion = useReducedMotion()
  const isDesktop = useMediaQuery(fromWidth('lg'))
  const [state, dispatch] = useReducer(
    researchDeskReducer,
    undefined,
    initializeResearchDeskState,
  )
  // "Open this there", for the search, the sidebar, the shares and the
  // places (frame/openAt.ts). Stable: dispatch never changes.
  const openPlace = useCallback((target: OpenTarget) => openAt(target, {
    selectSession: (sessionId) => dispatch({ sessionId, type: 'selectAgentSession' }),
    showView: (view) => dispatch({ type: 'setActiveView', view }),
  }), [])
  const uploadRegistryRef = useRef<FileUploadRegistry | null>(null)
  if (uploadRegistryRef.current === null) {
    uploadRegistryRef.current = createFileUploadRegistry()
  }
  const uploadRegistry = uploadRegistryRef.current
  useEffect(() => {
    uploadRegistry.clear()
  }, [state.projectEpoch, uploadRegistry])
  useEffect(() => {
    for (const asset of Object.values(state.fileAssets)) {
      if (
        asset.uploadStatus === 'ready'
        || asset.uploadStatus === 'cancelled'
        || (asset.lifecycleStatus ?? 'active') !== 'active'
      ) {
        uploadRegistry.delete(asset.id)
      }
    }
  }, [state.fileAssets, uploadRegistry])
  const [projectAction, setProjectAction] = useState<'export' | 'load' | 'save' | null>(null)
  const [projectActionError, setProjectActionError] = useState<string | null>(null)
  const [apiKey, setApiKey] = useState('')
  const [apiKeyDraft, setApiKeyDraft] = useState('')
  const [authLockError, setAuthLockError] = useState<string | null>(null)
  const [isAuthSubmitting, setIsAuthSubmitting] = useState(false)
  // Credential-mode (local) login fields; the password never persists
  // beyond a successful submit.
  const [authIdentifier, setAuthIdentifier] = useState('')
  const [authPassword, setAuthPassword] = useState('')
  const [inputRevision, setInputRevision] = useState(0)
  const [followupRevision, setFollowupRevision] = useState(0)
  const refreshFollowups = useCallback(() => setFollowupRevision((n) => n + 1), [])
  const [localResourceRefreshRevision, setLocalResourceRefreshRevision] = useState(0)
  const [sharedOpenTarget, setSharedOpenTarget] = useState<SharedOpenTarget | null>(null)
  const [sharedResourceError, setSharedResourceError] = useState<string | null>(null)
  // Mirrors the cookie session's authenticated state for the run-list hook
  // (declared before it; the session itself resolves later from health).
  const [cookieAuthed, setCookieAuthed] = useState(false)
  const activeCollaborationControllerRef = useRef<{
    controller: CollaborationProjectionController
    documentId: string
  } | null>(null)
  const handleCollaborationControllerChange = useCallback((
    registration: {
      controller: CollaborationProjectionController
      documentId: string
    } | null,
  ) => {
    activeCollaborationControllerRef.current = registration
  }, [])
  const allJobs = useMemo(
    () => projectResearchJobs(state, locale),
    [locale, state.researchRunOrder, state.researchRuns],
  )
  useEffect(() => {
    if (sharedOpenTarget?.resource_type !== 'run') return
    if (allJobs.some((job) => job.id === sharedOpenTarget.resource_id)) {
      // A shared report of a research opens on its page under "Deep Research".
      openPlace({ place: 'deep-research', research: sharedOpenTarget.resource_id })
      setSharedOpenTarget(null)
      return
    }
    const agentRun = state.agentRuns[sharedOpenTarget.resource_id]
    if (!agentRun) return
    openPlace({ place: 'agent', session: agentRun.sessionId ?? agentRun.runId })
    setSharedOpenTarget(null)
  }, [allJobs, openPlace, sharedOpenTarget, state.agentRuns])
  // Stable identity (dispatch is stable, so this never changes).
  const handleSetReportAutocomplete = useCallback(
    (runId: string, includeInAutocomplete: boolean) =>
      dispatch({ includeInAutocomplete, runId, type: 'setResearchRunAutocomplete' }),
    [],
  )
  const isDemoMode = state.connection.kind === 'demo'
  // What goes on among the resources, for the sidebar of every page.
  const resourcesActivity = useMemo(
    () => resourceActivity({
      fileAssetOrder: state.fileAssetOrder,
      fileAssets: state.fileAssets,
      indexingJobs: state.indexingJobs,
      vectorIndexes: state.vectorIndexes,
    }),
    [state.fileAssetOrder, state.fileAssets, state.indexingJobs, state.vectorIndexes],
  )

  /** The view the WORKSPACE renders, one step behind the view the CHROME
   * renders.
   *
   * A desk switch tears the old workspace down and builds the new one up.
   * That build blocks the main thread for up to a few hundred milliseconds,
   * more on ordinary office hardware. In the same urgent update as
   * `activeView` itself, nothing could paint until it finished: the click
   * would look ignored, the old desk would stay frozen on screen, and only
   * then would the entry animation start. That stall — not the animation —
   * is what reads as "it jumps".
   *
   * Rail and topbar keep reading `state.ui.activeView`, so the button
   * highlights and the title change in the very next frame. Only the
   * workspace reads this deferred copy: React builds it in a non-urgent lane
   * and yields to the browser while it does, so the previous desk stays
   * painted and interactive until the new one is ready to appear whole. */
  const deferredActiveView = useDeferredValue(state.ui.activeView)

  const chatRules = useMemo(
    () => projectChatRules(state),
    [state.chatRuleOrder, state.chatRules],
  )
  const reportOptions = useMemo(
    () => mentionableReportOptions(state),
    [state.researchRunOrder, state.researchRuns],
  )
  // Memoized so the reference is stable across unrelated re-renders: the
  // account-preferences autosave effect then re-arms only on a genuine
  // preference change, matching the stable-reference contract the sibling
  // sync hooks rely on.
  const currentPreferences = useMemo<ProjectPreferences>(
    () => ({
      agentMemoryEnabled,
      agentModelTier,
      chatModelTier,
      contrastMode,
      lastAgentTier,
      lastResearchProfile,
      locale,
      modelProvider,
      theme,
      themePreset,
      userBubbleTone,
    }),
    [
      agentMemoryEnabled,
      agentModelTier,
      chatModelTier,
      contrastMode,
      lastAgentTier,
      lastResearchProfile,
      locale,
      modelProvider,
      theme,
      themePreset,
      userBubbleTone,
    ],
  )
  const handleApiSummary = useCallback((summary: ResearchRunSummary, options?: { select?: boolean }) => {
    dispatch({ select: options?.select, summary, type: 'upsertApiRunSummary' })
  }, [])
  const handleApiSummaryReplacement = useCallback((summaries: ResearchRunSummary[]) => {
    dispatch({ summaries, type: 'replaceApiRunSummaries' })
  }, [])
  const handleImportedRun = useCallback((sourceRunId: string, summary: ResearchRunSummary) => {
    dispatch({ sourceRunId, summary, type: 'adoptImportedApiRun' })
  }, [])
  // Live events go through ONE coalescer: the live text frames of an attempt
  // (a reconnect replays the attempt from its first frame on) become one
  // dispatch per animation frame; every other event flushes first, so
  // nothing reorders.
  const liveEventCoalescer = useRef(
    createRunEventCoalescer(ANSWER_DELTA_TYPE, (event) => dispatch({
      event,
      // Arrival time for the run clock's server offset (a frame of
      // coalescing is far below its one-second resolution).
      receivedAt: Date.now() / 1000,
      type: 'appendApiRunEvent',
    })),
  ).current
  const handleApiEvent = useCallback((event: ResearchRunEvent) => {
    liveEventCoalescer.push(event)
    if (event.type === 'inqtrix.agent.input.consumed') setInputRevision((n) => n + 1)
  }, [liveEventCoalescer])
  // Catch-up batches (SSE replay after a reload/reconnect, first polling
  // page): one dispatch, one commit, no arrivedLive — history renders in
  // place instead of replaying itself row by row. A live text frame the
  // coalescer still holds came before the batch, so it lands first.
  const handleApiHistory = useCallback((events: ResearchRunEvent[]) => {
    liveEventCoalescer.flush()
    dispatch({ events, type: 'appendApiRunEvents' })
  }, [liveEventCoalescer])
  const handleApiResult = useCallback((result: ResearchRunResult, finishedAt?: string) => {
    dispatch({ finishedAt, result, type: 'attachApiRunResult' })
  }, [])
  const handleApiRunError = useCallback((runId: string, message: string) => {
    dispatch({ message, runId, type: 'markApiRunError' })
  }, [])
  const handleApiResultError = useCallback((runId: string, message: string) => {
    dispatch({ message, runId, type: 'markApiRunResultError' })
  }, [])
  const handleApiRunUnavailable = useCallback((runId: string) => {
    dispatch({ runId, type: 'markApiRunUnavailable' })
  }, [])
  // Server discovery (health/capabilities/stacks) is workspace-INDEPENDENT and
  // resolved first, because `health` gates cookie mode and `capabilities` gates
  // the persistence tier -- both feeding the auth + namespace resolution below.
  const {
    capabilities,
    defaultStackName,
    health,
    lastError: discoveryError,
    ready: discoveryReady,
    stackDiscoveryStatus,
    stackNames: apiStackNames,
    stacks: apiStacks,
  } = useServerDiscovery({ enabled: !isDemoMode })
  // How every tool and operation shows comes from the descriptors the
  // server publishes with its capabilities (the demo: their twin). They
  // are registered before paint, as the capabilities arrive; the agent
  // sessions sync only once they are there, and the demo registers its
  // twin before it reduces its runs.
  const operationDescriptors = isDemoMode ? DEMO_OPERATION_DESCRIPTORS : capabilities?.agent?.tools
  useLayoutEffect(() => {
    registerOperationDescriptors(operationDescriptors)
  }, [operationDescriptors])
  // The run event types the server's catalog names arrive the same way: a
  // type the reducer has no handler for shows as its entry presents it,
  // and one the catalog does not name is not applied. The demo sends only
  // types the reducer handles itself.
  const eventCatalog = isDemoMode ? undefined : capabilities?.events
  useLayoutEffect(() => {
    registerEventCatalog(eventCatalog)
  }, [eventCatalog])
  // The phases each workflow declares arrive with its entry: a run's phase
  // list shows them. The demo's runs report none.
  const workflows = isDemoMode ? undefined : capabilities?.algorithms
  useLayoutEffect(() => {
    registerWorkflowPhases(workflows)
  }, [workflows])
  // No Silent Fallbacks: warn once when a real backend exposes no timeouts block
  // (older server) so the editor's fixed-fallback aborts are never silent.
  const clientTimeoutsWarnedRef = useRef(false)
  useEffect(() => {
    if (isMissingServerTimeouts(capabilities) && !clientTimeoutsWarnedRef.current) {
      clientTimeoutsWarnedRef.current = true
      console.warn(
        '/v1/capabilities exposed no timeouts block; editor client '
        + 'aborts are using fixed fallbacks. Update the backend so client '
        + 'timeouts track the server waits.',
      )
    }
  }, [capabilities])
  // Auth + the per-user project namespace are resolved here, after discovery and
  // before the run-API hook, so the run hook and every project-data call scope to
  // the SAME namespace from one resolved session (no in-hook re-probe).
  // Read once per page life: a sign-out in another tab reloads this one.
  const [gatewaySignedOut] = useState(readGatewaySignedOut)
  const authMode: AuthMode = deskAuthMode(health, { demo: isDemoMode, gatewaySignedOut })
  const isCookieMode = isCookieSessionMode(authMode)
  // A server ahead of or behind this bundle can report a mode this build
  // does not render. It then falls through to the token form, which cannot
  // unlock it -- so say so instead of leaving the operator with a dead form.
  useEffect(() => {
    if (!isDemoMode && health?.auth_mode && !isKnownAuthMode(health.auth_mode)) {
      console.warn(
        `[inqtrix] the server reports auth_mode "${health.auth_mode}", which `
        + 'this build does not support. Sign-in is unavailable until the '
        + 'frontend and backend are on the same version.',
      )
    }
  }, [health?.auth_mode, isDemoMode])
  const isGateway = isGatewayMode(authMode)
  const {
    session: authSession,
    gatewayState: gatewaySessionState,
    login: ssoLogin,
    logout: ssoLogout,
    logoutError,
    refresh: refreshAuthSession,
    refreshing: authSessionRefreshing,
  } = useAuthSession(
    isCookieMode,
    state.workspaceId,
    flushActiveCollaborationDocuments,
    isGateway,
  )
  const handleGatewayAction = useCallback((action: Exclude<GatewayAction, null>) => {
    if (action === 'retry') {
      void refreshAuthSession()
    } else if (action === 'signInAgain') {
      ssoLogin()
    } else {
      reloadApplication()
    }
  }, [refreshAuthSession, ssoLogin])
  const lastTitleIdentityRef = useRef<string | null | undefined>(undefined)
  useEffect(() => {
    const identity
      = isCookieMode && authSession.status === 'authenticated'
        ? authSession.user?.id ?? null
        : null
    setExpectedUserIdentity(identity)
    lastTitleIdentityRef.current = updateTitleDraftIdentity(lastTitleIdentityRef.current, identity,
      !isCookieMode || authSession.status !== 'unknown')
    return () => setExpectedUserIdentity(null)
  }, [authSession.status, authSession.user?.id, isCookieMode])
  const handleLogout = useCallback(async (returnFocusTo: HTMLElement | null = null) => {
    const succeeded = await ssoLogout()
    if (succeeded) { clearPendingInputs(); return }
    // The settings tell why, where the sign-in is shown. Already open, they
    // keep the control their closing returns the focus to.
    setSettingsRequest((current) => ({
      returnFocusTo: current?.returnFocusTo ?? returnFocusTo,
      section: 'security',
      window: 'settings',
    }))
  }, [ssoLogout])
  // Project-persistence tier: durable server persistence is offered only
  // by a Postgres backend (not demo). For an authenticated cookie-session user
  // (local/oidc) it is AUTOMATIC -- serverSyncEnabled is derived from the
  // session below, so the project auto-hydrates on boot and auto-saves with no
  // opt-in. The apikey / local-first tiers keep the explicit import opt-in.
  const projectPersistenceAvailable =
    !isDemoMode && capabilities?.features.project_persistence === true
  // The single auth gate: admitted to list/run when anonymous (`none`), apikey
  // with a key, or a live cookie session. Drives the run list, the auth-lock
  // screen (below), and the namespace flip -- all from the one resolved session.
  const authUnlocked =
    authMode === 'none'
    || (authMode === 'apikey' && apiKey.trim() !== '')
    || (isCookieMode && authSession.status === 'authenticated')
  // The workspace namespace every project-data + run server call scopes to. For
  // an authenticated cookie-session user it is the per-user namespace resolved
  // from the session (adopted once on first boot, identical on every device, so
  // the project follows the user); otherwise (anonymous / apikey / local-first /
  // demo) it stays the browser-local id. Gated on the SAME signal as authUnlocked
  // (authSession.status), so the namespace is in hand the instant the desk is
  // usable: a run created the moment the composer unlocks already scopes to the
  // namespace (no browser-id window). serverSyncEnabled (which activates the
  // project-data sync hooks) lags one render behind via cookieAuthed, by which
  // point this is already the namespace -- so the sync lifecycle keys on the
  // per-user namespace from its first hydrate and never re-keys from the browser id.
  const effectiveWorkspaceId =
    projectPersistenceAvailable
    && authSession.status === 'authenticated'
    && authSession.projectNamespace
      ? authSession.projectNamespace
      : state.workspaceId
  // The server keeps no selection: the agent session opened last is
  // remembered in this browser for each user and workspace, and a reload
  // writes it back as the remembered choice that every restore reads. Known
  // only once the server named its sign-in, and the session its user.
  const lastAgentSessionUser = !discoveryReady || isDemoMode
    ? null
    : isCookieMode
      ? (authSession.status === 'authenticated' ? authSession.user?.id ?? null : null)
      : authMode
  useEffect(() => {
    // Discovery starts with a provisional anonymous session. It cannot
    // establish a sign-out or authorize discarding an unconfirmed send.
    if (health && lastAgentSessionUser) clearPendingInputs(lastAgentSessionUser)
  }, [health, lastAgentSessionUser])
  const lastAgentSessionScope = useMemo(
    () => (lastAgentSessionUser === null
      ? null
      : { userId: lastAgentSessionUser, workspaceId: effectiveWorkspaceId }),
    [effectiveWorkspaceId, lastAgentSessionUser],
  )
  useEffect(() => {
    if (!lastAgentSessionScope) return
    const sessionId = readLastAgentSession(browserStorage(), lastAgentSessionScope)
    if (sessionId) dispatch({ sessionId, type: 'restoreAgentSessionChoice' })
  }, [lastAgentSessionScope])
  useEffect(() => {
    if (!lastAgentSessionScope || !state.selectedAgentSessionId) return
    rememberLastAgentSession(browserStorage(), lastAgentSessionScope, state.selectedAgentSessionId)
  }, [lastAgentSessionScope, state.selectedAgentSessionId])
  // One event stream per browser and user: the runs, indexing jobs and
  // invalidations of every tab of this user come through the one tab that
  // holds it. Mounted here and nowhere else.
  const browserEvents = useBrowserEventStream({
    enabled: !isDemoMode
      && isCookieMode
      && authSession.status === 'authenticated',
    userId: authSession.user?.id ?? null,
    workspaceId: effectiveWorkspaceId,
  })
  const userInvalidation = useUserInvalidationEvents({
    enabled: !isDemoMode
      && isCookieMode
      && authSession.status === 'authenticated',
    events: browserEvents,
    gateway: isGateway,
    userId: authSession.user?.id ?? null,
  })
  // Each list refreshes for the scopes that can change it: a run starting or
  // finishing touches the run list only. A local mutation, a reconnect, a
  // reset or an unknown scope refreshes every list.
  const scopedRefreshToken = (scopes: readonly string[]) =>
    refreshTokenFor(userInvalidation.refresh, scopes) + localResourceRefreshRevision
  const runsRefreshToken = scopedRefreshToken(['runs', 'sharing']) + followupRevision
  const skillsRefreshToken = scopedRefreshToken(['skills'])
  const knowledgeRefreshToken = scopedRefreshToken(['knowledge_collections', 'indexing', 'sharing'])
  const editorRefreshToken = scopedRefreshToken(['editor_documents', 'sharing', 'collaboration_guest_policy'])
  const sharingListRefreshToken = scopedRefreshToken(['sharing'])
  const templatesRefreshToken = scopedRefreshToken(['prompt_templates'])
  const deletionOperationsRefreshToken = scopedRefreshToken(['deletion_operations'])
  const shareDialogRefreshToken = scopedRefreshToken(['sharing', 'editor_documents', 'collaboration_guest_policy'])
  const requestResourceRefresh = useCallback(() => {
    setLocalResourceRefreshRevision((current) => current + 1)
  }, [])
  const contentClientOptions = useMemo<ClientOptions>(
    () => ({
      apiKey: apiKey.trim() || undefined,
      workspaceId: effectiveWorkspaceId,
    }),
    [apiKey, effectiveWorkspaceId],
  )
  // Skill library: server-first behind features.skills; the
  // demo serves its in-memory list so the tab stays demo-visible.
  const skillsEnabled = isDemoMode
    || (capabilities?.features.skills === true && authUnlocked)
  // Memoized: an inline literal would give useSkillsApi.refresh a new
  // identity per render, and its load effect would refetch /v1/skills
  // in a loop (every completed fetch renders the next one).
  const skillsClientOptions = useMemo(
    () =>
      isDemoMode
        ? null
        : authUnlocked
          ? contentClientOptions
          : null,
    [authUnlocked, contentClientOptions, isDemoMode],
  )
  const skillsApi = useSkillsApi({
    clientOptions: skillsClientOptions,
    demo: isDemoMode,
    enabled: skillsEnabled,
    refreshToken: skillsRefreshToken,
  })
  // From the first server that names another run event contract no run
  // frame is applied, and the page reloads itself once no unsent agent draft
  // would be lost; the capabilities and the draft feed it below.
  const agentDraftOpenRef = useRef(false)
  const [eventContract] = useState(() => createEventContractGate({
    hasUnsentDraft: () => agentDraftOpenRef.current,
    reload: reloadApplication,
    storage: () => window.sessionStorage,
  }))
  const {
    cancelRun,
    deleteRun,
    lastError: runError,
    pollingRunIds,
    replayRunHistory,
    retryResult: retryRunResult,
    runsHydrated,
    submitRun,
  } = useResearchRunApi({
    apiKey: apiKey.trim() || undefined,
    // Gate on discoveryReady so listing waits for the real auth mode: until
    // health settles, authMode reads as `none` (authUnlocked true) and would
    // list prematurely under the browser id before the namespace resolves.
    canList: discoveryReady && authUnlocked,
    enabled: !isDemoMode,
    events: browserEvents,
    eventContract,
    onEvent: handleApiEvent,
    onHistory: handleApiHistory,
    onResult: handleApiResult,
    onResultError: handleApiResultError,
    onRunError: handleApiRunError,
    onRunUnavailable: handleApiRunUnavailable,
    onReplace: handleApiSummaryReplacement,
    onSummary: handleApiSummary,
    refreshToken: runsRefreshToken,
    workspaceId: effectiveWorkspaceId,
  })
  // The researches that run or finished unseen, for the sidebar of every page.
  // A research that finishes while its page is on the screen is seen there;
  // before the runs are listed, a research without runs is not known to run.
  const openResearchId = useOpenResearch()
  const researchActivity = useResearchActivity(
    state.agentSessions,
    state.agentSessionOrder,
    state.agentRuns,
    state.ui.activeView === 'deep-research' ? openResearchId : null,
    isDemoMode || runsHydrated,
  )
  // Finished agent runs replay their history only for the open session; the
  // other sessions replay when the user opens them.
  const selectedAgentRunIds = state.selectedAgentSessionId
    ? state.agentSessions[state.selectedAgentSessionId]?.runIds
    : undefined
  useEffect(() => {
    if (selectedAgentRunIds?.length) replayRunHistory(selectedAgentRunIds)
  }, [replayRunHistory, selectedAgentRunIds])
  // One badge for any API error: discovery probes or run operations.
  const apiError = logoutError ?? discoveryError ?? runError
  const knowledgeAvailable = !isDemoMode && capabilities?.features.knowledge === true
  // The server's reason when this deployment cannot build indexes
  // (`operator_disabled`, `store_unreachable`): the database view turns
  // read-only instead of simulating. `null` in demo mode and whenever
  // knowledge works.
  const knowledgeUnavailableReason = !isDemoMode && capabilities && !knowledgeAvailable
    ? capabilities.feature_status?.knowledge?.reason_code ?? null
    : null
  const embedCatalog = useMemo<readonly EmbedModelDescriptor[]>(() => {
    const serverCatalog = capabilities?.knowledge?.embedding_catalog
    if (!knowledgeAvailable || !serverCatalog || serverCatalog.length === 0) {
      return EMBED_MODELS
    }
    return serverCatalog.map((entry) => ({
      dims: entry.card?.dims ?? 0,
      id: entry.model_id,
      label: entry.card?.display_name ?? entry.model_id,
      provider: entry.card?.vendor ?? '',
    }))
  }, [capabilities, knowledgeAvailable])
  const serverFilesAvailable = !isDemoMode && capabilities?.features.files === true
  const serverParserAvailable =
    serverFilesAvailable && capabilities?.features.document_parser === true
  const knowledgeSyncOptions = useMemo(
    () => (knowledgeAvailable
      ? {
          apiKey: apiKey.trim() || undefined,
          events: browserEvents,
          useFileIngestion: serverParserAvailable,
          workspaceId: effectiveWorkspaceId,
        }
      : null),
    [apiKey, browserEvents, knowledgeAvailable, serverParserAvailable, effectiveWorkspaceId],
  )
  // Without a knowledge server an index is built by a simulation, on every
  // page and not only where the resources show.
  useDemoIndexRuns({ dispatch, enabled: knowledgeSyncOptions === null, jobs: state.indexingJobs })
  const projectKnowledgeIndexes = useMemo(
    () => projectVectorIndexes(state),
    [state.vectorIndexOrder, state.vectorIndexes],
  )
  const knowledgeCollectionsApi = useKnowledgeCollectionsApi({
    clientOptions: knowledgeAvailable && authUnlocked
      ? contentClientOptions
      : null,
    enabled: discoveryReady && knowledgeAvailable && authUnlocked,
    refreshToken: knowledgeRefreshToken,
  })
  // An accepted share of a knowledge collection opens among the resources, in
  // its sheet, once the collection is among those the server lists.
  useEffect(() => {
    if (sharedOpenTarget?.resource_type !== 'knowledge_collection') return
    const collectionId = sharedOpenTarget.resource_id
    if (!knowledgeCollectionsApi.collections.some((collection) => collection.id === collectionId)) return
    openPlace({ place: 'database', request: { id: collectionId, kind: 'server-collection' } })
    setSharedOpenTarget(null)
  }, [knowledgeCollectionsApi.collections, openPlace, sharedOpenTarget])
  const liveKnowledgeCollectionOptions = useMemo(
    () => knowledgeCollectionOptions({
      localIndexes: projectKnowledgeIndexes,
      serverCollections: knowledgeCollectionsApi.collections,
      serverLoaded: knowledgeCollectionsApi.loaded,
    }),
    [
      knowledgeCollectionsApi.collections,
      knowledgeCollectionsApi.loaded,
      projectKnowledgeIndexes,
    ],
  )
  // Late-bound handle: the asset-history hook mounts further down, but the
  // upload closure above it must report bound uploads into its synced map.
  const noteServerAssetRecordRef = useRef<(assetId: string) => void>(() => undefined)
  const serverFileUpload = useMemo<ServerFileUpload | undefined>(() => {
    const syncActive = projectPersistenceAvailable && state.serverSyncEnabled
    if (!serverFilesAvailable || !syncActive) return undefined
    const options = { apiKey: apiKey.trim() || undefined, workspaceId: effectiveWorkspaceId }
    // Upload the ORIGINAL bytes — the file appears instantly as a pending
    // row; the MarkItDown upgrade runs in the background (see runServerParse)
    // and again at index time as a fallback. With an active project sync the
    // upload also carries its section binding, so the server persists the
    // collection placement atomically with the bytes (reload-safe).
    return async (file: File, binding: UploadBinding) => {
      const wireBinding = serverUploadBinding(binding)
      const reserved = await reserveServerFileUpload(file, wireBinding, options)
      dispatch({ assets: [assetRecordFromServer(reserved)], type: 'upsertServerAssetMetadata' })
      noteServerAssetRecordRef.current(reserved.id)
      const info = await uploadServerFile(file, options, wireBinding)
      dispatch({ assets: [assetRecordFromServer(info.asset)], type: 'upsertServerAssetMetadata' })
      noteServerAssetRecordRef.current(info.asset.id)
      return {
        error: carriedErrorText(info.upload_operation.error, readerTexts().fileLibrary.uploadFailedLabel),
        operationId: info.upload_operation.operation_id,
        serverFileId: info.asset.server_file_id,
        status: info.asset.upload_status ?? (
          info.upload_operation.status === 'ready' ? 'ready' : 'retrying'
        ),
      }
    }
  }, [apiKey, dispatch, serverFilesAvailable, effectiveWorkspaceId, projectPersistenceAvailable, state.serverSyncEnabled])
  // Pre-flight for bound uploads: the target section (+ group) must exist
  // server-side before a binding referencing it can be accepted. Idempotent
  // PUTs of the records the autosave would push anyway, just earlier.
  const ensureUploadTarget = useCallback(
    async (sectionId: string, groupId: string | null): Promise<boolean> => {
      if (!(projectPersistenceAvailable && state.serverSyncEnabled)) return false
      const section = state.fileLibrarySections[sectionId]
      if (!section) return false
      const options = { apiKey: apiKey.trim() || undefined, workspaceId: effectiveWorkspaceId }
      try {
        await saveAssetSection(section.id, serverSectionPayload(section), options)
        dispatch({ sectionId: section.id, type: 'markFileLibrarySectionServerSynced' })
        if (groupId) {
          const group = state.fileGroups[groupId]
          if (!group) return false
          await saveAssetGroup(group.id, serverGroupPayload(group), options)
        }
        return true
      } catch {
        return false
      }
    },
    [
      apiKey,
      dispatch,
      effectiveWorkspaceId,
      projectPersistenceAvailable,
      state.fileGroups,
      state.fileLibrarySections,
      state.serverSyncEnabled,
    ],
  )
  // Client options for the file-library preview (getAsset body + original file
  // download). Gated on the FILES/persistence tier — NOT on knowledge: an
  // original exists whenever it was uploaded to the files server, independent of
  // whether vector/knowledge is enabled. `serverFileId` is the per-asset gate.
  const fileApiOptions = useMemo<ClientOptions | null>(
    () => (!isDemoMode && (serverFilesAvailable || projectPersistenceAvailable)
      ? { apiKey: apiKey.trim() || undefined, workspaceId: effectiveWorkspaceId }
      : null),
    [apiKey, isDemoMode, serverFilesAvailable, projectPersistenceAvailable, effectiveWorkspaceId],
  )
  const serverFeatureLabels = useMemo<string[] | null>(() => {
    if (isDemoMode || !capabilities) return null
    const features = capabilities.features
    const labels: string[] = []
    if (features.knowledge) labels.push(t.vectorIndex.featureKnowledge)
    if (features.hybrid_retrieval) labels.push(t.vectorIndex.featureHybrid)
    if (features.reranker) labels.push(t.vectorIndex.featureReranker)
    if (features.contextual_retrieval) labels.push(t.vectorIndex.featureContextual)
    if (features.document_parser) labels.push(t.vectorIndex.featureParser)
    if (features.files) labels.push(t.vectorIndex.featureFiles)
    return labels
  }, [capabilities, isDemoMode, t])
  const projectSyncActive = projectPersistenceAvailable && state.serverSyncEnabled
  useSessionTitle({ state, dispatch, enabled: authUnlocked && capabilities?.session_titles?.enabled === true,
    demo: isDemoMode, chatPersisted: projectSyncActive, workspaceId: effectiveWorkspaceId,
    apiKey: apiKey.trim() || undefined, userId: authSession.user?.id, language: locale,
    stack: stackDiscoveryStatus === 'available' ? state.ui.selectedStack : undefined })
  const editorRecoveryCaptureProviderRef =
    useRef<EditorRecoveryCaptureProvider | null>(null)
  const consumeEditorRecoveryCapture = useCallback((documentId: string) => (
    editorRecoveryCaptureProviderRef.current?.(documentId) ?? null
  ), [])
  const setEditorRecoveryCaptureProvider = useCallback((
    provider: EditorRecoveryCaptureProvider | null,
  ) => {
    editorRecoveryCaptureProviderRef.current = provider
  }, [])
  // A collaboration document whose generation was replaced while it held
  // changes the service can no longer confirm keeps them as a recovery copy,
  // so it never holds up the sign-out.
  useReplacedGenerationRecovery({
    dispatch,
    documents: state.editorDocuments,
    workspaceId: effectiveWorkspaceId,
  })
  const {
    conflictCopies: editorConflictCopies,
    error: editorSyncError,
    flushDocumentForShare,
    mergeServerDocument,
    prefetchDocumentBody,
    registerOpenedServerDocument,
    selectedDocumentBodyHydration,
  } = useEditorHistoryApi({
    apiKey: apiKey.trim() || undefined,
    consumeCollaborationRecovery: consumeEditorRecoveryCapture,
    dispatch,
    editorCommentOutbox: state.editorCommentOutbox,
    editorComments: state.editorComments,
    editorDocuments: state.editorDocuments,
    editorFolders: state.editorFolders,
    locale,
    projectEpoch: state.projectEpoch,
    refreshToken: editorRefreshToken,
    selectedDocumentId: state.editorUi.activeDocumentId,
    syncActive: projectSyncActive,
    workspaceId: effectiveWorkspaceId,
  })
  // The Agent Desk's sessions sync here, in the shell, because the sidebar
  // lists them on every page. Each opening of the Agent Desk lists them
  // again, as it did while the sync lived in the desk and mounted with it.
  const [agentListRefresh, setAgentListRefresh] = useState(0)
  const previousViewRef = useRef(state.ui.activeView)
  useEffect(() => {
    const previous = previousViewRef.current
    previousViewRef.current = state.ui.activeView
    if (state.ui.activeView === 'agent' && previous !== 'agent') setAgentListRefresh((count) => count + 1)
  }, [state.ui.activeView])
  // The Editor's documents are listed by the shell too. What only the open
  // Editor knows about them (the document an AI step works on, and how to
  // show a document's details) it hands over through the bridge.
  const editorDetailsRef = useRef<((document: EditorDocumentRecord) => void) | null>(null)
  const [editorListOpen, setEditorListOpen] = useState(false)
  const [editorRunningDocumentId, setEditorRunningDocumentId] = useState<string | null>(null)
  const editorListBridge = useMemo<EditorListBridge>(() => ({
    detailsRef: editorDetailsRef,
    outline: createEditorOutlineChannel(),
    setOpen: setEditorListOpen,
    setRunningDocumentId: setEditorRunningDocumentId,
  }), [])
  const editorListDocuments = useMemo(() => projectEditorDocuments(state), [state.editorDocumentOrder, state.editorDocuments])
  const editorListFolders = useMemo(() => projectEditorFolders(state), [state.editorFolderOrder, state.editorFolders])
  const tabSends = useMemo<TabSends>(() => new Map(), [
    lastAgentSessionUser, effectiveWorkspaceId, state.projectEpoch, isDemoMode,
  ])
  const agentSessionSync = useAgentSessionsApi({
    apiKey: apiKey.trim() || undefined,
    dispatch,
    projectEpoch: state.projectEpoch,
    tabSends,
    inputUser: lastAgentSessionUser,
    // A verified return to this tab refreshes the session list too.
    // Individual run frames do not invalidate the entire sidebar.
    refreshKey: agentListRefresh + userInvalidation.refresh.all,
    sessionGroups: state.agentSessionGroups,
    sessionOrder: state.agentSessionOrder,
    selectedSessionId: state.selectedAgentSessionId,
    sessions: state.agentSessions,
    // The shell stands on the sign-in page too: the sessions wait for the
    // real auth mode (until discovery answers it reads as anonymous) and then
    // for a session, as the run list does. A run's events need the
    // descriptors the capabilities carry, so the sessions wait for them.
    syncActive: !isDemoMode && discoveryReady && authUnlocked && capabilities !== null,
    workspaceId: effectiveWorkspaceId,
  })
  useEffect(() => {
    if (sharedOpenTarget?.resource_type !== 'editor_document') return
    const target = sharedOpenTarget
    const consumeTarget = () => {
      setSharedOpenTarget((current) => (
        current?.resource_type === target.resource_type
          && current.resource_id === target.resource_id
          ? null
          : current
      ))
    }
    if (isDemoMode) {
      setSharedResourceError(translations[locale].shell.theSharedEditorDocument)
      consumeTarget()
      return
    }

    const controller = new AbortController()
    void hydrateSharedEditorTarget(
      target.resource_id,
      { ...contentClientOptions, signal: controller.signal },
      locale,
    ).then((document) => {
      if (controller.signal.aborted) return
      registerOpenedServerDocument(document, 'exact_detail')
      dispatch({ documents: [document], type: 'upsertServerEditorDocuments' })
      dispatch({ document, type: 'setServerEditorDocumentDetail' })
      dispatch({ documentId: document.id, type: 'openEditorDocument' })
      setSharedResourceError(null)
      consumeTarget()
    }).catch((error: unknown) => {
      if (controller.signal.aborted) return
      console.warn('Shared editor document hydration failed.', error)
      setSharedResourceError(messageFromError(error))
      consumeTarget()
    })
    return () => controller.abort()
  }, [
    contentClientOptions,
    dispatch,
    isDemoMode,
    locale,
    registerOpenedServerDocument,
    sharedOpenTarget,
  ])
  const {
    bodyLoadStates: assetBodyLoadStates,
    error: assetSyncError,
    ensureAssetBodiesLoaded,
    noteServerAssetRecord,
    observationStopped: assetObservationStopped,
    retryUpload: retryServerAssetUpload,
  } = useAssetHistoryApi({
    apiKey: apiKey.trim() || undefined,
    dispatch,
    fileAssets: state.fileAssets,
    fileGroups: state.fileGroups,
    fileLibrarySections: state.fileLibrarySections,
    projectEpoch: state.projectEpoch,
    syncActive: projectSyncActive,
    workspaceId: effectiveWorkspaceId,
  })
  noteServerAssetRecordRef.current = noteServerAssetRecord
  const retryAttachmentUpload = useCallback((chip: ChatAttachmentChipModel) => {
    const assetIds = chip.retryAssetIds.filter((assetId) => Boolean(state.fileAssets[assetId]))
    if (assetIds.length === 0) return
    void Promise.all(assetIds.map(async (assetId) => {
      const pending = uploadRegistry.get(assetId)
      dispatch({ assetId, pending: true, type: 'setFileAssetUploadPending' })
      try {
        if (pending && serverFileUpload) {
          const targetReady = await ensureUploadTarget(
            pending.binding.sectionId,
            pending.binding.groupId,
          )
          if (!targetReady) {
            throw new Error(
              translations[locale].shell.theDestinationCouldNot,
            )
          }
          const result = await serverFileUpload(pending.file, pending.binding)
          dispatch({ assetId, ...result, type: 'adoptFileAssetUploadLifecycle' })
          if (result.status === 'ready' && result.serverFileId) {
            uploadRegistry.delete(assetId)
          }
          return
        }
        await retryServerAssetUpload(assetId)
      } catch (error) {
        dispatch({
          assetId,
          message: serverUploadFailureMessage(error),
          type: 'failFileAssetUpload',
        })
      }
    }))
  }, [
    dispatch,
    ensureUploadTarget,
    locale,
    retryServerAssetUpload,
    serverFileUpload,
    state.fileAssets,
    uploadRegistry,
  ])
  const {
    acknowledgeServerDeletion: acknowledgeVectorIndexServerDeletion,
    error: vectorIndexSyncError,
  } = useVectorIndexHistoryApi({
    apiKey: apiKey.trim() || undefined,
    dispatch,
    fileAssets: state.fileAssets,
    vectorIndexes: state.vectorIndexes,
    projectEpoch: state.projectEpoch,
    syncActive: projectSyncActive,
    workspaceId: effectiveWorkspaceId,
  })
  // Account preferences (theme/locale/contrast/bubble tone) are an ACCOUNT tier, not
  // project data: they sync on a real per-user session (cookieAuthed) + the
  // durable capability, independent of the project's server-sync opt-in, and
  // are NOT part of the project import. "Account wins on login".
  const accountSyncActive = projectPersistenceAvailable && cookieAuthed
  const { error: accountPreferencesError } = useAccountPreferences({
    apiKey: apiKey.trim() || undefined,
    applyPreferences: applyProjectPreferences,
    preferences: currentPreferences,
    syncActive: accountSyncActive,
    workspaceId: effectiveWorkspaceId,
  })
  const { importPending: projectImportPending, importToServer } =
    useProjectServerImport({
      apiKey: apiKey.trim() || undefined,
      canPersist: projectPersistenceAvailable,
      dispatch,
      state,
      workspaceId: effectiveWorkspaceId,
    })
  // Reports loaded from a project file are pushed to the durable run tier so
  // they survive reload + follow the user (the runs analogue of the project
  // import-up), gated on the same server-sync activation as the project hooks.
  const { error: runImportError } = useResearchRunImport({
    apiKey: apiKey.trim() || undefined,
    enabled: projectSyncActive,
    researchRuns: state.researchRuns,
    researchRunOrder: state.researchRunOrder,
    onImported: handleImportedRun,
    workspaceId: effectiveWorkspaceId,
  })
  // Any entity's background autosave failure surfaces on the one badge.
  const conflictingTitle = Object.values(state.agentSessions)
    .find((record) => record.titleConflict)?.titleConflict
  const serverSyncError =
    sharedResourceError ?? editorSyncError
    ?? (assetObservationStopped ? t.common.observationStopped(assetSyncError) : assetSyncError)
    ?? vectorIndexSyncError
    ?? knowledgeCollectionsApi.error
    ?? userInvalidation.error ?? accountPreferencesError ?? runImportError
    ?? (conflictingTitle ? t.sessionTitles.conflict(conflictingTitle) : null)

  // The knowledge the agent can search: offered when the server has it, and
  // always in the demo.
  const knowledgeWorkspaceVisible = isDemoMode || capabilities?.features.knowledge === true
  // Agent composer state is lifted so drafts survive view switches: the
  // text, and beside it the document with its capsules, the attachments and
  // the run setup.
  const [agentDraftQuestion, setAgentDraftQuestion] = useState('')
  const [agentComposerDraft, setAgentComposerDraft] = useState(emptyAgentComposerDraft)
  const [agentDocumentId, setAgentDocumentId] = useState<string | null>(null)
  const [draftOrigin, setDraftOrigin] = useState<{ id: string | null; title: string } | null>(null)
  const agentDraftOpen = agentDocumentId !== null || hasUnsentAgentDraft(agentDraftQuestion, agentComposerDraft)
  // The target belongs to the first edit, not to the current rail highlight.
  // A null id is a first question, distinct from an absent draft.
  if (agentDraftOpen && !draftOrigin) {
    const id = state.selectedAgentSessionId
    setDraftOrigin({ id, title: id ? state.agentSessions[id]?.title ?? '' : '' })
  } else if (!agentDraftOpen && draftOrigin) {
    setDraftOrigin(null)
  }
  const awayFromDraft = draftOrigin && draftOrigin.id !== state.selectedAgentSessionId ? draftOrigin : null
  useEffect(() => {
    agentDraftOpenRef.current = agentDraftOpen
    eventContract.draftChanged()
  }, [agentDraftOpen, eventContract])
  // Compared before any run replays: the run list waits for the discovery
  // that brings the capabilities, and the streams wait for the run list.
  useEffect(() => {
    eventContract.compare(capabilities?.event_contract_version)
  }, [capabilities, eventContract])
  // A receipt may arrive after the editor has unmounted. Only the exact
  // revision that was submitted may consume text or attachments.
  const agentDraftVersion = useRef(0)
  useLayoutEffect(() => {
    agentDraftVersion.current += 1
  }, [
    agentDraftQuestion, agentDocumentId, agentComposerDraft.doc, agentComposerDraft.checkpoint, agentComposerDraft.canvasCommentQueue,
    agentComposerDraft.reportIds, agentComposerDraft.ruleIds, agentComposerDraft.skillIds,
    agentComposerDraft.pinnedCanvasArtifactId, agentComposerDraft.inputTarget, state.projectEpoch, effectiveWorkspaceId, lastAgentSessionUser,
  ])
  const readDraftVersion = useCallback(() => agentDraftVersion.current, [])
  // Permission is local to this conversation and is never restored from disk.
  const [autonomyBySession, setAutonomyBySession] = useState<Record<string, string>>({})
  const sessionKey = state.selectedAgentSessionId ?? ''
  const setAgentAutonomy = useCallback((mode: string) => {
    setAutonomyBySession(current => ({ ...current, [sessionKey]: mode }))
  }, [sessionKey])
  const [agentTier, setAgentTier] = useState<
    import('@/features/researchRuns/types').TierId | null
  >(null)
  // Only a real pick in the menu becomes the user's last pick.
  const handleAgentTierChange = useCallback((
    tier: import('@/features/researchRuns/types').TierId | null,
  ) => {
    setAgentTier(tier)
    if (tier) setLastAgentTier(tier)
  }, [setLastAgentTier])
  // Collection chips belong to their agent session;
  // the chips of a first question move to the session it creates.
  const [agentCollectionIdsBySession, setAgentCollectionIdsBySession] = useState<
    Record<string, string[]>
  >({})
  const agentCollectionIds = useMemo(
    () => collectionIdsForSession(agentCollectionIdsBySession, state.selectedAgentSessionId),
    [agentCollectionIdsBySession, state.selectedAgentSessionId],
  )
  const setAgentCollectionIds = useCallback((collectionIds: string[]) => {
    setAgentCollectionIdsBySession((current) => withSessionCollectionIds(
      current,
      state.selectedAgentSessionId,
      collectionIds,
    ))
  }, [state.selectedAgentSessionId])
  const discardAgentDraft = useCallback(() => {
    setDraftOrigin(null)
    setAgentComposerDraft(emptyAgentComposerDraft())
    setAgentDraftQuestion('')
    setAgentDocumentId(null)
  }, [])
  // Never project another account's draft, even for one paint.
  const scope = JSON.stringify([isDemoMode, lastAgentSessionUser, effectiveWorkspaceId, state.projectEpoch])
  const [draftScope, setDraftScope] = useState(scope)
  const [canvasSaves, setCanvasSaves] = useState(createCanvasSaveRegistry)
  const unsavedCanvas = useSyncExternalStore(canvasSaves.subscribe, canvasSaves.hasDrafts)
  useEffect(() => {
    if (!unsavedCanvas) return
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault()
      event.returnValue = ''
    }
    window.addEventListener('beforeunload', warn)
    return () => window.removeEventListener('beforeunload', warn)
  }, [unsavedCanvas])
  if (scope !== draftScope) {
    setDraftScope(scope)
    setCanvasSaves(createCanvasSaveRegistry)
    discardAgentDraft()
    setAgentCollectionIdsBySession({})
    setAutonomyBySession({})
  }
  // Only a session created by submitting this first question inherits its
  // chips. Choosing an existing session is not an implicit creation.
  const bindFirstQuestion = useCallback((session: AgentSessionRecord) => {
    setDraftOrigin({ id: session.id, title: session.title })
    setAutonomyBySession(current => carryToNewSession(current, null, session.id))
    setAgentCollectionIdsBySession((current) => carryToNewSession(current, null, session.id))
    setAgentComposerDraft((draft) => ({ ...draft, knowledgeSwitch: undefined }))
  }, [])
  const agentRunAutonomy = effectiveAgentAutonomy(autonomyBySession[sessionKey], capabilities?.agent)
  const projectStateRef = useRef(state)
  projectStateRef.current = state
  const agentDemo = useMemo(
    () =>
      isDemoMode
        ? createAgentDemo(
          dispatch,
          // Where the server reads its rule catalog, the demo reads the
          // project's own agent rules — by the same ids the composer sent.
          (ruleId) => {
            const rule = agentRuleSources(
              chatRuleOptionsFromRules(projectChatRules(projectStateRef.current), 'agent'),
              { localIds: true },
            ).find((candidate) => candidate.id === ruleId)
            // A demo rule was never saved to a server: its first revision.
            return rule ? { label: rule.label, revision: rule.revision ?? 1, title: rule.title } : null
          },
        )
        : null,
    [isDemoMode],
  )
  useEffect(() => () => agentDemo?.dispose(), [agentDemo])
  const knowledgeCollections = useMemo<KnowledgeCollectionOption[]>(() => {
    if (!knowledgeWorkspaceVisible) return []
    if (!isDemoMode) return liveKnowledgeCollectionOptions
    return projectKnowledgeIndexes.map((index) => ({
      collectionId: index.id,
      id: index.id,
      title: index.title,
    }))
  }, [
    isDemoMode,
    knowledgeWorkspaceVisible,
    liveKnowledgeCollectionOptions,
    projectKnowledgeIndexes,
  ])
  // Patchable editor documents: in demo every local document works; live
  // requires the server-persisted tier (the id IS the server id there).
  const agentDocumentOptions = useMemo(
    () =>
      isDemoMode || state.serverSyncEnabled
        ? projectAgentTargetEditorDocuments(state)
          .map((document) => ({ id: document.id, title: document.title }))
        : [],
    [
      isDemoMode,
      state.editorDocumentOrder,
      state.editorDocuments,
      state.serverSyncEnabled,
    ],
  )
  // An editing target whose document vanished is not reset here: its
  // capsule stays in the agent draft, marked as no longer available, and
  // the composer holds the send until the user removes it.
  // Agent scope mentions submit SERVER collection ids (knowledge_filters).
  const agentCollectionOptions = useMemo(
    () =>
      knowledgeCollections.map((option) => ({
        id: option.collectionId,
        title: option.title,
      })),
    [knowledgeCollections],
  )
  // Seed the working selection from the account preference while the user has
  // not picked anything in this session. The preference arrives asynchronously
  // (device cache first, server row on login), so this cannot happen at boot.
  // The guard is the user's own choice: once either field is set, this stops
  // touching it — a preference must never overrule a deliberate pick.
  // Chat seeding waits until the selected thread is locally known: the list
  // hydrate carries the stored pick, so before the thread row arrives, "no
  // pick" and "not loaded yet" are indistinguishable (the agent seeding rule).
  const activeChatThread = state.ui.selectedChatThreadId
    ? state.chatThreads[state.ui.selectedChatThreadId] ?? null
    : null
  const chatSeedReady = state.ui.selectedChatThreadId === null
    || (activeChatThread !== null && !activeChatThread.modelSelection)
  const chatSelectionUntouched
    = state.ui.selectedChatModelTier === null && state.ui.selectedChatModel === null
  useEffect(() => {
    if (!chatSelectionUntouched || !chatSeedReady) return
    if (!chatModelTier) return
    dispatch({ tier: chatModelTier, type: 'seedChatModelTierFromPreference' })
  }, [chatModelTier, chatSeedReady, chatSelectionUntouched])
  // The list contains only metadata. Wait for items_json before seeding
  // the model preference to avoid overwriting a saved session choice.
  const activeAgentSession = state.ui.selectedAgentSessionId
    ? state.agentSessions[state.ui.selectedAgentSessionId] ?? null
    : null
  const agentSeedReady = activeAgentSession === null
    || (activeAgentSession.metadataHydrated === true
      && !activeAgentSession.modelSelection)
  const agentSelectionUntouched
    = state.ui.selectedAgentModelTier === null && state.ui.selectedAgentModel === null
  useEffect(() => {
    if (!agentSelectionUntouched || !agentSeedReady) return
    if (!agentModelTier) return
    dispatch({ tier: agentModelTier, type: 'seedAgentModelTierFromPreference' })
  }, [agentModelTier, agentSeedReady, agentSelectionUntouched])
  const knowledgeDataSource = useMemo<KnowledgeDataSource>(() => {
    if (isDemoMode) return createDemoKnowledgeDataSource()
    const clientOptions = { apiKey: apiKey.trim() || undefined, workspaceId: effectiveWorkspaceId }
    const fileContentAvailable = serverFilesAvailable || projectPersistenceAvailable
    return {
      canLoadFileContent: fileContentAvailable
        ? async (fileId) => {
          try {
            await fetchServerFileInfo(fileId, clientOptions)
            return true
          } catch (error) {
            if (hasHttpStatus(error, 404)) return false
            throw error
          }
        }
        : null,
      loadDocumentText: (documentId) => fetchKnowledgeDocumentText(documentId, clientOptions),
      // An original file exists whenever it was uploaded to the files server —
      // independent of the knowledge `features.files` flag — so gate this the
      // SAME way as the file-library preview (which works on the persistence
      // tier). Gating on serverFilesAvailable alone hid the "Quelle" PDF tab on
      // deployments that have persistence but not the files capability.
      loadFileContent: fileContentAvailable
        ? (fileId) => fetchServerFileContent(fileId, clientOptions)
        : null,
      search: (query, collectionIds, topK) =>
        searchKnowledge({ collectionIds, query, topK }, clientOptions),
    }
  }, [apiKey, isDemoMode, serverFilesAvailable, projectPersistenceAvailable, effectiveWorkspaceId, knowledgeRefreshToken])

  // The app shows the Agent Desk, the Editor and the pages of the frame;
  // a view outside them (a flow that still asks for Research Desk, Knowledge
  // Desk or Chat) opens the Agent Desk instead.
  useEffect(() => {
    if (!FRAME_VIEWS.has(state.ui.activeView)) {
      dispatch({ type: 'setActiveView', view: 'agent' })
    }
  }, [state.ui.activeView])

  // The account's choice leads; the project's field mirrors it for every reader of the stack.
  useEffect(() => {
    if (modelProvider && modelProvider !== state.ui.selectedStack) {
      dispatch({ stack: modelProvider, type: 'setSelectedStack' })
    }
  }, [modelProvider, state.ui.selectedStack])
  // One place keeps the chosen stack one the server serves: the seed of a fresh
  // project and a stack an installation dropped turn into the server's default.
  useEffect(() => {
    if (isDemoMode || stackDiscoveryStatus !== 'available') return
    const served = servedStack(state.ui.selectedStack, apiStackNames, defaultStackName ?? '')
    if (served === state.ui.selectedStack) return
    dispatch({ stack: served, type: 'setSelectedStack' })
    if (modelProvider) setModelProvider(served)
  }, [apiStackNames, defaultStackName, isDemoMode, modelProvider, setModelProvider, stackDiscoveryStatus, state.ui.selectedStack])
  const effectiveStackOptions = isDemoMode
    ? stackOptions
    : stackDiscoveryStatus === 'available'
      ? apiStackNames
      : []
  const displayedSelectedStack = state.ui.selectedStack
  const textImprovementStack = !isDemoMode && stackDiscoveryStatus === 'available'
    ? state.ui.selectedStack
    : undefined
  const chatModelDiscoveryStack = stackDiscoveryStatus === 'available'
    ? state.ui.selectedStack
    : defaultStackName
  // The models of the chosen stack, from their one source: the stack list of
  // /v1/stacks (the demo: its seeded stack).
  const chosenStackModels = useMemo(
    () => (isDemoMode
      ? seedDemoStack().models
      : apiStacks.find((stack) => stack.name === chatModelDiscoveryStack)?.models),
    [apiStacks, chatModelDiscoveryStack, isDemoMode],
  )
  const chatModelOptionsState = useMemo(
    () => resolveChatModelOptions(chosenStackModels?.chat_model_options),
    [chosenStackModels],
  )
  const chatModelOptions = chatModelOptionsState.options
  const chatModelCatalog = useMemo(
    () => chosenStackModels?.models_catalog ?? [],
    [chosenStackModels],
  )
  const defaultChatModel = useMemo(
    () => directChatModelResolution(chosenStackModels?.node_models),
    [chosenStackModels],
  )
  // The settings and the administration are windows over the app; a request
  // opens one. Administration is the instance role's, or the demo's.
  const [settingsRequest, setSettingsRequest] = useState<SettingsRequest | null>(null)
  const instanceAdmin = isAdminRole(authSession.user?.role) || isDemoMode
  // Feed the cookie session's authenticated state back to the run-list hook
  // (declared above) so an in-app local login re-hydrates prior runs.
  useEffect(() => {
    setCookieAuthed(isCookieMode && authSession.status === 'authenticated')
  }, [isCookieMode, authSession.status])
  // Server-first persistence for an authenticated (cookie-session) user: derive
  // serverSyncEnabled from the live session + durable capability instead of the
  // manual import button, so the project auto-hydrates on every boot/reload and
  // auto-saves with no opt-in. Drives the flag both ways: a login enables sync
  // (the empty boot state then hydrates from the server), a logout disables it
  // (the hooks reset to empty so the prior user's data is not shown). persistLocal
  // is false: the flag is session-derived, never written to the local manifest or
  // marked dirty. ONLY the cookie tier (local/oidc = a real per-user
  // identity); the apikey / local-first / demo tiers keep the manual opt-in
  // (this effect no-ops outside cookie mode), so their behaviour is unchanged.
  useEffect(() => {
    if (!isCookieMode) return
    const shouldSync = projectPersistenceAvailable && cookieAuthed
    if (state.serverSyncEnabled !== shouldSync) {
      dispatch({ enabled: shouldSync, persistLocal: false, type: 'setServerSyncEnabled' })
    }
  }, [isCookieMode, projectPersistenceAvailable, cookieAuthed, state.serverSyncEnabled])
  // No lock flash while the very first session probe is in flight; the
  // gateway mode locks only once the state of its session start is known.
  const isAuthLocked =
    !isDemoMode
    && !authUnlocked
    && (!isCookieMode || authSession.status !== 'unknown')
    && (!isGateway || gatewaySessionState !== null)
  const canImproveText = !isDemoMode && authUnlocked
  // Sharing exists on the oidc surface with a live session; the capability
  // flag keeps none/apikey deployments byte-identical. Demo mode simulates it
  // from seeded data so the feature is visible offline (like the quota meter).
  const sharingEnabled = isSharingEnabled({
    authMode,
    capabilities,
    isDemo: isDemoMode,
    sessionStatus: authSession.status,
  })
  // Resolved once here so the settings panel and the nav badge share one
  // source of truth (and one fetch); `null` when sharing is off hides the
  // settings section entirely.
  const sharingInbox = useSharingInbox({
    demo: isDemoMode,
    enabled: sharingEnabled,
    onResourcesChanged: requestResourceRefresh,
    refreshToken: sharingListRefreshToken,
  })
  // "Open" retains the entity id until its authoritative list has hydrated;
  // each workspace then consumes the same one-shot target when it can focus it.
  const openSharedResource = useCallback((share: InboxShare) => {
    setSharedResourceError(null)
    setSharedOpenTarget({
      resource_id: share.resource_id,
      resource_type: share.resource_type,
    })
    requestResourceRefresh()
    setSettingsRequest(null)
    openPlace({ place: placeOfShare(share.resource_type) })
  }, [openPlace, requestResourceRefresh])
  // The quota meter follows the same cookie-session + capability gate;
  // demo mode shows seeded figures so the feature is visible offline.
  const quotaMeterEnabled =
    isDemoMode
    || (capabilities?.features.quota === true
      && isCookieMode
      && authSession.status === 'authenticated')
  const [shareTarget, setShareTarget] = useState<
    {
      collaborationGeneration?: number
      document?: EditorDocumentRecord
      documentDetails?: EditorDocumentDetailsSummary
      /** Why the dialog opened — decides its landing tab and whether the
       * recipient search takes focus. Only editor documents set it. */
      intent?: 'details' | 'share'
      returnFocusTarget?: HTMLElement
      resourceId: string
      resourceType: string
      title: string
    } | null
  >(null)
  const handleShareEditorDocument = useCallback((
    document: EditorDocumentRecord,
    documentDetails: EditorDocumentDetailsSummary,
    intent: 'details' | 'share' = 'share',
    returnFocusTarget?: HTMLElement | null,
  ) => {
    setShareTarget({
      document,
      documentDetails,
      intent,
      ...(returnFocusTarget ? { returnFocusTarget } : {}),
      resourceId: document.id,
      resourceType: 'editor_document',
      title: document.title,
      ...(document.collaboration
        ? { collaborationGeneration: document.collaboration.generation }
        : {}),
    })
  }, [])
  const incomingShareTarget = useMemo(() => {
    const document = shareTarget?.document
    if (!document || document.access?.mode !== 'shared') return null
    return sharingInbox.state.accepted.find((share) => (
      share.resource_type === 'editor_document'
      && share.resource_id === document.id
    )) ?? null
  }, [shareTarget?.document, sharingInbox.state.accepted])
  // Prompt templates persist server-side whenever the capability is
  // live and the caller is unlocked (works in apikey/none too);
  // demo mode stays browser-local.
  const templatesEnabled =
    !isDemoMode
    && capabilities?.features.prompt_templates === true
    && authUnlocked
  const templateSync = useTemplateSync({
    clientOptions: contentClientOptions,
    dispatch,
    enabled: templatesEnabled,
    localRules: chatRules,
    refreshToken: templatesRefreshToken,
  })

  function reportProjectActionError(error: unknown) {
    logProjectActionError(error)
    if (error instanceof DOMException && error.name === 'AbortError') {
      // Cancelling the directory dialog is a user decision, not a failure, but
      // it still ends the action. Saying nothing leaves the user believing a
      // backup was written.
      setProjectActionError(t.topbar.projectActionCancelled)
      return
    }
    setProjectActionError(`${t.topbar.projectActionFailed}: ${messageFromError(error)}`)
  }

  async function handleImportProjectToServer() {
    // The import is the one user-facing chat-sync action that runs BEFORE
    // the project is server-synced, so the "Synced" badge (which carries
    // sync errors) is not yet mounted to show a failure. Surface it through
    // the same red banner as the other project actions (No Silent Fallbacks).
    setProjectActionError(null)
    try {
      await importToServer()
    } catch (error) {
      reportProjectActionError(error)
    }
  }

  async function handleLoadProject() {
    setProjectActionError(null)
    try {
      const loadedState = await loadProject({ onWorkStart: () => setProjectAction('load') })
      const nextState = prepareProjectFileImport(
        loadedState,
        effectiveWorkspaceId,
        accountSyncActive,
      )
      // Account preferences (theme/locale/contrast/bubble tone) are an account tier, not
      // project data: while a real per-user session drives them, a loaded
      // project file must NOT bleed its embedded prefs into the live theme
      // (which the account autosave would then PUT, clobbering the account
      // from an unrelated file). Project-embedded prefs apply only offline /
      // when there is no account sync (the local-first case). A file without
      // last picks keeps the current ones.
      if (!accountSyncActive) {
        applyProjectPreferences(
          preferencesWithLastChoicesKept(nextState.preferences, currentPreferences),
        )
      }
      dispatch({ state: nextState, type: 'hydrateProject' })
    } catch (error) {
      reportProjectActionError(error)
    } finally {
      setProjectAction(null)
    }
  }

  async function handleExportProject() {
    setProjectActionError(null)
    try {
      setProjectAction('export')
      const prepared = await prepareCollaborationProjectExport(
        projectStateWithPreferences(state, currentPreferences),
        contentClientOptions,
        activeCollaborationControllerRef.current,
      )
      if (prepared.staleDocuments.length > 0 && !confirmStaleCollaborationExport(
        prepared.staleDocuments,
        locale,
      )) {
        setProjectActionError(t.topbar.projectActionCancelled)
        return
      }
      const result = await exportProject(
        prepared.state,
        { onWorkStart: () => setProjectAction('export') },
      )
      dispatch({
        connection: result.connection,
        preferences: currentPreferences,
        savedAt: result.savedAt,
        type: 'markProjectSaved',
      })
    } catch (error) {
      reportProjectActionError(error)
    } finally {
      setProjectAction(null)
    }
  }

  async function handleSaveProject() {
    setProjectActionError(null)
    try {
      setProjectAction('save')
      const prepared = await prepareCollaborationProjectExport(
        projectStateWithPreferences(state, currentPreferences),
        contentClientOptions,
        activeCollaborationControllerRef.current,
      )
      if (prepared.staleDocuments.length > 0 && !confirmStaleCollaborationExport(
        prepared.staleDocuments,
        locale,
      )) {
        setProjectActionError(t.topbar.projectActionCancelled)
        return
      }
      const result = await saveProject(
        prepared.state,
        { onWorkStart: () => setProjectAction('save') },
      )
      dispatch({
        connection: result.connection,
        preferences: currentPreferences,
        savedAt: result.savedAt,
        type: 'markProjectSaved',
      })
    } catch (error) {
      reportProjectActionError(error)
    } finally {
      setProjectAction(null)
    }
  }

  async function handleAuthUnlock(token: string) {
    const trimmedToken = token.trim()
    if (!trimmedToken) {
      setAuthLockError(t.authLock.tokenRequired)
      return
    }

    setIsAuthSubmitting(true)
    setAuthLockError(null)
    try {
      await listResearchRuns({ apiKey: trimmedToken, workspaceId: state.workspaceId })
      setApiKey(trimmedToken)
      setApiKeyDraft(trimmedToken)
    } catch (error) {
      setAuthLockError(hasHttpStatus(error, 401) || hasHttpStatus(error, 403)
        ? t.authLock.tokenRejected
        : t.authLock.tokenCheckFailed)
    } finally {
      setIsAuthSubmitting(false)
    }
  }

  function handleSettingsApiKeyChange(nextApiKey: string) {
    setApiKeyDraft(nextApiKey)
    setApiKey(nextApiKey.trim())
    setAuthLockError(null)
  }

  async function handleCredentialLogin() {
    const identifier = authIdentifier.trim()
    if (!identifier || !authPassword) {
      setAuthLockError(t.authLock.credentialRequired)
      return
    }
    setIsAuthSubmitting(true)
    setAuthLockError(null)
    try {
      const credentials = { identifier, password: authPassword }
      await loginLocal(credentials)
      setAuthPassword('')
      // A document reload is the only account-switch boundary that also
      // discards every reducer, draft, cache, and live stream.
      reloadApplication()
    } catch (error) {
      setAuthLockError(
        hasHttpStatus(error, 429)
          ? t.authLock.credentialRateLimited
          : hasHttpStatus(error, 401) || hasHttpStatus(error, 403)
            ? t.authLock.credentialRejected
            : t.authLock.credentialCheckFailed,
      )
    } finally {
      setIsAuthSubmitting(false)
    }
  }

  function applyProjectPreferences(preferences: ProjectPreferences) {
    setAgentMemoryEnabled(preferences.agentMemoryEnabled)
    setAgentModelTier(preferences.agentModelTier)
    setChatModelTier(preferences.chatModelTier)
    setContrastMode(preferences.contrastMode)
    setLastAgentTier(preferences.lastAgentTier)
    setLastResearchProfile(preferences.lastResearchProfile)
    setLocale(preferences.locale)
    setModelProvider(preferences.modelProvider)
    setTheme(preferences.theme)
    setThemePreset(preferences.themePreset)
    setUserBubbleTone(preferences.userBubbleTone)
  }

  /** Deletes a research of its own; resolves to why it is not gone yet, or to
   * null once it is (or nothing could be done here). */
  async function handleDeleteJob(runId: string): Promise<string | null> {
    const run = state.researchRuns[runId]
    if (!run) return null
    // API and imported runs are durable on the server; deleting them locally
    // alone lets a reload re-hydrate them from the store (the "deleted report
    // comes back" bug). Mock/demo runs and the no-server case have no durable
    // record, so they delete locally only. The server delete must succeed
    // BEFORE the local removal — except a 404, which deleteRun treats as
    // already-gone, so it resolves and the local removal proceeds.
    const serverBacked = !isDemoMode
      && (run.source === 'api' || run.source === 'imported')
      && discoveryReady
      && authUnlocked
    if (!serverBacked) {
      dispatch({ jobId: runId, type: 'deleteJob' })
      return null
    }
    try {
      // cancelIfActive: deleting an active run cancels it first and waits
      // (bounded) for the terminal transition before deleting.
      await deleteRun(runId, { cancelIfActive: true })
      dispatch({ jobId: runId, type: 'deleteJob' })
      return null
    } catch (error) {
      // The cancel is accepted but the worker has not stopped within the
      // bounded wait: the run stays, and the page says why the delete has
      // to be tried again.
      if (error instanceof RunStillCancellingError) return t.deepResearch.deletePendingCancel
      // Other real failures are surfaced via runError -> the apiError
      // banner; keep the run in the list so it stays visible.
      return null
    }
  }

  // The search: a window over the app for everything one looks for or does.
  // The lens of the corner and its key open it; the lock screen closes it,
  // as what was typed would be gone by then anyway. What it finds is gathered
  // only while it is open. Each action is a handle the app has already.
  const [searchRequest, setSearchRequest] = useState<{ returnFocusTo: HTMLElement | null } | null>(null)
  if (isAuthLocked && searchRequest !== null) setSearchRequest(null)
  const searchOpen = searchRequest !== null
  // Where the focus comes back to from the search, and from a window the
  // search opens: the lens, or where it was when the key was pressed.
  const searchReturn = searchRequest?.returnFocusTo ?? null
  const searchKey = useMemo(() => searchShortcut(t.search.ctrl), [t])
  const settingsKey = useMemo(() => settingsShortcut(t.search.ctrl), [t])
  const frameControls = useRef<FrameControls>(null)
  const uploadInputRef = useRef<HTMLInputElement>(null)
  // A window the search opens gives the focus back to where the search's
  // own focus goes back to: its window would find only the search's field,
  // which is gone by then.
  const openWindowAt = (window: SettingsWindowKind, section: SettingsSectionId | null) => {
    setSettingsRequest({ returnFocusTo: searchReturn, section, window })
  }
  // A key opens its window as the lens and the account menu do: the drawer
  // and a sidebar over the view make way first.
  const focusForWindow = () => {
    const back = frameControls.current?.makeWayForWindow() ?? null
    const active = document.activeElement
    return back ?? (active instanceof HTMLElement && active !== document.body ? active : null)
  }
  useAppShortcuts({
    enabled: !isAuthLocked,
    onSettings: () => setSettingsRequest({ returnFocusTo: focusForWindow(), section: null, window: 'settings' }),
    onToggleSearch: () => setSearchRequest(searchRequest ? null : { returnFocusTo: focusForWindow() }),
    searchOpen,
  })
  const searchActionList = useMemo(() => (searchOpen
    ? searchActions({
      admin: instanceAdmin ? () => openWindowAt('admin', null) : undefined,
      appearance: { now: theme, set: setTheme },
      createIndex: knowledgeUnavailableReason ? undefined : () => openPlace({ place: 'database', request: { kind: 'create-index' } }),
      language: { now: locale, set: setLocale },
      newDocument: () => frameControls.current?.runNew('editor'),
      // A new research starts as the place "Deep Research" starts one.
      newResearch: () => openPlace({ place: 'agent', session: null, start: 'research' }),
      newSession: () => {
        setStartMode('conversation')
        frameControls.current?.runNew('agent')
      },
      newTemplate: {
        kinds: TEMPLATE_KINDS.filter((kind) => kind.id !== 'skill' || skillsEnabled).map((kind) => kind.id),
        open: (type) => openPlace({ place: 'prompt-library', request: { kind: 'new-template', type } }),
      },
      openPlace: (view) => openPlace({ place: view }),
      settings: { keys: settingsKey, open: () => openWindowAt('settings', null) },
      toggleSidebar: () => frameControls.current?.toggleSidebar(),
      // The chooser opens from the press that chose the action; the files go
      // to the resources as from their own button (FileLibraryWorkspace.tsx).
      upload: () => uploadInputRef.current?.click(),
    }, t)
    : []
  // The handles read the newest state when they run; the list follows what
  // it shows, and where the focus comes back to.
  ), [instanceAdmin, knowledgeUnavailableReason, locale, searchOpen, searchReturn, settingsKey, skillsEnabled, t, theme])
  const searchGroups: SearchGroup[] = useMemo(() => {
    if (!searchOpen) return []
    const now = Date.now()
    // The sections the windows list, from the same answers of the shell.
    const availability = sectionAvailability({
      authenticated: authSession.status === 'authenticated',
      instanceAdmin,
      isDemoMode,
      patAvailable: authConfig?.pat_available,
      quota: { demo: isDemoMode, enabled: Boolean(quotaMeterEnabled) },
      sharing: sharingEnabled ? sharingInbox : null,
    })
    const sectionsIn = (window: SettingsWindowKind) => sectionsOf(window, availability).map((section) => ({
      // The name the window lists it under, so that „Konto“ finds it.
      group: SETTINGS_GROUPS.find((group) => group.id === section.group)?.label(t),
      icon: section.icon,
      id: `${window}:${section.id}`,
      label: section.label(t),
      open: () => openWindowAt(window, section.id),
      window: window === 'admin' ? t.search.adminWindow : t.search.settingsWindow,
    }))
    const templates = templateItems(
      projectChatRules(state),
      skillsEnabled ? skillsApi.skills : [],
      { ceiling: reportComposedCharsMax(capabilities?.agent?.report_requirement), localIds: isDemoMode },
    )
    return [
      { id: 'actions', items: actionItems(searchActionList), label: t.search.actions },
      {
        id: 'sessions',
        items: sessionItems({
          locale,
          now,
          onOpen: (sessionId) => openPlace({ place: 'agent', session: sessionId }),
          order: state.agentSessionOrder,
          runs: state.agentRuns,
          sessions: state.agentSessions,
        }),
        label: t.search.sessions,
      },
      {
        id: 'research',
        items: researchItems({
          entries: researchLibraryEntries(
            { runs: state.agentRuns, sessionOrder: state.agentSessionOrder, sessions: state.agentSessions },
            { order: state.researchRunOrder, runs: state.researchRuns },
            now,
            isDemoMode || runsHydrated,
          ),
          locale,
          now,
          onOpen: (researchId) => openPlace({ place: 'deep-research', research: researchId }),
          running: t.search.running,
          t,
        }),
        label: t.search.research,
      },
      {
        id: 'documents',
        items: documentItems({
          documents: editorListDocuments,
          folders: state.editorFolders,
          // Opening a document opens the Editor by itself (the reducer).
          onOpen: (documentId) => dispatch({ documentId, type: 'openEditorDocument' }),
        }),
        label: t.search.documents,
      },
      {
        id: 'files',
        items: fileItems({
          assets: projectFileAssets(state),
          onOpen: (id) => openPlace({ place: 'database', request: { id, kind: 'file' } }),
          sections: state.fileLibrarySections,
        }),
        label: t.search.files,
      },
      {
        id: 'knowledge',
        // What the knowledge shows as cards: its indexes and the collections
        // of the server beside them.
        items: [
          ...indexItems({
            files: (count) => countLabel(count, t.resources.filesOne, t.resources.files),
            indexes: projectKnowledgeIndexes,
            onOpen: (id) => openPlace({ place: 'database', request: { id, kind: 'index' } }),
          }),
          ...collectionItems({
            collections: knowledgeCollectionsApi.collections,
            documents: (count) => countLabel(count, t.resources.docsOne, t.resources.docs),
            indexes: projectKnowledgeIndexes,
            onOpen: (id) => openPlace({ place: 'database', request: { id, kind: 'server-collection' } }),
          }),
        ],
        label: t.search.knowledge,
      },
      {
        id: 'templates',
        items: templateSearchItems({ items: templates, onOpen: (key) => openPlace({ place: 'prompt-library', request: { key, kind: 'template' } }) }),
        label: t.search.templates,
      },
      {
        id: 'settings',
        items: settingsItems({ sections: [...sectionsIn('settings'), ...(instanceAdmin ? sectionsIn('admin') : [])] }),
        label: t.search.settings,
      },
    ]
    // The groups follow what they show; the handles they call are the
    // shell's own and read the newest state when they run.
  }, [
    authConfig?.pat_available,
    authSession.status,
    capabilities,
    editorListDocuments,
    instanceAdmin,
    isDemoMode,
    knowledgeCollectionsApi.collections,
    locale,
    projectKnowledgeIndexes,
    quotaMeterEnabled,
    runsHydrated,
    searchActionList,
    searchOpen,
    searchReturn,
    sharingEnabled,
    sharingInbox,
    skillsApi.skills,
    skillsEnabled,
    state,
    t,
  ])
  // Before anything is typed: what was worked on last, and the actions one
  // reaches for most.
  const searchResting: SearchGroup[] = useMemo(() => [
    {
      id: 'recent',
      items: recentItems(searchGroups.filter((group) => RECENT_GROUPS.has(group.id)), RECENT_ROWS),
      label: t.search.recent,
    },
    { id: 'actions', items: actionItems(searchActionList.filter((action) => action.suggested)), label: t.search.actions },
  ], [searchActionList, searchGroups, t])
  const chooseFromSearch = (item: SearchItem) => {
    setSearchRequest(null)
    item.run()
    if (item.focus !== 'own') focusWhatOpened()
  }

  return (
    <QuotaMeterProvider demo={isDemoMode} enabled={Boolean(quotaMeterEnabled)}>
    <main
      className="flex h-svh flex-col overflow-hidden bg-canvas text-foreground"
      // While the lock screen covers the app, the shell behind it must be
      // unreachable for keyboard and assistive technology — not merely
      // invisible. `inert` is the native, single-source way to do that;
      // a JS focus trap would still leave the shell in the a11y tree.
      inert={isAuthLocked}
    >
      <EditorListBridgeContext.Provider value={editorListBridge}>
      <AppFrame
        account={{
          authMode,
          canPersistProject: projectPersistenceAvailable,
          dirty: state.dirty,
          importPending: projectImportPending,
          isDemo: isDemoMode,
          isProjectActionPending: projectAction !== null,
          onExportProject: () => void handleExportProject(),
          onImportProjectToServer: () => void handleImportProjectToServer(),
          onLoadProject: () => void handleLoadProject(),
          onLogin: ssoLogin,
          onLogout: (returnFocusTo) => void handleLogout(returnFocusTo),
          onOpenAdmin: instanceAdmin
            ? (returnFocusTo) => setSettingsRequest({ returnFocusTo, section: null, window: 'admin' })
            : undefined,
          // The count on the entry stands for waiting invitations: the
          // settings then open where they are. The key and the search show
          // no count and open the settings at their start.
          onOpenSettings: (returnFocusTo, section) => setSettingsRequest({
            returnFocusTo,
            section: section ?? (sharingEnabled && sharingInbox.pendingCount > 0 ? 'sharing' : null),
            window: 'settings',
          }),
          onSaveProject: () => void handleSaveProject(),
          pendingShares: sharingInbox.pendingCount,
          projectConnection: state.connection,
          serverSyncEnabled: state.serverSyncEnabled,
          session: authSession,
        }}
        activity={resourcesActivity}
        activeView={state.ui.activeView}
        isDesktop={isDesktop}
        lists={{
          agent: (leave) => (
            <AgentSessionList
              dispatch={dispatch}
              onChoose={() => {
                leave()
                if (state.ui.activeView !== 'agent') {
                  dispatch({ type: 'setActiveView', view: 'agent' })
                }
              }}
              sessionsKnown={agentSessionSync.settled}
              state={state}
              sync={agentSessionSync}
            />
          ),
          editor: (leave) => (
            <EditorFileTree
              // A document is open only in the Editor; on a page of the
              // library the file area marks none.
              activeDocumentId={state.ui.activeView === 'editor' ? selectedEditorDocument(state)?.id ?? null : null}
              copy={editorCopy[locale]}
              dispatch={dispatch}
              documents={editorListDocuments}
              folders={editorListFolders}
              // Opening or creating a document opens the Editor by itself
              // (the reducer); the shell only closes the drawer.
              onChoose={leave}
              onDocumentDetails={editorListOpen ? (document) => editorDetailsRef.current?.(document) : undefined}
              onPrefetchDocument={prefetchDocumentBody
                ? (documentId) => {
                    void prefetchDocumentBody(documentId)
                  }
                : undefined}
              pinnedDocumentIds={state.ui.pinnedExplorer.editorDocumentIds}
              reportOptions={reportOptions}
              runningDocumentId={editorRunningDocumentId}
              sortMode={state.ui.explorerSort.editor}
            />
          ),
        }}
        notice={(
          <>
            {projectActionError
              ? <ActionErrorBand message={projectActionError} onDismiss={() => setProjectActionError(null)} />
              : null}
            <SyncErrorBand error={state.serverSyncEnabled ? serverSyncError : null} />
          </>
        )}
        controls={frameControls}
        onSearch={(returnFocusTo) => setSearchRequest({ returnFocusTo })}
        onViewChange={(view) => {
          dispatch({ type: 'setActiveView', view })
        }}
        searchShortcut={searchKey}
        research={{
          items: researchActivity,
          onOpen: (id) => openPlace({ place: 'deep-research', research: id }),
        }}
      >
          {/* The deferred key keeps workspace lifecycle boundaries explicit.
              Cached desks swap without mount motion; only genuinely cold,
              bounded regions may use StructuralLoadBoundary. */}
          <div
            className="flex h-full min-h-0 w-full min-w-0 flex-col"
            key={deferredActiveView}
            data-workspace-view={deferredActiveView}
          >
          {deferredActiveView === 'editor' ? (
            <FrameSurfaceContext.Provider value="editor">
              <EditorWorkspace
                apiKey={apiKey.trim() || undefined}
                assetBodyLoadStates={assetBodyLoadStates}
                capabilities={capabilities}
                conflictCopies={editorConflictCopies}
                chatModelOptions={chatModelOptions}
                chatModelOptionsStatus={chatModelOptionsState.status}
                chatModelCatalog={chatModelCatalog}
                defaultChatModel={defaultChatModel}
                dispatch={dispatch}
                documentBodyHydration={selectedDocumentBodyHydration}
                ensureAssetBodiesLoaded={ensureAssetBodiesLoaded}
                ensureUploadTarget={projectPersistenceAvailable ? ensureUploadTarget : undefined}
                onCollaborationControllerChange={handleCollaborationControllerChange}
                onFlushDocumentForShare={projectSyncActive ? flushDocumentForShare : undefined}
                onMergeServerDocument={mergeServerDocument}
                onRecoveryCaptureProviderChange={setEditorRecoveryCaptureProvider}
                onShareDocument={sharingEnabled ? handleShareEditorDocument : undefined}
                onServerDocumentObserved={registerOpenedServerDocument}
                prefetchDocumentBody={prefetchDocumentBody}
                reportOptions={reportOptions}
                selectedModelTier={state.ui.selectedChatModelTier}
                serverFileUpload={serverFileUpload}
                uploadLimitBytes={capabilities?.files?.max_file_bytes}
                serverParserAvailable={serverParserAvailable}
                onRetryAttachment={retryAttachmentUpload}
                state={state}
                textImprovement={{
                  apiKey: apiKey.trim() || undefined,
                  enabled: canImproveText,
                  selectedStack: textImprovementStack,
                  workspaceId: effectiveWorkspaceId,
                }}
                workspaceId={effectiveWorkspaceId}
                uploadRegistry={uploadRegistry}
              />
            </FrameSurfaceContext.Provider>
          ) : deferredActiveView === 'agent' ? (
            <FrameSurfaceContext.Provider value="agent">
              <AgentWorkspace
                apiKey={apiKey.trim() || undefined}
                cancelRun={cancelRun}
                submitError={runError}
                pollingRunIds={pollingRunIds}
                runsHydrated={runsHydrated}
                canvasPanelSize={state.ui.panelLayout.agentCanvas}
                capabilities={capabilities}
                collections={agentCollectionOptions}
                dispatch={dispatch}
                knowledgeDataSource={knowledgeDataSource}
                documents={agentDocumentOptions}
                key={draftScope}
                saveRegistry={canvasSaves}
                readDraftVersion={readDraftVersion}
                awayFromDraft={awayFromDraft}
                onDiscardDraft={discardAgentDraft}
                onFirstQuestionBound={bindFirstQuestion}
                composerDraft={agentComposerDraft}
                onComposerDraftChange={setAgentComposerDraft}
                draftQuestion={agentDraftQuestion}
                memoryEnabled={agentMemoryEnabled}
                skillsApi={skillsEnabled ? skillsApi : null}
                onAutonomyChange={setAgentAutonomy}
                defaultAgentModel={chosenStackModels?.node_models?.agent_kernel?.model}
                modelCatalog={chatModelCatalog}
                modelOptions={chatModelOptions}
                modelOptionsStatus={chatModelOptionsState.status}
                defaultChatModel={defaultChatModel}
                onCanvasPanelSizeChange={(size) =>
                  dispatch({ key: 'agentCanvas', size, type: 'setPanelLayoutSize' })}
                onDraftQuestionChange={setAgentDraftQuestion}
                onEditorDocumentsChanged={requestResourceRefresh}
                onSelectedCollectionIdsChange={setAgentCollectionIds}
                onSelectedDocumentIdChange={setAgentDocumentId}
                selectedAutonomy={agentRunAutonomy}
                selectedTier={agentTier}
                lastTier={lastAgentTier}
                onTierChange={handleAgentTierChange}
                selectedCollectionIds={agentCollectionIds}
                selectedDocumentId={agentDocumentId}
                serverEnabled={!isDemoMode}
                tabSends={tabSends}
                inputUser={lastAgentSessionUser}
                inputRefresh={scopedRefreshToken(['agent_inputs']) + inputRevision}
                refreshRuns={refreshFollowups}
                sessionSync={agentSessionSync}
                chosenStack={stackDiscoveryStatus === 'available' ? state.ui.selectedStack : undefined}
                demo={agentDemo}
                state={state}
                submitRun={(request) => submitRun(request)}
                workspaceId={effectiveWorkspaceId}
              />
            </FrameSurfaceContext.Provider>
          ) : deferredActiveView === 'prompt-library' ? (
            <PromptLibraryWorkspace
              agentRuleCharLimit={reportComposedCharsMax(capabilities?.agent?.report_requirement)}
              dispatch={dispatch}
              isDemoMode={isDemoMode}
              onRequestedResourceHandled={() => setSharedOpenTarget(null)}
              requestedResource={sharedOpenTarget?.resource_type === 'prompt_template'
                || sharedOpenTarget?.resource_type === 'skill_template'
                ? {
                  resourceId: sharedOpenTarget.resource_id,
                  resourceType: sharedOpenTarget.resource_type,
                }
                : null}
              skillsApi={skillsEnabled ? skillsApi : null}
              sharing={sharingEnabled
                ? {
                  onShareRule: (rule) => {
                    if (!rule.serverTemplateId) return
                    setShareTarget({
                      resourceId: rule.serverTemplateId,
                      resourceType: 'prompt_template',
                      title: rule.title,
                    })
                  },
                  onShareSkill: (skill) => {
                    if (skill.access.mode !== 'owner') return
                    setShareTarget({
                      resourceId: skill.id,
                      resourceType: 'skill_template',
                      title: skill.title,
                    })
                  },
                }
                : null}
              state={state}
              templateSync={templateSync}
              textImprovement={{
                apiKey: apiKey.trim() || undefined,
                enabled: canImproveText,
                selectedStack: textImprovementStack,
                workspaceId: effectiveWorkspaceId,
              }}
            />
          ) : deferredActiveView === 'deep-research' ? (
            <DeepResearchWorkspace
              key={draftScope}
              agent={{
                active: state.ui.activeView === 'deep-research',
                readDraftVersion,
                canStart: isDemoMode || (capabilities?.agent?.tiers
                  ? !!researchTiers(capabilities.agent.tiers)?.length
                  : undefined),
                saveRegistry: canvasSaves,
                apiKey: apiKey.trim() || undefined,
                demo: isDemoMode,
                demoActions: agentDemo,
                dispatch,
                draftQuestion: agentDraftQuestion,
                hasDraft: agentDraftOpen,
                // Stopped as the Agent Desk stops a run: the demo's twin, or
                // the server for a run one may change.
                onCancelRun: (runId) => {
                  if (agentDemo) {
                    agentDemo.cancel(runId)
                    return
                  }
                  void cancelRun(runId).catch((error: unknown) => {
                    console.error('Inqtrix: a research could not be stopped.', error)
                  })
                },
                // "Erneut starten": the question alone in the input of a new session.
                onRestart: (question) => {
                  discardAgentDraft()
                  setDraftOrigin({ id: null, title: '' })
                  setAgentDraftQuestion(question)
                },
                onDeleteSession: (sessionId) => {
                  void agentSessionSync.deleteSession(sessionId)
                },
                onEditorDocumentsChanged: requestResourceRefresh,
                onReplayRuns: replayRunHistory,
                runs: state.agentRuns,
                sessionArtifacts: state.agentSessionArtifacts,
                sessionOrder: state.agentSessionOrder,
                sessions: state.agentSessions,
                workspaceId: effectiveWorkspaceId,
              }}
              // "Dazu fragen": a new session of the Agent Desk with the report attached.
              onAsk={(runId) => {
                discardAgentDraft()
                setAgentComposerDraft({ ...emptyAgentComposerDraft(), reportIds: [runId] })
                dispatch({ sessionId: null, type: 'selectAgentSession' })
                dispatch({ type: 'setActiveView', view: 'agent' })
              }}
              onDelete={handleDeleteJob}
              onOffer={handleSetReportAutocomplete}
              onRetryResult={(runId) => void retryRunResult(runId)}
              onShare={sharingEnabled
                ? (runId, title) => setShareTarget({ resourceId: runId, resourceType: 'run', title })
                : undefined}
              researchRunOrder={state.researchRunOrder}
              researchRuns={state.researchRuns}
              runsReady={isDemoMode || runsHydrated}
            />
          ) : deferredActiveView === 'database' ? (
            <FileLibraryWorkspace
              assetDeletionApiOptions={projectSyncActive ? fileApiOptions : null}
              deletionRefreshToken={deletionOperationsRefreshToken}
              deletionScopeKey={[
                effectiveWorkspaceId,
                state.projectEpoch,
                fileApiOptions?.baseUrl ?? '',
                authSession.user?.id ?? authMode,
              ].join('\u001f')}
              dispatch={dispatch}
              embedModels={embedCatalog}
              ensureAssetBodiesLoaded={ensureAssetBodiesLoaded}
              ensureUploadTarget={projectPersistenceAvailable ? ensureUploadTarget : undefined}
              fileApiOptions={fileApiOptions}
              knowledgeSync={knowledgeSyncOptions}
              knowledgeUnavailableReason={knowledgeUnavailableReason}
              onRefreshServerCollections={knowledgeCollectionsApi.refresh}
              onVectorIndexServerDeleted={acknowledgeVectorIndexServerDeletion}
              onShareServerCollection={sharingEnabled
                ? (collection) => {
                  if (collection.access.mode !== 'owner') return
                  setShareTarget({
                    resourceId: collection.id,
                    resourceType: 'knowledge_collection',
                    title: collection.name,
                  })
                }
                : undefined}
              serverCollections={knowledgeCollectionsApi.collections}
              serverCollectionsLoaded={knowledgeCollectionsApi.loaded}
              serverCollectionsRefreshToken={knowledgeRefreshToken}
              contextualRetrievalEnabled={
                isDemoMode || !capabilities
                  ? null
                  : capabilities.features.contextual_retrieval
              }
              serverFeatureLabels={serverFeatureLabels}
              serverFileUpload={serverFileUpload}
              uploadLimitBytes={capabilities?.files?.max_file_bytes}
              serverParserAvailable={serverParserAvailable}
              retryServerUpload={retryServerAssetUpload}
              uploadRegistry={uploadRegistry}
              state={state}
            />
          ) : null}
          </div>
      </AppFrame>
      </EditorListBridgeContext.Provider>
      {/* The settings and the administration lie over the app as windows;
          behind the lock screen they are closed like everything else. */}
      <SettingsWindow
        apiCapabilities={capabilities}
        apiError={apiError}
        apiHealth={health}
        stackModels={chosenStackModels}
        apiKey={apiKeyDraft}
        authMode={authMode}
        authSession={authSession}
        instanceAdmin={instanceAdmin}
        patAvailable={authConfig?.pat_available}
        onSsoLogin={ssoLogin}
        onSsoLogout={() => void handleLogout()}
        logoutError={logoutError}
        isDemoMode={isDemoMode}
        onApiKeyChange={handleSettingsApiKeyChange}
        onClose={() => setSettingsRequest(null)}
        onDemoModeChange={(enabled) => {
          // The demo's runs are reduced in this dispatch, and the reducer
          // reads which tool rows it hides from the descriptors.
          if (enabled) registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS)
          dispatch({ enabled, type: 'setDemoMode' })
        }}
        onStackChange={(stack) => {
          setModelProvider(stack)
          dispatch({ stack, type: 'setSelectedStack' })
        }}
        selectedStack={displayedSelectedStack}
        request={isAuthLocked ? null : settingsRequest}
        sharing={sharingEnabled ? sharingInbox : null}
        sharingRefreshToken={sharingListRefreshToken}
        onOpenSharedResource={openSharedResource}
        stackDiscoveryStatus={stackDiscoveryStatus}
        stackOptions={effectiveStackOptions}
        unsavedWork={state.dirty && !state.serverSyncEnabled}
      />
      <SearchWindow
        groups={searchGroups}
        onChoose={chooseFromSearch}
        onClose={() => setSearchRequest(null)}
        open={searchOpen}
        resting={searchResting}
        returnFocusTarget={searchRequest?.returnFocusTo ?? undefined}
      />
      {/* The chooser of the search's "upload" lies outside the app, which a
          window holds out of reach while it is open; the chosen files go to
          the resources as from their own button. */}
      {createPortal(
        <input
          className="hidden"
          data-search-upload
          multiple
          onChange={(event) => {
            const files = Array.from(event.target.files ?? [])
            event.target.value = ''
            if (files.length > 0) openPlace({ place: 'database', request: { files, kind: 'upload' } })
          }}
          ref={uploadInputRef}
          type="file"
        />,
        document.body,
      )}
      {sharingEnabled && shareTarget && (
        <ShareDialog
          {...(shareTarget.collaborationGeneration !== undefined
            ? { collaborationGeneration: shareTarget.collaborationGeneration }
            : {})}
          demo={isDemoMode}
          initialTab={shareTarget.intent === 'details' ? 'overview' : 'access'}
          guestLinksEnabled={
            capabilities?.features.editor_guest_links === true
              && shareTarget.document?.access?.mode !== 'shared'
          }
          documentDetails={shareTarget.documentDetails}
          onLeave={incomingShareTarget
            ? async () => {
                await sharingInbox.drop(incomingShareTarget.id)
                requestResourceRefresh()
              }
            : undefined}
          onChanged={() => {
            requestResourceRefresh()
          }}
          onClose={() => setShareTarget(null)}
          ownerEmail={isDemoMode ? DEMO_OWNER.email : authSession.user?.email ?? null}
          ownerName={isDemoMode ? DEMO_OWNER.displayName : authSession.user?.displayName ?? null}
          recipientAccess={shareTarget.document?.access?.mode === 'shared'
            ? {
                ownerId: shareTarget.document.access.owner?.id
                  ?? incomingShareTarget?.granted_by_user_id
                  ?? '',
                ownerName: shareTarget.document.access.owner?.name
                  ?? incomingShareTarget?.granted_by_display_name
                  ?? (translations[locale].shell.unknownOwner),
                permission: shareTarget.document.access.permission,
              }
            : undefined}
          refreshToken={shareDialogRefreshToken}
          resourceId={shareTarget.resourceId}
          resourceTitle={shareTarget.title}
          resourceType={shareTarget.resourceType}
          returnFocusTarget={shareTarget.returnFocusTarget}
        />
      )}
    </main>
    {/* Sibling of the shell, never a child: the shell carries `inert`
        while locked, and a nested lock screen would inert ITSELF —
        leaving the user with an unusable sign-in form. */}
    {isAuthLocked && (
      <AuthLockScreen
        error={authLockError}
        identifier={authIdentifier}
        isSubmitting={isGateway ? authSessionRefreshing : isAuthSubmitting}
        gatewayState={gatewaySessionState}
        mode={
          authMode === 'oidc'
            ? 'sso'
            : authMode === 'local'
              ? 'local'
              : isGateway
                ? 'gateway'
                : 'apikey'
        }
        onGatewayAction={handleGatewayAction}
        onCredentialSubmit={() => void handleCredentialLogin()}
        onIdentifierChange={(value) => {
          setAuthIdentifier(value)
          setAuthLockError(null)
        }}
        onPasswordChange={(value) => {
          setAuthPassword(value)
          setAuthLockError(null)
        }}
        onSsoLogin={ssoLogin}
        providerName={authConfig?.provider_name}
        onSubmit={(token) => void handleAuthUnlock(token)}
        onTokenChange={(token) => {
          setApiKeyDraft(token)
          setAuthLockError(null)
        }}
        password={authPassword}
        reduceMotion={reduceMotion}
        token={apiKeyDraft}
      />
    )}
    </QuotaMeterProvider>
  )
}

function projectStateWithPreferences(
  state: ReturnType<typeof initializeResearchDeskState>,
  preferences: ProjectPreferences,
) {
  return {
    ...state,
    preferences,
  }
}

async function prepareCollaborationProjectExport(
  state: ProjectState,
  clientOptions: ClientOptions,
  activeController: {
    controller: CollaborationProjectionController
    documentId: string
  } | null,
): Promise<{ staleDocuments: ProjectState['editorDocuments'][string][]; state: ProjectState }> {
  const editorDocuments = { ...state.editorDocuments }
  const staleDocuments: ProjectState['editorDocuments'][string][] = []
  for (const documentId of state.editorDocumentOrder) {
    const document = state.editorDocuments[documentId]
    if (
      !document
      || document.contentMode !== 'collaboration'
      || document.access?.mode === 'shared'
    ) continue
    try {
      const localController = activeController?.documentId === document.id
        ? activeController.controller
        : null
      const projection = await flushCollaborationProjectionBarrier({
        clientOptions,
        controller: localController,
        documentId: document.id,
        generation: document.collaboration?.generation,
        // Require the local barrier exactly when a controller exists to satisfy
        // it. The persisted UI selection is not evidence of a mounted editor:
        // exporting from any other view leaves the last-opened document with a
        // requirement nothing can meet, and the whole export fails there.
        requireLocal: localController !== null,
      })
      editorDocuments[document.id] = {
        ...document,
        collaboration: document.collaboration
          ? {
              ...document.collaboration,
              persistedSequence: projection.sequence,
              projectionSequence: projection.sequence,
              projectionUpdatedAt: projection.confirmedAt,
            }
          : document.collaboration,
        contentMarkdown: projection.markdown,
      }
    } catch (error) {
      console.warn('Collaboration projection flush failed before project export.', error)
      if (!confirmedProjectionFallback(document)) throw error
      staleDocuments.push(document)
    }
  }
  return {
    staleDocuments,
    state: { ...state, editorDocuments },
  }
}

function confirmStaleCollaborationExport(
  documents: ProjectState['editorDocuments'][string][],
  locale: 'de' | 'en',
): boolean {
  const details = documents
    .map((document) => {
      const timestamp = document.collaboration!.projectionUpdatedAt!
      return `${document.title} (${new Date(timestamp).toLocaleString(intlLocale(locale))})`
    })
    .join('\n')
  const message = fill(translations[locale].shell.theLiveVersionCould, { details })
  return window.confirm(message)
}

function directChatModelResolution(
  nodeModels: Record<string, NodeModelResolution> | undefined,
): NodeModelResolution | null {
  if (!nodeModels) return null
  return nodeModels.direct_chat ?? null
}

function resolveChatModelOptions(
  options: ChatModelOption[] | undefined,
): ChatModelOptionsState {
  if (!options || options.length === 0) {
    return { options: [], status: 'missing' }
  }
  const hasEveryTier = chatModelTierOrder.every((tier) => (
    options.some((option) => option.tier === tier)
  ))
  if (!hasEveryTier) {
    return { options, status: 'missing' }
  }
  if (options.some((option) => !option.model?.trim())) {
    return { options, status: 'unresolved' }
  }
  return { options, status: 'available' }
}

const chatModelTierOrder: ChatModelTier[] = ['high', 'mid', 'fast']

function logProjectActionError(error: unknown) {
  if (error instanceof DOMException && error.name === 'AbortError') return
  console.warn('Inqtrix project action failed.', error)
}
