import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import type { KnowledgeDataSource } from '@/features/knowledge/types'
import { ComposerDisclosureHint, composerTextFromDoc } from '@/features/composer'
import { createReadyGate } from '@/features/composer/readyGate'
import type { Dispatch, SetStateAction } from 'react'
import { useReducedMotion } from 'motion/react'

import { fetchResearchRun, fetchRunEventsPage, type ClientOptions } from '@/api/inqtrixClient'
import { createProjectEntityId } from '@/features/project/entityId'
import { shouldRequestAgentTitle } from '@/features/sessionTitle/model'
import { slashSkill } from '@/features/skills/skillLibrary'
import { InputReceipt, InputRecovery } from './SessionInputControls'
import { demoInputLimits } from './demoInputs'
import { useSessionInputs } from './useSessionInputs'
import { inputIssue, inputKey, matchesTarget, type InputTarget, type TabSends } from './sessionInputs'
import type { AgentInputReceipt, SendAgentInput } from './types'
import { agentRunOptions, agentRunRequest } from './agentRunRequest'
import {
  chatRuleOptions,
  completedReportOptions,
  mentionableReportOptions,
} from '@/features/project/selectors'
import {
  reportComposedCharsMax,
  reportRuleIdsMax,
} from '@/features/agent/reportRequirement'
import {
  agentRuleSources,
  attachedReportsMax,
  ruleIdsForSubmit,
  settleRuleIdsAfterSubmit,
} from './contextCategories'
import { sendThenSettle } from './submitSettlement'
import { decideConversationAppend } from '@/features/scroll/conversationAppend'
import { useScrollRestoration } from '@/features/scroll/useScrollRestoration'
import {
  ArrowDown,
  BookOpen,
  FileText,
  Folder,
  Globe2,
  Plus,
  Repeat2,
  Waypoints,
} from '@/components/icons'
import type { LucideIcon } from '@/components/icons'
import {
  AnimatedPanelBody,
  AnimatedResizableHandle,
} from '@/components/ui/animated-panel'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import {
  OptionMenuItem,
  optionMenuContentClassName,
} from '@/components/ui/option-menu'
import { useAnimatedResizablePanelCollapse } from '@/components/ui/animated-panel-motion'
import { PanelToggle } from '@/components/ui/panel-toggle'
import { useFrameNewAction } from '@/features/researchDesk/frame/frameSidebarSlot'
import {
  ResizablePanel,
  ResizablePanelGroup,
} from '@/components/ui/resizable'
import { ResponsiveSidePanel } from '@/components/ui/responsive-side-panel'
import { ScrollArea } from '@/components/ui/scroll-area'
import { ConversationSkeleton } from '@/components/ui/conversation-skeleton'
import { BrandMark } from '@/components/BrandMark'
import { CanvasHost } from '@/features/canvas/CanvasHost'
import { useCanvasFollow } from '@/features/canvas/useCanvasFollow'
import {
  activeCanvasView,
  type CanvasViewDescriptor,
} from '@/features/canvas/types'
import type { ProjectState } from '@/features/project/types'
import type {
  CreateResearchRunRequest,
  InqtrixCapabilities,
} from '@/features/researchRuns/types'
import type { ResearchDeskAction } from '@/features/researchDesk/state'
import { useMediaQuery } from '@/features/researchDesk/hooks/useMediaQuery'
import { fromWidth } from '@/styles/breakpoints'
import { countLabel } from '@/i18n/plural'
import { useLocale } from '@/i18n/LocaleProvider'
import { cn } from '@/lib/utils'
import { StructuralLoadBoundary } from '@/motion/StructuralLoadBoundary'
import {
  AgentComposer,
  type AgentCanvasDocumentOption,
  type AgentCollectionOption,
  type AgentComposerSubmit,
  type AgentDocumentOption,
} from './AgentComposer'
import { questionToAskAgain, restartChoice, type AgentRestartNotice } from './bindingEnd'
import { hasUnsentAgentDraft, useDraftField, type AgentComposerDraft } from './composerDraft'
import { ComposerGateTray, pendingGate } from './ComposerGateTray'
import { AGENT_CANVAS_REGISTRY } from './canvas/views'
import type { CanvasSaveRegistry } from './canvas/saveRegistry'
import {
  AGENT_CANVAS_COMMENT_LIMIT,
  canvasContextFromSelection,
  pinAfterComment,
  settleCanvasQueueAfterSubmit,
  type AgentCanvasCommentDraft,
} from './canvas/commentQueue'
import {
  AgentCanvasReactContext,
  type AgentCanvasContextValue,
} from './canvas/context'
import { fallbackCanvasDescriptor, routeAgentRunToView } from './followTarget'
import { agentOverridesFromSelection } from '@/features/researchRuns/modelSelection'
import { assignArtifactFileNames } from './artifactNames'
import {
  agentCenterScreen,
  canEditAgentRun,
  isActiveAgentRun,
  resolveAgentArtifact,
  type AgentRunRecord,
  type AgentSessionRecord,
} from './model'
import { agentComposerAvailability, startExclusive } from './sessionComposer'
import { agentScrollKey, agentTranscriptVersion, transcriptSettled } from './agentScroll'
import {
  DEMO_AGENT_ATTACHED_REPORTS,
  DEMO_AGENT_OVERVIEW_SOURCE,
  DEMO_AGENT_REPORT_REQUIREMENT,
  DEMO_AGENT_TIERS,
  type AgentDemoActions,
} from './demo'
import { useOperationDescriptors } from './presentation/operationDescriptors'
import {
  sourceAvailabilityFromOverviewSource,
  agentRunsState,
  buildAgentOverview,
  reviewOwed,
} from './agentStatusOverview'
import { retainHydratedAgentRunIds } from './runPresentation'
import { Checkpoint, checkpointValue } from './budget/Checkpoint'
import { effectiveAgentTier, offeredAgentModel, researchTiers } from './runSetupLabels'
import {
  DEFAULT_AGENT_SOURCE_POLICY,
  knowledgeScopeForSubmit,
  knowledgePolicyForScope,
  type AgentKnowledgeSwitch,
  normalizeAgentExecutionSnapshot,
  type AgentSourcePolicy,
  normalizeAgentModelSelection,
} from './executionPolicy'
import { AgentRunTurn, type AgentTimelineActions } from './timeline/AgentTimeline'
import { useAgentControlApi } from './useAgentControlApi'
import { openResearch } from '@/features/deepResearch/openResearch'
import { conversationToRestore, holdsResearch } from '@/features/deepResearch/researchLibrary'
import { setStartMode, startMode, useStartMode } from '@/features/deepResearch/startMode'
import { StartSwitch } from '@/features/deepResearch/StartSwitch'
import type { AgentSessionSync } from './useAgentSessionsApi'

const CANVAS_PANEL_ID = 'agent-canvas-panel'
const AGENT_TIMELINE_PANEL_ID = 'agent-timeline-panel'

/**
 * The Agent Desk: session rail | timeline (command spine with the
 * docked composer) | polymorphic canvas. Follow-the-agent drives the canvas
 * from run state; every manual navigation pins. Focus mode collapses the
 * timeline and gives the canvas the full center.
 */
export function AgentWorkspace({
  apiKey,
  cancelRun,
  canvasPanelSize,
  capabilities,
  collections,
  knowledgeDataSource,
  dispatch,
  pollingRunIds,
  runsHydrated = true,
  documents = [],
  composerDraft,
  saveRegistry,
  readDraftVersion,
  awayFromDraft,
  onDiscardDraft,
  onFirstQuestionBound,
  draftQuestion,
  tabSends,
  inputUser,
  inputRefresh,
  refreshRuns,
  memoryEnabled = false,
  skillsApi = null,
  onCanvasPanelSizeChange,
  onComposerDraftChange,
  onDraftQuestionChange,
  onEditorDocumentsChanged,
  onSelectedCollectionIdsChange,
  onSelectedDocumentIdChange,
  selectedAutonomy,
  onAutonomyChange,
  selectedTier = null,
  lastTier = '',
  onTierChange,
  defaultAgentModel,
  modelCatalog = [],
  modelOptions = [],
  modelOptionsStatus = 'missing',
  defaultChatModel = null,
  selectedCollectionIds,
  selectedDocumentId,
  serverEnabled,
  sessionSync,
  chosenStack,
  demo = null,
  state,
  submitError = null,
  submitRun,
  workspaceId,
}: {
  apiKey: string | undefined
  cancelRun: (runId: string) => Promise<unknown> | void
  /** Runs on the polling fallback — shown as a visible
   * degradation hint on their live status line. */
  pollingRunIds?: string[]
  /** Initial run-list hydration has settled (success or error). While
   * false, a selected session with no runs shows a loading skeleton
   * instead of the welcome state — the transcript may still be paging in. */
  runsHydrated?: boolean
  canvasPanelSize: number
  capabilities: InqtrixCapabilities | null
  collections: AgentCollectionOption[]
  /** Knowledge reader access for the knowledge-evidence canvas. Built
   * ONCE in the shell so the files/persistence gating and the demo
   * corpus stay in one place; required so a forgetful call site fails
   * loudly instead of silently hiding the document view. */
  knowledgeDataSource: KnowledgeDataSource
  dispatch: Dispatch<ResearchDeskAction>
  /** Patchable editor documents (server-synced or demo). */
  documents?: AgentDocumentOption[]
  /** The draft's document, attachments and run setup, held by the desk so
   * a view switch (which unmounts this workspace) brings them back. */
  composerDraft: AgentComposerDraft
  saveRegistry: CanvasSaveRegistry
  readDraftVersion: () => number
  awayFromDraft: { id: string | null; title: string } | null
  onDiscardDraft: () => void
  onFirstQuestionBound: (session: AgentSessionRecord) => void
  draftQuestion: string
  /** Account preference `enable_agent_memory` — the run overview shows it. */
  tabSends: TabSends
  inputUser: string | null
  inputRefresh: number
  refreshRuns: () => void
  memoryEnabled?: boolean
  /** Skill library handle; null = feature off. */
  skillsApi?: import('@/features/skills/useSkillsApi').SkillsApiHandle | null
  onCanvasPanelSizeChange: (size: number) => void
  onComposerDraftChange: Dispatch<SetStateAction<AgentComposerDraft>>
  onDraftQuestionChange: (draft: string) => void
  onEditorDocumentsChanged: () => void
  onSelectedCollectionIdsChange: (ids: string[]) => void
  onSelectedDocumentIdChange: (id: string | null) => void
  selectedAutonomy: string
  onAutonomyChange: (autonomy: string) => void
  /** Stufe picked on this page; null = none, then `lastTier` or the server
   * default (capabilities). */
  selectedTier?: import('@/features/researchRuns/types').TierId | null
  /** The user's last pick (account preference); `''` = none yet. */
  lastTier?: import('@/features/researchRuns/types').LastAgentTier
  onTierChange?: (
    tier: import('@/features/researchRuns/types').TierId | null,
  ) => void
  /** Thoroughness, lifted like autonomy — genuinely sticky
   * across view switches. */
  /** Model catalog for the agent's model override picker
   * (health-derived, same source as the chat picker; empty catalog ->
   * tier fallback). */
  defaultAgentModel?: string
  modelCatalog?: import('@/features/researchRuns/types').ModelCatalogEntry[]
  modelOptions?: import('@/features/researchRuns/types').ChatModelOption[]
  modelOptionsStatus?: 'available' | 'missing' | 'unresolved'
  defaultChatModel?:
    | import('@/features/researchRuns/types').NodeModelResolution
    | null
  selectedCollectionIds: string[]
  selectedDocumentId: string | null
  /** Live server present (false in demo / local-only). */
  serverEnabled: boolean
  /** The session sync, run by the shell, which lists the sessions in the
   * sidebar on every page; the desk creates sessions through it and waits
   * for its first listing. */
  sessionSync: AgentSessionSync
  /** The provider stack the user chose: the session's runs and its title go to it. */
  chosenStack?: string
  /** Demo runtime: replaces the server actions in demo mode. */
  demo?: AgentDemoActions | null
  state: ProjectState
  submitRun: (request: CreateResearchRunRequest) => Promise<unknown> | void
  /** The last refused submission (server message), shown at the composer
   * until the next attempt clears it — a refusal is never silent. */
  submitError?: string | null
  workspaceId: string
}) {
  const { t, locale } = useLocale()
  const reduceMotion = Boolean(useReducedMotion())
  const isDesktop = useMediaQuery(fromWidth('lg'))
  // What the last "start again" left to say next to its button, and a count
  // the composer focuses on: a restart that filled the input moves the focus
  // there, so the filled question is read out and can be sent.
  const destination = state.selectedAgentSessionId
  const destinationRef = useRef<string | null | undefined>(destination)
  useLayoutEffect(() => {
    destinationRef.current = awayFromDraft ? undefined : destination
    return () => { destinationRef.current = undefined }
  }, [awayFromDraft, destination])
  const [restartNotice, setRestartNotice] = useState<AgentRestartNotice | null>(null)
  const [composerFocusRequest, setComposerFocusRequest] = useState(0)
  // The draft's document, attachments and run setup are held by the desk
  // (`composerDraft`): a view switch unmounts this workspace, and state
  // kept here came back empty while the draft text survived.
  const [draftDoc, setDraftDoc] = useDraftField(composerDraft, onComposerDraftChange, 'doc')
  // Output-form override: defaults to Auto — the agent's intake decides
  // unless the user forces a form.
  const [responseForm, setResponseForm] =
    useDraftField(composerDraft, onComposerDraftChange, 'responseForm')
  // Canvas comment queue: selection comments collected in the
  // document views, shown as chips above the composer, bundled into the
  // next submission's canvas_context — and emptied ONLY when the server
  // accepted that submission (settleCanvasQueueAfterSubmit).
  const [canvasCommentQueue, setCanvasCommentQueue] =
    useDraftField(composerDraft, onComposerDraftChange, 'canvasCommentQueue')
  // Mention-pinned canvas document: rides as comment-less
  // canvas_context; queued comments take the single-document channel
  // over (canvasContextFromSelection), so pinning clears on queue-add.
  const [pinnedCanvasArtifactId, setPinnedCanvasArtifactId] =
    useDraftField(composerDraft, onComposerDraftChange, 'pinnedCanvasArtifactId')
  // Canvas comment edit round-trip: the composer's pencil parks the
  // draft here, the matching document view scrolls to the anchor, opens
  // the popover prefilled, and clears the request.
  const [canvasCommentEdit, setCanvasCommentEdit] = useState<
    AgentCanvasCommentDraft | null
  >(null)
  const queueCanvasComment = useCallback(
    (draft: AgentCanvasCommentDraft) => {
      if (awayFromDraft || canvasCommentQueue.length >= AGENT_CANVAS_COMMENT_LIMIT) {
        return false
      }
      setCanvasCommentQueue((current) =>
        current.length >= AGENT_CANVAS_COMMENT_LIMIT
          ? current
          : [...current, draft])
      // Comments bind the channel to THEIR document (`pinAfterComment`).
      setPinnedCanvasArtifactId((pinned) => pinAfterComment(pinned, draft.artifactId))
      return true
    },
    [awayFromDraft, canvasCommentQueue.length, setCanvasCommentQueue, setPinnedCanvasArtifactId],
  )
  // Attached skills; they go with an accepted submission.
  const [selectedSkillIds, setSelectedSkillIds] =
    useDraftField(composerDraft, onComposerDraftChange, 'skillIds')
  // Research reports attached as INPUT, cleared only on an ACCEPTED
  // submission.
  const [reportIds, setReportIds] =
    useDraftField(composerDraft, onComposerDraftChange, 'reportIds')
  // Library rules attached as the result requirement: inline pills that
  // hold for ONE task, like skills — cleared only on an ACCEPTED
  // submission (`settleSubmittedAttachments`).
  const [selectedRuleIds, setSelectedRuleIds] =
    useDraftField(composerDraft, onComposerDraftChange, 'ruleIds')
  // The source policy of a session that does not exist yet (first
  // message); a saved session carries its own value.
  const [draftSourcePolicy, setDraftSourcePolicy] =
    useDraftField(composerDraft, onComposerDraftChange, 'sourcePolicy')
  // The knowledge switch of a session that does not exist yet (first
  // message); a saved session carries its own value.
  const [draftKnowledgeSwitch, setDraftKnowledgeSwitch] =
    useDraftField(composerDraft, onComposerDraftChange, 'knowledgeSwitch')
  const [blockedDocument, setBlockedDocument] = useState<string | null>(null)
  const canvas = state.agentCanvas
  const agentBlock = capabilities?.agent ?? null
  // The desk's rows, cards and overview read the descriptor register; it
  // renders again when the descriptors arrive.
  useOperationDescriptors()
  // Published == enforced: the composer renders the SERVER's limits, so a
  // requirement it accepts is never one the submission is then refused
  // for. The demo simulates a current server and reads its mirror of the
  // same block, so the caps show there too.
  const publishedRequirement = agentBlock?.report_requirement
    ?? (demo ? DEMO_AGENT_REPORT_REQUIREMENT : null)
  const reportRuleLimit = reportRuleIdsMax(publishedRequirement)
  // No fallback number: a server that publishes no composed ceiling is
  // not pre-checked, and the rule menu says so.
  const reportComposedLimit = reportComposedCharsMax(publishedRequirement)
  // The report cap the same way: the server's number, or the demo's
  // mirror of it — and no number of our own, so a server that publishes
  // none is not pre-checked and the report category says so.
  const publishedAttachedReports = agentBlock?.attached_reports
    ?? (demo ? DEMO_AGENT_ATTACHED_REPORTS : null)
  const reportLimit = attachedReportsMax(publishedAttachedReports)
  const allAutonomyModes = agentBlock?.autonomy_modes ?? [
    'strict',
    'balanced',
    'autonomous',
  ]
  // Two-mode UI: servers publishing
  // mode_presets narrow the composer to Ask/Auto; the legacy
  // three-way control stays for older servers and when the operator
  // republishes it (advanced_autonomy). Wire vocabulary is unchanged.
  // The demo simulates a CURRENT server, so it presets too (the new UI
  // must be demo-visible).
  const modePresets =
    agentBlock?.mode_presets
    ?? (demo
      ? [
        { autonomy: 'balanced', id: 'ask' },
        { autonomy: 'autonomous', id: 'auto' },
      ]
      : undefined)
  const autonomyModes =
    modePresets && modePresets.length > 0 && !agentBlock?.advanced_autonomy
      ? modePresets
        .map((preset) => preset.autonomy)
        .filter((mode) => allAutonomyModes.includes(mode))
      : allAutonomyModes
  const agentRuns = agentRunsState(capabilities?.features, serverEnabled)
  const agentAvailable = agentRuns === 'available'
  const kernelReason = capabilities?.feature_status?.agent_kernel?.reason_code ?? null
  // Run overview (composer status menu): server facts, or the demo's
  // current-server mirror — new UI must be demo-visible. Recomputed on
  // mode switch so the approvals group always describes the SELECTED mode.
  const slashSkills = useMemo(
    () =>
      (skillsApi?.skills ?? [])
        .filter((skill) => skill.include_in_autocomplete)
        .map(slashSkill),
    [skillsApi],
  )
  const overviewSource = agentBlock ?? (demo ? DEMO_AGENT_OVERVIEW_SOURCE : null)
  const kernelSelectable =
    capabilities?.features.agent_kernel === true || Boolean(demo)
  const tiers = agentBlock?.tiers?.length
    ? agentBlock.tiers
    : demo
      ? DEMO_AGENT_TIERS
      : null
  const selectedSession = state.selectedAgentSessionId
    ? state.agentSessions[state.selectedAgentSessionId]
    : undefined
  const startsResearch = useStartMode() === 'research' && !selectedSession?.runIds.length
  // A research suggestion belongs to this first question. Only an explicit pick changes the account.
  const researchOptions = researchTiers(tiers)
  const offeredTiers = startsResearch ? researchOptions : tiers
  const effectiveTier = effectiveAgentTier({
    defaultTier: startsResearch ? researchOptions?.[0]?.id : demo ? 'standard' : agentBlock?.default_tier,
    last: lastTier,
    selected: selectedTier,
    tiers: offeredTiers,
  })
  const sourceAvailability = useMemo(
    () => sourceAvailabilityFromOverviewSource(overviewSource),
    [overviewSource],
  )
  // Model override picker: agent-OWN selection (never the chat
  // fields — different cost profile), catalog from the same health
  // source the chat picker reads. Hidden without any catalog/options.
  const selectedModel = offeredAgentModel(
    state.ui.selectedAgentModel, modelCatalog, modelOptions, defaultChatModel?.model,
  )
  const [resetIn, setResetIn] = useState<string | null>(null)
  useEffect(() => {
    if (state.ui.selectedAgentModel && !selectedModel) {
      dispatch({ type: 'setSelectedAgentModel', model: null })
      setResetIn(destination ?? '')
    }
  }, [dispatch, state.ui.selectedAgentModel, selectedModel, destination])
  const agentModelSelection = useMemo(() => ({
    tier: state.ui.selectedAgentModelTier,
    model: selectedModel,
    effort: tiers?.find(item => item.id === effectiveTier)?.default_effort ?? null,
  }), [state.ui.selectedAgentModelTier, selectedModel, tiers, effectiveTier])
  const [checkpoint, setCheckpoint] = useDraftField(composerDraft, onComposerDraftChange, 'checkpoint')
  const tierLimits = tiers?.find(item => item.id === effectiveTier)?.limits.limits
  const chosenModel = selectedModel ?? (agentModelSelection.tier
    ? modelOptions.find(option => option.tier === agentModelSelection.tier)?.model
    : defaultAgentModel)
  const priced = !!tierLimits?.cost_micros && modelCatalog.some(entry => entry.model_id === chosenModel && entry.card)
  const maximum = checkpoint?.meter === 'cost_micros' && !priced
    ? undefined : checkpoint && tierLimits?.[checkpoint.meter]
  const budgetCheckpoint = checkpointValue(checkpoint, maximum)
  const modelPicker =
    modelCatalog.length > 0 || modelOptions.length > 0
      ? {
        catalog: modelCatalog,
        options: modelOptions,
        optionsStatus: modelOptionsStatus,
        defaultModel: defaultChatModel,
        selectedTier: agentModelSelection.tier,
        selectedModel: agentModelSelection.model,
        onTierChange: (tier: import('@/features/researchRuns/types').ChatModelTier | null) =>
          dispatch({ tier, type: 'setSelectedAgentModelTier' }),
        onModelChange: (model: string | null) => {
          setResetIn(null)
          dispatch({ model, type: 'setSelectedAgentModel' })
        },
      }
      : null
  const overview = useMemo(
    () => buildAgentOverview({
      agent: overviewSource,
      autonomy: selectedAutonomy,
      kernelReason,
      kernelSelectable,
    }),
    [kernelReason, kernelSelectable, overviewSource, selectedAutonomy],
  )

  const clientOptions = useMemo<ClientOptions | null>(
    () => (serverEnabled ? { apiKey, workspaceId } : null),
    [apiKey, serverEnabled, workspaceId],
  )

  const control = useAgentControlApi({
    apiKey,
    dispatch,
    enabled: serverEnabled,
    onEditorDocumentsChanged,
    runs: state.agentRuns,
    selectedSessionId: state.selectedAgentSessionId,
    sessionArtifacts: state.agentSessionArtifacts,
    sessions: state.agentSessions,
    workspaceId,
  })

  const { createSession: persistAgentSession, settled: sessionsSettled } = sessionSync

  // Reload restore: once the session list settles, re-open the persisted
  // selection (or the most recent session) — a reload must land back in
  // the conversation, not the empty state. Once per HYDRATION IDENTITY
  // (workspace + project epoch), so loading a project file or switching
  // workspaces restores again; layout effect, so the selection commits
  // before paint (no one-frame welcome flash).
  const restoredForRef = useRef<string | null>(null)
  const hydrationIdentity = `${workspaceId}:${state.projectEpoch}`
  // The Agent Desk holds no Deep Research: one chosen however it came to be
  // (a reload or a loaded project picks the first session there is) gives way
  // to a conversation, or to none before the session list has settled. Only
  // the research being started here stays chosen until its page takes over.
  const holdingResearch = holdsResearch(state.selectedAgentSessionId, state.agentSessions)
  useLayoutEffect(() => {
    if (!holdingResearch || startMode() === 'research') return
    const sessionId = sessionsSettled
      ? conversationToRestore(false, state.ui.selectedAgentSessionId, state.agentSessionOrder, state.agentSessions, state.agentRuns)
      : null
    dispatch({ sessionId, type: 'selectAgentSession' })
  }, [
    dispatch,
    holdingResearch,
    sessionsSettled,
    state.agentRuns,
    state.agentSessionOrder,
    state.agentSessions,
    state.ui.selectedAgentSessionId,
  ])
  useLayoutEffect(() => {
    if (!sessionsSettled) return
    if (restoredForRef.current === hydrationIdentity) return
    restoredForRef.current = hydrationIdentity
    if (state.selectedAgentSessionId || hasUnsentAgentDraft(draftQuestion, composerDraft)) return
    // Never a Deep Research, and none while one is about to start.
    const sessionId = conversationToRestore(
      startMode() === 'research',
      state.ui.selectedAgentSessionId,
      state.agentSessionOrder,
      state.agentSessions,
      state.agentRuns,
    )
    if (sessionId) dispatch({ sessionId, type: 'selectAgentSession' })
  }, [
    composerDraft,
    dispatch,
    draftQuestion,
    hydrationIdentity,
    sessionsSettled,
    state.agentRuns,
    state.agentSessionOrder,
    state.agentSessions,
    state.selectedAgentSessionId,
    state.ui.selectedAgentSessionId,
  ])

  const sourcePolicy = selectedSession?.sourcePolicy ?? draftSourcePolicy
  const knowledgeSwitch = selectedSession
    ? selectedSession.knowledgeSwitch
    : draftKnowledgeSwitch
  const handleKnowledgeSwitchChange = useCallback(
    (next: AgentKnowledgeSwitch) => {
      // The draft belongs to the session that does not exist yet; a saved
      // session owns its switch, so a click there never leaks into the
      // next new session.
      if (!selectedSession) {
        setDraftKnowledgeSwitch(next)
        return
      }
      dispatch({
        knowledgeSwitch: next,
        sessionId: selectedSession.id,
        type: 'setAgentSessionKnowledgeSwitch',
      })
    },
    [dispatch, selectedSession],
  )
  const handleSourcePolicyChange = useCallback(
    (next: AgentSourcePolicy) => {
      setDraftSourcePolicy(next)
      if (!selectedSession) return
      dispatch({
        sessionId: selectedSession.id,
        sourcePolicy: next,
        type: 'setAgentSessionSourcePolicy',
      })
    },
    [dispatch, selectedSession],
  )
  const sessionRuns = useMemo(() => {
    if (!selectedSession) return []
    return selectedSession.runIds
      .map((runId) => state.agentRuns[runId])
      .filter((run): run is AgentRunRecord => Boolean(run))
      .sort((a, b) => a.createdAt.localeCompare(b.createdAt))
  }, [selectedSession, state.agentRuns])
  const centerScreen = agentCenterScreen({
    hasRuns: sessionRuns.length > 0,
    hasSelectedSession: Boolean(selectedSession),
    runsHydrated,
    serverEnabled,
    sessionsKnown: sessionsSettled,
  })
  const centerLoading = centerScreen === 'skeleton'
  const agentRevealKey = `agent:${hydrationIdentity}:${selectedSession?.id ?? 'empty'}`

  // The list hydrator commits its complete server snapshot before flipping
  // `runsHydrated`. Everything seen before that boundary is history, including
  // rows arriving after this component mounted. Later run ids are real turns.
  const runHistoryRef = useRef<{
    hydrationIdentity: string
    runIds: ReadonlySet<string>
  }>({
    hydrationIdentity,
    runIds: new Set(Object.keys(state.agentRuns)),
  })
  if (runHistoryRef.current.hydrationIdentity !== hydrationIdentity) {
    runHistoryRef.current = {
      hydrationIdentity,
      runIds: new Set(Object.keys(state.agentRuns)),
    }
  } else {
    runHistoryRef.current.runIds = retainHydratedAgentRunIds(
      runHistoryRef.current.runIds,
      Object.keys(state.agentRuns),
      runsHydrated,
    )
  }

  // Header and transcript publish as one identity. While the requested
  // session stages, the rail may select it but the bounded surface keeps the
  // previous title and body together (and the boundary makes the body inert).
  const requestedSessionByIdentityRef = useRef(new Map<
    string,
    { id: string | null; title: string }
  >())
  requestedSessionByIdentityRef.current.set(agentRevealKey, {
    id: selectedSession?.id ?? null,
    title: selectedSession?.title || t.navigation.agent,
  })
  const transcriptHydrationOutstanding = sessionRuns.some(
    (run) => !control.isTranscriptHydrated(run.runId),
  )
  const [committedSession, setCommittedSession] = useState(() => ({
    id: selectedSession?.id ?? null,
    identity:
      centerLoading || transcriptHydrationOutstanding
        ? null
        : agentRevealKey,
    title: selectedSession?.title || t.navigation.agent,
  }))
  const committedSessionTitle = committedSession.id === selectedSession?.id
    ? selectedSession?.title || t.navigation.agent
    : state.agentSessions[committedSession.id ?? '']?.title
      ?? committedSession.title
  const historicalTranscriptPending =
    committedSession.identity !== agentRevealKey
    && sessionRuns.some(
      (run) =>
        runHistoryRef.current.runIds.has(run.runId)
        && !control.isTranscriptHydrated(run.runId),
    )
  const surfaceTransitioning = committedSession.identity !== agentRevealKey
  // The transcript joins the SHARED scroll contract (chat/knowledge):
  // follow while a run appends, never against a user who scrolled away,
  // and remember the position per session. Without it new steps would
  // grow below the fold and a session switch would land at the very top
  // of a long transcript.
  const transcriptScrollAreaRef = useRef<HTMLDivElement | null>(null)
  const agentScrollMemoryKey = agentScrollKey(selectedSession?.id)
  const transcriptAppendSnapshotRef = useRef<
    ReturnType<typeof decideConversationAppend>['next'] | null
  >(null)
  const agentLoadPhase = centerLoading || historicalTranscriptPending
    ? 'pending'
    : transcriptHydrationOutstanding
      ? 'refreshing'
      : sessionRuns.length > 0
        ? 'ready'
        : 'empty'
  const latestRun = sessionRuns.at(-1)
  const runningRun = sessionRuns.find((run) => isActiveAgentRun(run.status))
  const activeGate = runningRun ? pendingGate(runningRun) : null
  const answerKey = activeGate?.kind === 'child_clarification'
    ? JSON.stringify([activeGate.childRunId, activeGate.clarification.clarificationId])
    : activeGate?.kind === 'clarification' ? activeGate.clarification.clarificationId : undefined
  const limits = demo ? demoInputLimits : agentBlock?.inputs
  const inboxSession = limits && selectedSession && !selectedSession.deletion && selectedSession.persistable !== false
    && (demo || inputUser) && (!sessionRuns.length || sessionRuns.some((run) => run.mode === 'agent_kernel' && run.access?.mode !== 'shared'))
    ? selectedSession.id : undefined
  const activeRoot = runningRun && inboxSession && runningRun.mode === 'agent_kernel'
    && runningRun.access?.mode !== 'shared' ? runningRun.runId : undefined
  const inbox = useSessionInputs(tabSends, inboxSession, inputUser, clientOptions, demo, inputRefresh,
    JSON.stringify([latestRun?.runId, latestRun?.status, runningRun?.runId, runningRun?.status]))
  const requestedFollowup = useRef<string | null>(null)
  useEffect(() => {
    if (demo || !inbox.ready) return
    const next = inbox.rows.find((row) => row.followup_run_id && !state.agentRuns[row.followup_run_id])
    if (!next?.followup_run_id || requestedFollowup.current === next.followup_run_id) return
    requestedFollowup.current = next.followup_run_id
    refreshRuns()
  }, [demo, inbox.ready, inbox.rows, refreshRuns, state.agentRuns])
  const [chosenTarget, setTarget] = useDraftField(composerDraft, onComposerDraftChange, 'inputTarget')
  useEffect(() => {
    if (!inboxSession) return
    const sent = tabSends.get(inboxSession)
    if (!sent || !inbox.rows.some((row) => row.client_key === sent.message.client_key)) return
    tabSends.delete(inboxSession)
    if (sent.version !== readDraftVersion() || awayFromDraft) return
    if (sent.message.delivery === 'next_turn') setCheckpoint(undefined)
    setTarget(undefined)
    setPinnedCanvasArtifactId(null)
    setDraftDoc(null)
    onDraftQuestionChange('')
  }, [inbox.rows, inboxSession, tabSends, readDraftVersion, awayFromDraft, onDraftQuestionChange,
    setCheckpoint, setDraftDoc, setPinnedCanvasArtifactId, setTarget])
  const bound = chosenTarget && (chosenTarget.kind === 'next_turn' || draftQuestion.trim())
    ? chosenTarget : undefined
  const target: InputTarget = bound ?? (answerKey
    ? { run: runningRun?.runId, kind: 'answer', question: answerKey }
    : activeRoot ? { kind: 'next_step', run: activeRoot } : { kind: 'manual' })
  const heldForAnswer = !!answerKey && target.kind !== 'answer'
  const stale = heldForAnswer || !matchesTarget(target, runningRun?.runId, answerKey) || (
    (target.kind === 'next_step' || target.kind === 'next_turn') && target.run !== activeRoot
  )
  useEffect(() => {
    if (chosenTarget && !bound && !awayFromDraft) setTarget(undefined)
  }, [bound, chosenTarget, awayFromDraft, setTarget])
  const targetKey = JSON.stringify([target.kind, target.run, target.question])
  const latestTarget = useRef(targetKey)
  latestTarget.current = stale ? '' : targetKey
  const delivery = target.kind === 'next_step' || target.kind === 'next_turn' ? target.kind : undefined
  const answerMode = target.kind === 'answer' && !stale
  const inputLabels = t.agent.inputs
  const remaining = useMemo(() => {
    if (!activeRoot || !limits) return null
    const used = inbox.rows.filter((row) => row.target_run_id === activeRoot && row.state !== 'cancelled')
    return {
      messages: Math.max(0, limits.max_messages - used.length),
      bytes: Math.max(0, limits.max_total_bytes - used.reduce((sum, row) => sum + new TextEncoder().encode(row.text).length, 0)),
    }
  }, [activeRoot, limits, inbox.rows])

  function inputReason(text: string) {
    if (!delivery || !activeRoot || !limits || !remaining) return null
    if (selectedDocumentId) return inputLabels.editHeld
    if (canvasCommentQueue.length || selectedSkillIds.length || selectedRuleIds.length || reportIds.length) {
      return inputLabels.attachments
    }
    if (pinnedCanvasArtifactId && (limits.max_sources < 1
      || !state.agentSessionArtifacts[inboxSession!]?.byId[pinnedCanvasArtifactId])) return inputLabels.source
    if (!inbox.ready) return inbox.error ? inputLabels.readError : inputLabels.check
    const issue = inputIssue({ delivery, text }, limits, remaining)
    if (!issue) return null
    const max = issue === 'bytes' ? Math.min(limits.max_message_bytes, remaining.bytes)
      : issue === 'count' ? limits.max_messages : limits.max_followup_characters
    if (issue === 'count') return inputLabels.count.replace('{max}', () => max.toLocaleString(locale))
    return countLabel(max, inputLabels[`${issue}One`], inputLabels[issue], max.toLocaleString(locale))
  }
  const inputReasonText = inputReason((draftDoc ? composerTextFromDoc(
    draftDoc, true, [], (label) => t.agent.composer.documentQuote.replace('{label}', () => label),
  ) : draftQuestion).trim())
  function changeFollowup(selected: boolean) {
    if (selected) {
      if (!stale && activeRoot && !answerKey && runningRun && canEditAgentRun(runningRun)) {
        setTarget({ kind: 'next_turn', run: activeRoot })
      }
    } else if (target.kind === 'next_turn') {
      setTarget({ kind: 'next_step', run: target.run })
    }
  }
  const transcriptReady = !centerLoading && !surfaceTransitioning
  const composerAvailability = agentComposerAvailability({
    agentAvailable,
    runningRunLocked: Boolean(runningRun && !canEditAgentRun(runningRun)),
    surfaceTransitioning,
  })
  const transcriptVersion = useMemo(
    () => agentTranscriptVersion(sessionRuns) + inbox.rows.map((row) => `:${row.sequence}-${row.state}`).join(''),
    [sessionRuns, inbox.rows],
  )
  const transcriptScroll = useScrollRestoration({
    contentReady: transcriptReady,
    getViewport: () =>
      transcriptScrollAreaRef.current?.querySelector<HTMLElement>(
        '[data-scroll-area-viewport]',
      ) ?? null,
    // A live run streams answer tokens and appends step lines; the
    // shared rule then follows instantly instead of smoothing every
    // token.
    isStreaming: Boolean(runningRun),
    memoryKey: agentScrollMemoryKey,
    // Even a single line of backscroll means the reader left the end.
    // Allow only the rounding of the browser's fractional scroll position.
    nearBottomThresholdPx: 1,
    reduceMotion,
  })
  const previousRunsRef = useRef<readonly AgentRunRecord[] | null>(null)
  useLayoutEffect(() => {
    const decision = decideConversationAppend(
      transcriptAppendSnapshotRef.current,
      {
        contentReady: transcriptReady,
        contentVersion: transcriptVersion,
        key: agentScrollMemoryKey,
      },
    )
    transcriptAppendSnapshotRef.current = decision.next
    // The update that only SETTLES a run the user watched stream follows
    // instantly: a smooth scroll there reads as the finished answer
    // sliding away (the last visible part of the streaming-end jump).
    const settled = transcriptSettled(previousRunsRef.current, sessionRuns)
    previousRunsRef.current = sessionRuns
    if (decision.shouldAppend) {
      transcriptScroll.onContentAppended({ instant: settled })
    }
  }, [
    agentScrollMemoryKey,
    sessionRuns,
    transcriptReady,
    transcriptScroll,
    transcriptVersion,
  ])
  const configuringRun = !runningRun || delivery === 'next_turn'
  const invalidCheckpoint = configuringRun && checkpoint && !budgetCheckpoint
  const statusExecution = useMemo(
    () => normalizeAgentExecutionSnapshot(runningRun?.snapshot),
    [runningRun?.snapshot],
  )

  const openCanvasView = useCallback(
    (descriptor: CanvasViewDescriptor) => {
      // Diff tabs key on runId (unlike document tabs): normalize a
      // possibly stale timeline anchor to the resolved one so the ±
      // badge and the revision select share ONE tab per diff.
      const normalized = descriptor.view === 'diff'
        ? {
          ...descriptor,
          runId: resolveAgentArtifact(
            state.agentRuns,
            state.agentSessionArtifacts,
            { artifactId: descriptor.artifactId, runId: descriptor.runId },
          ).runId,
        }
        : descriptor
      dispatch({
        descriptor: normalized,
        source: 'user',
        type: 'openAgentCanvasView',
      })
    },
    [dispatch, state.agentRuns, state.agentSessionArtifacts],
  )

  // ONE derived file name per session document, computed from
  // the anchor-independent index in created order; empty while the
  // index has not loaded (surfaces then fall back to plain titles).
  const sessionFileNames = useMemo<Record<string, string>>(() => {
    const index = selectedSession
      ? state.agentSessionArtifacts[selectedSession.id]
      : undefined
    if (!index) return {}
    return assignArtifactFileNames(
      index.order
        .map((artifactId) => index.byId[artifactId])
        .filter((meta) => meta.kind === 'memo' || meta.kind === 'deliverable')
        .map((meta) => ({ artifactId: meta.artifactId, title: meta.title })),
    )
  }, [selectedSession, state.agentSessionArtifacts])

  // The mention group's candidates — session documents with
  // their derived names and CURRENT revisions (canvas_context needs
  // revision >= 1, so only the loaded index feeds this, never a
  // revision-less fallback).
  const canvasDocumentOptions = useMemo<AgentCanvasDocumentOption[]>(() => {
    const index = selectedSession
      ? state.agentSessionArtifacts[selectedSession.id]
      : undefined
    if (!index) return []
    return index.order
      .map((artifactId) => index.byId[artifactId])
      .filter((meta) => meta.kind === 'memo' || meta.kind === 'deliverable')
      .map((meta) => ({
        artifactId: meta.artifactId,
        name: sessionFileNames[meta.artifactId] ?? meta.title,
        revision: meta.revision,
        title: meta.title,
      }))
  }, [selectedSession, sessionFileNames, state.agentSessionArtifacts])

  // A pin whose document vanished, or that belongs to another session after
  // a switch, is not reset here: its capsule stays in the sentence, marked
  // as no longer available, and the composer holds the send until the user
  // removes it — a stale id is never submitted, and no word disappears.

  // Finished Research-Desk reports, attachable as agent input.
  const attachableReports = useMemo(
    () => mentionableReportOptions(state),
    [state],
  )
  // Every finished report: an attached one is named and found missing
  // against these, also when it is kept out of the menus.
  const knownReports = useMemo(() => completedReportOptions(state), [state])

  // Library rules the user opted into for the agent surface. Opt-in by
  // design: a rule written for chat must not start shaping reports. Keyed
  // by the id the server resolves — the template id, never the chat's
  // local id (a rule pushed to the server keeps its local id until the next
  // hydrate, and sending that is refused). The demo has no server: its own
  // ids are the ones it resolves.
  const agentRules = useMemo(
    () => agentRuleSources(chatRuleOptions(state, 'agent'), { localIds: Boolean(demo) }),
    [demo, state],
  )
  // The transcript names a rule the way its pill did: by its title.
  const ruleTitles = useMemo(
    () => Object.fromEntries(agentRules.map((rule) => [rule.id, rule.title])),
    [agentRules],
  )

  const canvasContext = useMemo<AgentCanvasContextValue>(
    () => ({
      clientOptions: demo ? null : clientOptions,
      collections,
      knowledgeDataSource,
      exportArtifact: control.exportArtifact,
      fileAssets: state.fileAssets,
      loadArtifact: control.loadArtifact,
      openCanvasView,
      saveRegistry,
      pollingRunIds: pollingRunIds ?? [],
      queueCanvasComment,
      canvasComments: canvasCommentQueue,
      canvasCommentEdit,
      clearCanvasCommentEdit: () => setCanvasCommentEdit(null),
      updateCanvasComment: (id: string, comment: string) =>
        setCanvasCommentQueue((current) =>
          current.map((draft) =>
            draft.id === id ? { ...draft, comment } : draft,
          )),
      renameArtifact: control.renameArtifact,
      adjacentTurns: isDesktop && transcriptReady ? sessionRuns : undefined,
      runs: state.agentRuns,
      saveArtifact: control.saveArtifact,
      sessionArtifacts: state.agentSessionArtifacts,
      sessionFileNames,
      workspaceId,
    }),
    [
      canvasCommentEdit,
      canvasCommentQueue,
      demo,
      clientOptions,
      collections,
      control,
      isDesktop,
      knowledgeDataSource,
      openCanvasView,
      sessionRuns,
      transcriptReady,
      pollingRunIds,
      saveRegistry,
      queueCanvasComment,
      sessionFileNames,
      state.agentRuns,
      state.agentSessionArtifacts,
      state.fileAssets,
      workspaceId,
    ],
  )

  // Follow-the-agent: the LATEST run of the selected session steers.
  const followTarget = useMemo(
    () => (latestRun ? routeAgentRunToView(latestRun) : null),
    [latestRun],
  )
  useCanvasFollow({
    canvas,
    // Follow default on; mobile default off — the canvas is a
    // full occluding overlay there and must never take over on its own.
    enabled: isDesktop,
    onAutoPin: () => dispatch({ pinned: true, type: 'setAgentCanvasPinned' }),
    openView: (descriptor) =>
      dispatch({ descriptor, source: 'agent', type: 'openAgentCanvasView' }),
    target: followTarget,
  })

  // Esc leaves focus mode (tabs replaced the overlay stack — closing a
  // tab is an explicit affordance, never a global key).
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return
      if (canvas.focus) {
        dispatch({ type: 'toggleAgentCanvasFocus' })
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [canvas.focus, dispatch])

  // One read of a single run, with the desk's key and workspace: the restart
  // and the transcript's whole question read it alike.
  const readRun = useCallback(
    (runId: string) => fetchResearchRun(runId, clientOptions ?? {}),
    [clientOptions],
  )

  const timelineActions = useMemo<AgentTimelineActions>(
    () => ({
      saveRegistry,
      exportOptions: demo ? null : clientOptions,
      answerClarification: demo
        ? demo.answerClarification
        : control.answerClarification,
      // Demo children never open gates. Their stop stays inside the demo runtime.
      answerChildClarification: control.answerChildClarification,
      cancelChildRun: demo ? demo.cancelChild : (parentRunId, childRunId) => {
        void control.cancelChildRun(parentRunId, childRunId).catch((error: unknown) => {
          console.error('Inqtrix: a subtask could not be stopped.', error)
        })
      },
      decideApproval: demo ? demo.decideApproval : control.decideApproval,
      decideChildApproval: control.decideChildApproval,
      onCancelRun: demo
        ? (runId) => demo.cancel(runId)
        : (runId) => {
          if (canEditAgentRun(state.agentRuns[runId])) void cancelRun(runId)
        },
      // The ordinary send starts the new run, with every check a run meets. A
      // question that cannot be read in full is not put back cut, and a draft
      // in the input is only replaced on the user's word.
      onRestartRun: (run) => {
        const version = readDraftVersion()
        void questionToAskAgain(run, readRun).then(
          (question) => {
            if (destinationRef.current !== destination) return
            if (version !== readDraftVersion() || hasUnsentAgentDraft(draftQuestion, composerDraft) || restartChoice(draftQuestion, question) === 'ask') {
              setRestartNotice({ kind: 'replace', question, runId: run.runId })
              return
            }
            setRestartNotice(null)
            onDraftQuestionChange(question)
            setComposerFocusRequest((count) => count + 1)
          },
          () => setRestartNotice({ kind: 'read_failed', runId: run.runId }),
        )
      },
      readRun,
      // The run's own event route, one keyset page after a sequence: the
      // steps the bound of the log hid.
      readRunEvents: (runId, after) => fetchRunEventsPage(
        `/v1/runs/${encodeURIComponent(runId)}/events`,
        after,
        clientOptions ?? {},
      ),
      restartNotice,
      onConfirmRestart: () => {
        if (restartNotice?.kind !== 'replace' || destinationRef.current !== destination) return
        setRestartNotice(null)
        onDraftQuestionChange(restartNotice.question)
        setComposerFocusRequest((count) => count + 1)
      },
      onDismissRestart: () => setRestartNotice(null),
      onOpenCanvas: openCanvasView,
      // Inline chip diff: resolve the CURRENT anchor before the
      // revision fetch — the timeline's runId can be stale.
      loadArtifactRevision: (runId, artifactId, revision) =>
        control.loadArtifact(
          resolveAgentArtifact(
            state.agentRuns,
            state.agentSessionArtifacts,
            { artifactId, runId },
          ).runId,
          artifactId,
          revision,
        ),
    }),
    [
      cancelRun,
      saveRegistry,
      clientOptions,
      control,
      demo,
      readDraftVersion,
      composerDraft,
      destination,
      draftQuestion,
      onDraftQuestionChange,
      openCanvasView,
      readRun,
      restartNotice,
      state.agentRuns,
      state.agentSessionArtifacts,
    ],
  )

  const handleSubmit = useCallback(
    async ({
      autonomy,
      collectionIds,
      tier,
      documentId,
      knowledgeScope,
      knowledgeSwitch: submitKnowledgeSwitch,
      question,
      responseForm,
      skillIds,
      sourcePolicy: submitSourcePolicy,
    }: AgentComposerSubmit, current: () => boolean) => {
      if (runningRun && !canEditAgentRun(runningRun)) return false
      const attached = canvasCommentQueue[0]?.artifactId ?? pinnedCanvasArtifactId
      const revisions = await saveRegistry.flushAll()
      if (attached && saveRegistry.hasDraft(attached)) {
        setBlockedDocument(attached)
        return false
      }
      setBlockedDocument(null)
      if (destinationRef.current !== destination || !current()) return false
      if (latestTarget.current !== targetKey) return false
      const gate = answerMode && runningRun ? pendingGate(runningRun) : null
      if (gate?.kind === 'clarification') {
        await timelineActions.answerClarification(
          runningRun!.runId,
          gate.clarification.clarificationId,
          { answer: question },
        )
        return current()
      }
      // A child's clarification absorbs the send the same way — the
      // answer routes to the child run, the echo to the parent record.
      if (gate?.kind === 'child_clarification') {
        await timelineActions.answerChildClarification(
          runningRun!.runId,
          gate.childRunId,
          gate.clarification.clarificationId,
          { answer: question },
        )
        return current()
      }
      if (runningRun && (!delivery || !activeRoot || !inboxSession || inputReason(question))) return false
      let sessionId = state.selectedAgentSessionId
      const selectedSession = sessionId
        ? state.agentSessions[sessionId]
        : undefined
      // A Deep Research starts only with the first question of a session. It
      // goes at least "Gründlich", searches the web and writes its report as
      // a document.
      const research = startMode() === 'research' && (selectedSession?.runIds.length ?? 0) === 0
      if ((research && !tier) || (checkpoint && !budgetCheckpoint && (!delivery || delivery === 'next_turn'))) return false
      const runSourcePolicy = research ? { ...submitSourcePolicy, web: 'available' as const } : submitSourcePolicy
      const runResponseForm = research ? 'canvas' : responseForm
      if (!sessionId || !selectedSession || selectedSession.persistable === false) {
        // A shared-run view is read-only session scaffolding. A recipient's
        // new run starts in their own syncable session and never sends the
        // derived view id back through the run/session persistence surfaces.
        const now = new Date().toISOString()
        const candidate: AgentSessionRecord = {
          id: createProjectEntityId('agent-session'),
          title: question.trim().slice(0, 80),
          titleSource: 'initial', titleRevision: 0,
          groupId: null,
          createdAt: now,
          updatedAt: now,
          runIds: [],
          sourcePolicy: runSourcePolicy,
          modelSelection: normalizeAgentModelSelection({ ...agentModelSelection, effort: null }) ?? undefined,
          ...(research ? { kind: 'deep-research' as const } : {}),
          // The switch as the message leaves it (a trailing `/knowledge`
          // included) rides the submission, so no stale draft is read here.
          knowledgeSwitch: submitKnowledgeSwitch,
        }
        sessionId = candidate.id
        if (demo) {
          dispatch({ session: candidate, type: 'createAgentSession' })
        } else if (!await persistAgentSession(candidate)) {
          // The rail receives the hook's visible sync error. Crucially, no
          // local session and no run carrying an unconfirmed id exist.
          return false
        }
        if (!current() || (destinationRef.current !== destination && destinationRef.current !== sessionId)) return false
        onFirstQuestionBound(candidate)
      } else if (research) {
        dispatch({ sessionId, type: 'markAgentSessionDeepResearch' })
      }
      // Single-document channel: comments bind it; a mention pin
      // travels only with an empty queue. The pin's revision is the
      // index's CURRENT one at submission (snapshot semantics).
      const pinnedMeta = attached ? state.agentSessionArtifacts[sessionId]?.byId[attached] : null
      const confirmed = attached ? revisions.get(attached) : undefined
      const pin = pinnedMeta ? {
        artifactId: pinnedMeta.artifactId,
        revision: Math.max(pinnedMeta.revision, confirmed ?? 0),
      } : null
      const canvasSubmitContext = canvasContextFromSelection(canvasCommentQueue, pin, confirmed)
      // A receipt consumes only what this version of the draft carried.
      // An edit while awaiting the server belongs to a later submission.
      const settleSubmittedAttachments = (accepted: boolean) => {
        if (!current()) return
        setCanvasCommentQueue((current) => settleCanvasQueueAfterSubmit(current, accepted))
        setSelectedRuleIds((current) => settleRuleIdsAfterSubmit(current, accepted))
        if (!accepted) return
        setCheckpoint(undefined)
        setSelectedSkillIds([])
        setPinnedCanvasArtifactId(null)
        setReportIds([])
      }
      const overrides = {
        ...agentOverridesFromSelection(tier, agentModelSelection.tier, agentModelSelection.model),
        budgetCheckpoint,
      }
      if (delivery && activeRoot && inboxSession) {
        const message: SendAgentInput = {
          client_key: inputKey(), target_run_id: activeRoot, delivery, text: question,
          source_refs: pin ? [{ kind: 'canvas', id: pin.artifactId, revision: pin.revision }] : [],
          options: delivery === 'next_turn' ? agentRunOptions({
            agentOverrides: overrides, autonomy, collectionIds, knowledgeScope, locale,
            responseForm: runResponseForm, sourcePolicy: runSourcePolicy, stack: chosenStack,
          }) : undefined,
        }
        const accepted = await inbox.send(message, readDraftVersion())
        if (!accepted || !current() || destinationRef.current !== destination) return false
        if (delivery === 'next_turn') setCheckpoint(undefined)
        if (pinnedMeta) setPinnedCanvasArtifactId(null)
        transcriptScroll.scrollToBottom()
        return true
      }
      const ruleIds = ruleIdsForSubmit(selectedRuleIds)
      if (demo) {
        demo.submit({
          agentTier: tier ?? 'standard',
          budgetCheckpoint,
          autonomy,
          question,
          research,
          responseForm: runResponseForm,
          ruleIds,
          sessionId,
          sourcePolicy: runSourcePolicy,
          modelSelection: agentModelSelection,
        })
        if (shouldRequestAgentTitle(selectedSession)) {
          dispatch({ type: 'requestSessionTitle', kind: 'agent', id: sessionId, question, language: locale, stack: chosenStack ?? null })
        }
        // The demo twin accepts every submission it is handed.
        settleSubmittedAttachments(true)
        if (research) leaveForResearch(dispatch, sessionId)
        return true
      }
      // ONE consumption policy (tested): settled after the server answered
      // — a refused send keeps every comment and every rule for the retry.
      const summary = await sendThenSettle(
        () => submitRun(agentRunRequest({
          agentOverrides: overrides,
          autonomy,
          canvasContext: canvasSubmitContext,
          collectionIds,
          documentId,
          knowledgeScope,
          locale,
          question,
          reportIds,
          responseForm: runResponseForm,
          ruleIds,
          sessionId,
          skillIds,
          sourcePolicy: runSourcePolicy,
          stack: chosenStack,
        })),
        settleSubmittedAttachments,
      )
      if (!summary || !current()) return false
      if (shouldRequestAgentTitle(selectedSession)) {
        dispatch({ type: 'requestSessionTitle', kind: 'agent', id: sessionId, question, language: locale, stack: chosenStack ?? null })
      }
      setResetIn(null)
      if (research) {
        leaveForResearch(dispatch, sessionId)
        return true
      }
      // Sending is an explicit user action: it always lands at the
      // bottom, exactly like the chat composer. Without it the own
      // question appears below the fold and the run looks like it
      // never started.
      transcriptScroll.scrollToBottom()
      return true
    },
    [
      checkpoint, setCheckpoint, budgetCheckpoint,
      activeRoot, answerMode, delivery, inbox, inboxSession, inputReason, readDraftVersion, saveRegistry, targetKey,
      // canvasCommentQueue belongs in these deps: without it the submit
      // closes over a pre-add queue snapshot. The attachment reads are
      // inputs like every other value this callback reads.
      canvasCommentQueue,
      locale,
      chosenStack,
      demo,
      dispatch,
      destination,
      onFirstQuestionBound,
      persistAgentSession,
      pinnedCanvasArtifactId,
      reportIds,
      runningRun,
      selectedRuleIds,
      setCanvasCommentQueue,
      setPinnedCanvasArtifactId,
      setReportIds,
      setSelectedRuleIds,
      setSelectedSkillIds,
      transcriptScroll,
      state.agentSessionArtifacts,
      state.agentSessions,
      state.selectedAgentSessionId,
      agentModelSelection,
      submitRun,
      timelineActions,
    ],
  )

  // Sending waits until the selected session is the one on screen; typing
  // never waits. The send then runs with the handler of that render.
  const [sendGate] = useState(createReadyGate)
  useLayoutEffect(() => () => sendGate.update({ key: null, pending: false, failed: true }), [sendGate])
  useEffect(() => {
    sendGate.update({
      failed: false,
      key: selectedSession?.id ?? null,
      pending: composerAvailability.sendWaits,
    })
  }, [composerAvailability.sendWaits, selectedSession?.id, sendGate])
  const handleSubmitRef = useRef(handleSubmit)
  handleSubmitRef.current = handleSubmit
  const submitWhenShown = useCallback(async (submission: AgentComposerSubmit) => {
    const version = readDraftVersion()
    const intended = latestTarget.current
    const current = () => readDraftVersion() === version
    if (!intended || await sendGate.wait() !== 'ready' || destinationRef.current !== destination
      || !current() || latestTarget.current !== intended) return false
    return handleSubmitRef.current(submission, current)
  }, [destination, readDraftVersion, sendGate])

  // A new session appears once the server confirmed it (no phantom session
  // id can reach a run); until then the button shows that it is on its way.
  const [creatingSession, setCreatingSession] = useState(false)
  const creatingSessionRef = useRef(false)

  const createSession = useCallback(() => {
    const now = new Date().toISOString()
    const session: AgentSessionRecord = {
      id: createProjectEntityId('agent-session'),
      title: t.agent.sessions.create,
      titleSource: 'initial', titleRevision: 0,
      groupId: null,
      createdAt: now,
      updatedAt: now,
      runIds: [],
      sourcePolicy: { ...DEFAULT_AGENT_SOURCE_POLICY },
    }
    if (demo) {
      dispatch({ session, type: 'createAgentSession' })
      return
    }
    startExclusive(creatingSessionRef, () => persistAgentSession(session), setCreatingSession)
  }, [demo, dispatch, persistAgentSession, t])

  // Opening the panel shows the tab the user left, else the session's
  // latest run; a session without a run gets the canvas's own empty state.
  const openCanvas = useCallback(() => {
    const descriptor = activeCanvasView(canvas) ?? fallbackCanvasDescriptor(latestRun)
    if (descriptor) {
      dispatch({ descriptor, source: 'user', type: 'openAgentCanvasView' })
    } else {
      dispatch({ type: 'openAgentCanvas' })
    }
  }, [canvas, dispatch, latestRun])

  const canvasMotion = useAnimatedResizablePanelCollapse({
    expanded: canvas.open,
    expandedSize: canvasPanelSize,
    reduceMotion,
  })

  const canvasLabelFor = useCallback(
    (descriptor: CanvasViewDescriptor): string => {
      if (descriptor.view === 'document') {
        // Anchor-independent resolution: the raw descriptor run is a
        // possibly stale anchor — resolving it gives a chip-opened,
        // re-anchored document its own name instead of the generic
        // document label.
        const { artifact } = resolveAgentArtifact(
          state.agentRuns,
          state.agentSessionArtifacts,
          descriptor,
        )
        return (
          sessionFileNames[descriptor.artifactId]
          || artifact?.title
          || t.agent.canvas.views.document
        )
      }
      if (descriptor.view === 'diff') {
        const base = sessionFileNames[descriptor.artifactId]
          || t.agent.canvas.views.diff
        return (
          `${base} · r${descriptor.fromRevision}`
          + `→r${descriptor.toRevision}`
        )
      }
      if (descriptor.view === 'evidence') {
        return `${t.agent.canvas.views.evidence} ${descriptor.label}`
      }
      return t.agent.canvas.views[descriptor.view]
    },
    [sessionFileNames, state.agentRuns, state.agentSessionArtifacts, t],
  )

  // "+ New session" sits in the frame's sidebar and corner.
  useFrameNewAction({ pending: creatingSession, run: createSession })

  // The report pill surfaces the run's document artifact — a stored
  // mission run's `memo` OR a kernel `deliverable` (a kernel run writes
  // the latter, so a memo-only check would leave a finished kernel
  // document unreachable from the composer).
  // The session index is the anchor-independent SSOT: a document's
  // run_id moves to the newest updating run, so latestRun-only lookups
  // lose documents that older turns produced. latestRun stays the live
  // fallback while the index has not loaded yet.
  const sessionArtifactIndex = selectedSession
    ? state.agentSessionArtifacts[selectedSession.id]
    : undefined
  const sessionDocuments = (sessionArtifactIndex?.order ?? [])
    .map((artifactId) => sessionArtifactIndex!.byId[artifactId])
    .filter((meta) => meta.kind === 'memo' || meta.kind === 'deliverable')
  const reportArtifactId =
    sessionDocuments[0]?.artifactId
    ?? latestRun?.artifactOrder.find((artifactId) => {
      const kind = latestRun.artifacts[artifactId]?.kind
      return kind === 'memo' || kind === 'deliverable'
    })
    ?? null
  const reportRunId =
    sessionDocuments[0]?.runId ?? latestRun?.runId ?? null
  // Context pills: one tap from the composer to the live
  // canvas surface; the pulsing dot marks the live one.
  const pills = (runningRun || reportArtifactId) && (
    <div className="mx-auto mb-1.5 flex max-w-5xl flex-wrap items-center gap-1.5">
      {runningRun && (
        <button
          className="inline-flex h-control-sm items-center gap-1.5 rounded-full border border-brand/20 bg-brand-subtle px-2.5 t-hint font-semibold text-brand transition-colors hover:bg-brand-subtle/80 inqtrix-focus"
          onClick={() =>
            openCanvasView({ runId: runningRun.runId, view: 'run' })}
          type="button"
        >
          <span
            aria-hidden="true"
            className={cn(
              'size-1.5 rounded-full bg-brand',
              !reduceMotion && 'inqtrix-running-dot',
            )}
          />
          {t.agent.pills.followExecution}
        </button>
      )}
      {reportArtifactId && reportRunId && (
        <button
          className="inline-flex h-control-sm items-center gap-1.5 rounded-full border border-border bg-surface px-2.5 t-hint font-semibold text-muted-foreground transition-colors hover:text-foreground inqtrix-focus"
          onClick={() => {
            openCanvasView({
              artifactId: reportArtifactId,
              runId: reportRunId,
              view: 'document',
            })
          }}
          type="button"
        >
          <FileText aria-hidden="true" className="size-3" />
          {t.agent.pills.viewReport}
        </button>
      )}
    </div>
  )

  function sendHeldOrder(row: AgentInputReceipt) {
    if (!row.target_run_id || !limits) return
    const knowledgeScope = knowledgeScopeForSubmit({ collectionIds: selectedCollectionIds, knowledgeSwitch })
    return inbox.send({
      client_key: inputKey(), delivery: 'next_turn', target_run_id: row.target_run_id,
      text: row.text, replaces_input_id: row.input_id,
      source_refs: row.source_refs.map(({ artifact_id, revision }) => ({ kind: 'canvas', id: artifact_id, revision })),
      options: agentRunOptions({
        autonomy: selectedAutonomy, stack: chosenStack, locale, responseForm, knowledgeScope,
        collectionIds: selectedCollectionIds,
        agentOverrides: agentOverridesFromSelection(effectiveTier, agentModelSelection.tier, agentModelSelection.model),
        sourcePolicy: { ...sourcePolicy, knowledge: knowledgePolicyForScope(knowledgeScope) },
      }),
    })
  }

  const receipts = useMemo(() => {
    const groups = new Map<string | null, AgentInputReceipt[]>()
    const visible = new Set(sessionRuns.map((run) => run.runId))
    for (const row of inbox.rows) {
      if (row.state === 'cancelled') continue
      // The new run already shows its own assignment. Keep unresolved deliveries visible.
      if (row.followup_run_id && visible.has(row.followup_run_id) && !row.hold_reason) continue
      const id = row.target_run_id && visible.has(row.target_run_id) ? row.target_run_id : null
      if (!groups.has(id)) groups.set(id, [])
      groups.get(id)!.push(row)
    }
    return groups
  }, [inbox.rows, sessionRuns])
  const detached = receipts.get(null)
  const detachedInputs = detached && (
    <section className="mx-auto mb-2 grid max-h-48 w-full max-w-5xl gap-2 overflow-auto" aria-label={inputLabels.detached}>
      <p className="t-meta-sm text-muted-foreground">{inputLabels.detached}</p>
      {detached.map((row) => <InputReceipt key={row.input_id} row={row} inbox={inbox} />)}
    </section>
  )
  const starting = sessionRuns.length === 0 && !centerLoading
  const suggestions = [
    { example: t.agent.empty.exampleWeb, Icon: Globe2, label: t.agent.empty.suggestWeb },
    { example: t.agent.empty.exampleKnowledge, Icon: BookOpen, label: t.agent.empty.suggestKnowledge },
    { example: t.agent.empty.exampleDocument, Icon: FileText, label: t.agent.empty.suggestDocument },
  ]
  const origin = awayFromDraft?.id ? state.agentSessions[awayFromDraft.id] : null
  const composer = awayFromDraft ? (
    <div className="mx-auto grid max-w-3xl gap-2 rounded-xl border border-border bg-card p-3">
      <p className="t-list" role="status">
        {t.agent.composer.heldDraft.replace('{title}', () => awayFromDraft.title || t.navigation.agent)}
      </p>
      <div className="max-h-40 select-text overflow-y-auto whitespace-pre-wrap break-words text-sm">
        {(draftDoc && composerTextFromDoc(draftDoc, true)) || draftQuestion}
        {canvasCommentQueue.map((entry) => <p key={entry.id}>{entry.comment}</p>)}
      </div>
      <div className="flex flex-wrap gap-1">
        {(!awayFromDraft.id || (origin && !origin.deletion)) && (
          <Button onClick={() => dispatch({ sessionId: awayFromDraft.id, type: 'selectAgentSession' })} size="sm" type="button" variant="outline">
            {t.agent.composer.resumeDraft}
          </Button>
        )}
        <Button onClick={onDiscardDraft} size="sm" type="button" variant="ghost">
          {t.agent.composer.discardDraft}
        </Button>
      </div>
    </div>
  ) : (
    <>
      {starting && (
        <div className="mb-4 flex flex-col items-center gap-3 text-center">
          <BrandMark className="h-control w-control text-brand" />
          <h2 className="t-display text-pretty text-foreground">
            {startsResearch ? t.deepResearch.startTitle : t.agent.empty.title}
          </h2>
          {startsResearch && <p className="max-w-md t-meta text-muted-foreground">{t.deepResearch.startSubtitle}</p>}
          <StartSwitch available={researchOptions ? researchOptions.length > 0 : undefined} />
        </div>
      )}
      <AgentComposer
        starting={starting}
        answerMode={answerMode}
        questionOpen={!!answerKey}
        delivery={delivery}
        onFollowupChange={changeFollowup}
        canFollowup={!!activeRoot && !stale && !answerKey && !!runningRun && canEditAgentRun(runningRun)}
        sendBlocked={!!invalidCheckpoint || (startsResearch && !effectiveTier) || stale || !!inputReasonText || !!inbox.pending || inbox.busy}
        sendLabel={answerMode ? inputLabels.sendAnswer : delivery === 'next_step' ? inputLabels.sendHint
          : delivery === 'next_turn' ? inputLabels.sendOrder : undefined}
        inputNotice={stale && bound ? (
          <div className="mb-1 flex flex-wrap items-center gap-2 t-hint text-muted-foreground" role="status">
            {heldForAnswer ? inputLabels.heldForAnswer : inputLabels.stale}
            <button type="button" className="inqtrix-focus text-brand hover:underline"
              onClick={() => setTarget(answerKey ? { run: runningRun?.runId, question: answerKey, kind: 'answer' }
                : activeRoot ? { kind: 'next_step', run: activeRoot } : { kind: 'manual' })}>
              {answerKey ? inputLabels.useAnswer : runningRun ? inputLabels.choose : inputLabels.retarget}
            </button>
          </div>
        ) : delivery && (inputReasonText || !inbox.writable) ? (
          <div className="mb-1 t-hint text-warning" data-testid="agent-input-guidance" role="status">
            {inputReasonText && <p>{inputReasonText}</p>}
            {!inbox.writable && <p>{inputLabels.storage}</p>}
          </div>
        ) : null}
        autonomy={selectedAutonomy}
        autonomyModes={autonomyModes}
        canvasComments={canvasCommentQueue}
        canvasDocuments={canvasDocumentOptions}
        pinnedCanvasDocumentId={pinnedCanvasArtifactId}
        onPinnedCanvasDocumentChange={setPinnedCanvasArtifactId}
        collections={collections}
        reportOptions={attachableReports}
        reportCatalog={knownReports}
        reportIds={reportIds}
        reportIdsMax={reportLimit}
        onReportIdsChange={setReportIds}
        ruleOptions={agentRules}
        selectedRuleIds={selectedRuleIds}
        onSelectedRuleIdsChange={setSelectedRuleIds}
        ruleIdsMax={reportRuleLimit}
        ruleComposedCharsMax={reportComposedLimit}
        onOpenPromptLibrary={() => dispatch({ type: 'setActiveView', view: 'prompt-library' })}
        disabled={composerAvailability.disabled}
        documents={documents}
        draftDoc={draftDoc}
        draftQuestion={draftQuestion}
        focusRequest={composerFocusRequest}
        onDraftDocChange={setDraftDoc}
        tierTitle={startsResearch ? t.deepResearch.depthLabel : undefined}
        tierMode={effectiveTier}
        tiers={offeredTiers}
        onTierModeChange={onTierChange}
        memoryEnabled={memoryEnabled}
        modelPicker={modelPicker}
        notice={
          agentRuns === 'unavailable'
            ? (kernelReason
              ? (t.agent.overview.kernelReasons as Record<string, string>)[kernelReason]
              : undefined) ?? t.agent.composer.notAvailable
            : runningRun && !canEditAgentRun(runningRun)
              ? t.sharing.sharedViewOnly
              : invalidCheckpoint ? t.agent.overview.checkpointInvalid
                : resetIn === (destination ?? '') ? t.agent.composer.modelReset : null
        }
        onAutonomyChange={onAutonomyChange}
        onDraftQuestionChange={(text) => {
          if (!text.trim() && target.kind !== 'next_turn') setTarget(undefined)
          else if (!bound && (activeRoot || answerMode || (!runningRun && selectedSession))) setTarget(target)
          onDraftQuestionChange(text)
        }}
        onEditCanvasComment={(id) => {
          const draft = canvasCommentQueue.find((item) => item.id === id)
          if (!draft) return
          // Focus the document, then hand the draft to its view.
          const anchorRunId = selectedSession
            ? state.agentSessionArtifacts[selectedSession.id]
              ?.byId[draft.artifactId]?.runId
            : undefined
          openCanvasView({
            artifactId: draft.artifactId,
            runId: anchorRunId ?? latestRun?.runId ?? '',
            view: 'document',
          })
          setCanvasCommentEdit(draft)
        }}
        onRemoveCanvasComment={(id) =>
          setCanvasCommentQueue((current) =>
            current.filter((item) => item.id !== id))}
        onSelectedCollectionIdsChange={onSelectedCollectionIdsChange}
        onSelectedDocumentIdChange={onSelectedDocumentIdChange}
        onStop={() => {
          if (!runningRun || !canEditAgentRun(runningRun)) return
          if (demo) demo.cancel(runningRun.runId)
          else void cancelRun(runningRun.runId)
        }}
        onResponseFormChange={setResponseForm}
        onSelectedSkillIdsChange={setSelectedSkillIds}
        onSourcePolicyChange={handleSourcePolicyChange}
        knowledgeSwitch={knowledgeSwitch}
        onKnowledgeSwitchChange={handleKnowledgeSwitchChange}
        submitError={blockedDocument && blockedDocument === (canvasCommentQueue[0]?.artifactId ?? pinnedCanvasArtifactId)
          && saveRegistry.hasDraft(blockedDocument) ? t.agent.canvas.saveBeforeSend : submitError}
        onSubmit={submitWhenShown}
        checkpoint={configuringRun && tierLimits ? close => (
          <Checkpoint draft={checkpoint} limits={tierLimits} priced={priced} onChange={setCheckpoint} onClose={close} />
        ) : undefined}
        overview={overview}
        responseForm={responseForm}
        running={Boolean(runningRun)}
        selectedCollectionIds={delivery === 'next_step' ? [] : selectedCollectionIds}
        selectedDocumentId={selectedDocumentId}
        selectedSkillIds={selectedSkillIds}
        statusExecution={delivery === 'next_turn' ? null : statusExecution}
        statusChildRuns={runningRun?.children}
        sourcePolicy={sourcePolicy}
        sourceAvailability={sourceAvailability}
        maxAttachedSkills={agentBlock?.skills?.max_attached ?? 3}
        slashSkills={slashSkills}
      />
      {starting && (
        <>
          {!startsResearch && (
            <div className={cn('mt-4 flex flex-wrap justify-center gap-1', draftQuestion.trim() && 'invisible')}>
              {suggestions.map(({ example, Icon, label }) => (
                <button
                  aria-label={`${label} · ${example}`}
                  className="inline-flex min-h-control items-center gap-1.5 rounded-full px-3 py-1.5 t-meta text-muted-foreground transition-colors hover:bg-accent hover:text-foreground inqtrix-focus"
                  key={example}
                  title={example}
                  onClick={() => {
                    onDraftQuestionChange(example)
                    setComposerFocusRequest((count) => count + 1)
                  }}
                  type="button"
                >
                  <Icon aria-hidden className="icon-sm" />
                  {label}
                </button>
              ))}
            </div>
          )}
          <ComposerDisclosureHint className="mt-4 text-center" />
        </>
      )}
    </>
  )

  const timeline = (
    <div data-command-boundary className="inqtrix-contained-panel flex h-full min-h-0 min-w-0 flex-1 flex-col">
      <header
        aria-busy={surfaceTransitioning || undefined}
        className="inqtrix-frame-lead z-10 flex inqtrix-panel-header shrink-0 items-center justify-between gap-2 border-b border-border bg-background pe-3"
        data-agent-surface-transitioning={surfaceTransitioning || undefined}
      >
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <h1 className="truncate t-section text-foreground">
            {committedSessionTitle}
          </h1>
        </div>
        {sessionRuns.length > 0 && (
          <span className="me-2 shrink-0 t-meta text-muted-foreground" title={t.aiTransparency.firstInteraction}>
            {t.agent.composer.aiReminder}
          </span>
        )}
        <span inert={surfaceTransitioning || undefined}>
          <PanelToggle
            collapseLabel={t.agent.canvas.title}
            controlsId={CANVAS_PANEL_ID}
            expandLabel={t.agent.canvas.title}
            expanded={canvas.open}
            onToggle={(next) => {
              if (next) openCanvas()
              else dispatch({ type: 'closeAgentCanvas' })
            }}
            side="right"
          />
        </span>
      </header>
      <StructuralLoadBoundary
        className={starting ? 'h-0 shrink-0 overflow-hidden' : 'min-h-0 flex-1'}
        fallback={(
          <div className="mx-auto flex min-h-0 w-full max-w-5xl flex-1 flex-col px-4 py-4 md:px-8">
            <ConversationSkeleton anchor="top" fill />
          </div>
        )}
        identity={agentRevealKey}
        onVisibilityChange={({ identity, visible }) => {
          if (!visible) return
          const next = requestedSessionByIdentityRef.current.get(identity)
          if (!next) return
          setCommittedSession((current) =>
            current.identity === identity
              && current.id === next.id
              && current.title === next.title
              ? current
              : { ...next, identity })
        }}
        phase={agentLoadPhase}
      >
        {/* overflow-anchor:none like the chat transcript: the browser's
            own scroll anchoring would fight the follow rule when async
            markdown grows above the viewport. */}
        <ScrollArea
          className="min-h-0 flex-1 [overflow-anchor:none]"
          ref={transcriptScrollAreaRef}
        >
        {/* Same content width as the chat mode's transcript (max-w-5xl)
            so questions and answers read at the SAME measure across
            desks — and flush with the composer below. */}
        <div className="mx-auto w-full max-w-5xl px-4 py-4 md:px-8">
          {centerLoading || starting ? null : (
            <div className="space-y-6">
              {detachedInputs}
              {sessionRuns.map((run) => (
                <AgentRunTurn
                  actions={timelineActions}
                  artifactNames={sessionFileNames}
                  inputs={receipts.get(run.runId)?.map((row) => (
                    <InputReceipt key={row.input_id} row={row} inbox={inbox}
                      waiting={run.status === 'waiting_for_children' ? inputLabels.waitingChild
                        : run.status === 'waiting_for_input' || run.status === 'waiting_for_approval' ? inputLabels.waiting : undefined}
                      replaceLimit={limits?.max_followup_characters}
                      replace={row.hold_reason === 'too_late' && run === latestRun && run.status === 'completed'
                        && !run.partialResult ? () => void sendHeldOrder(row) : undefined}
                    />
                  ))}
                  historical={runHistoryRef.current.runIds.has(run.runId)}
                  key={run.runId}
                  liveTextOff={run.snapshot?.execution?.live_text === false}
                  onHistoryOpen={transcriptScroll.pauseFollowing}
                  reviewOwed={reviewOwed(run.agentTier, tiers)}
                  ruleTitles={ruleTitles}
                  run={run}
                  transportDegraded={pollingRunIds?.includes(run.runId)}
                />
              ))}
            </div>
          )}
        </div>
        </ScrollArea>
      </StructuralLoadBoundary>
      <div
        data-command-boundary={starting || undefined}
        aria-busy={surfaceTransitioning || undefined}
        className={cn(
          'relative z-10 px-3 py-2 md:px-6',
          starting ? 'flex min-h-0 flex-1 flex-col overflow-y-auto' : 'flex max-h-[80%] min-h-0 flex-col',
        )}
      >
        {transcriptReady && sessionRuns.length > 0 && !transcriptScroll.following && (
          <Button
            aria-label={t.agent.timeline.toEnd}
            className="absolute bottom-full left-1/2 mb-2 -translate-x-1/2 rounded-full shadow-float agent-to-end"
            onClick={(event) => transcriptScroll.scrollToBottom(event.detail === 0)}
            size="icon"
            type="button"
            variant="outline"
          >
            <ArrowDown aria-hidden className="icon-md" />
          </Button>
        )}
        <div className={starting ? 'mx-auto my-auto w-full max-w-3xl py-5' : 'flex min-h-0 flex-col'}>
          <div className={starting ? undefined : 'min-h-0 overflow-y-auto'}>
            {pills}
            {starting && detachedInputs}
            <InputRecovery inbox={inbox} />
            <ComposerGateTray actions={timelineActions} run={runningRun} />
          </div>
          {composer}
        </div>
      </div>
    </div>
  )

  // The '+' menu aggregates SESSION-wide: the index carries every
  // document with its CURRENT anchor; before it loads, the latest run's
  // own artifacts are the honest fallback. The answer stays inline
  // (AgentAnswerBlock), never a tab.
  const menuDocuments: { artifactId: string; runId: string; title: string }[] =
    sessionDocuments.length > 0
      ? sessionDocuments.map((meta) => ({
        artifactId: meta.artifactId,
        runId: meta.runId,
        title: meta.title,
      }))
      : latestRun
        ? latestRun.artifactOrder
          .filter((artifactId) => {
            const kind = latestRun.artifacts[artifactId]?.kind
            return kind === 'memo' || kind === 'deliverable'
          })
          .map((artifactId) => ({
            artifactId,
            runId: latestRun.runId,
            title: latestRun.artifacts[artifactId]?.title ?? '',
          }))
        : []
  const addMenu = latestRun ? (
    <DropdownMenu modal={false}>
      <DropdownMenuTrigger asChild>
        <Button
          aria-label={t.agent.canvas.addTab}
          className="shrink-0"
          size="icon"
          type="button"
          variant="ghost"
        >
          <Plus className="size-3.5" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent
        align="start"
        className={optionMenuContentClassName}
        side="bottom"
        sideOffset={6}
      >
        <div className="py-1">
          <OptionMenuItem
            active={false}
            icon={Waypoints}
            label={t.agent.canvas.views.run}
            onSelect={() =>
              openCanvasView({ runId: latestRun.runId, view: 'run' })}
          />
          {menuDocuments.map((entry) => (
            <OptionMenuItem
              active={false}
              icon={FileText}
              key={entry.artifactId}
              label={sessionFileNames[entry.artifactId]
                || entry.title
                || t.agent.canvas.views.document}
              onSelect={() =>
                openCanvasView({
                  artifactId: entry.artifactId,
                  runId: entry.runId,
                  view: 'document',
                })}
            />
          ))}
          {sessionArtifactIndex?.error && (
            <p className="px-2.5 py-1 t-hint text-destructive/90">
              {sessionArtifactIndex.error}
            </p>
          )}
        </div>
      </DropdownMenuContent>
    </DropdownMenu>
  ) : undefined

  const canvasHost = (
    <AgentCanvasReactContext.Provider value={canvasContext}>
      <CanvasHost
        addMenu={addMenu}
        canvas={canvas}
      emptyState={
        <div className="flex h-full items-center justify-center px-6">
          <div className="text-center">
            <p className="t-card text-foreground">{t.agent.canvas.empty}</p>
            <p className="mt-1 t-meta text-muted-foreground">
              {t.agent.canvas.emptyHint}
            </p>
          </div>
        </div>
      }
      iconFor={canvasIconFor}
      labelFor={canvasLabelFor}
      labels={{
        close: t.agent.canvas.close,
        closeTab: t.agent.canvas.closeTab,
        tabOverflow: t.agent.canvas.tabOverflow,
        follow: t.agent.canvas.follow,
        pinTab: t.agent.canvas.pinTab,
        pinned: t.agent.canvas.pinned,
        previewTab: t.agent.canvas.previewTab,
        unpin: t.agent.canvas.unpin,
      }}
        onActivateTab={(key) =>
          dispatch({ key, type: 'activateAgentCanvasTab' })}
        onClose={() => dispatch({ type: 'closeAgentCanvas' })}
        onCloseTab={(key) => dispatch({ key, type: 'closeAgentCanvasTab' })}
        onPinTab={(key) => dispatch({ key, type: 'pinAgentCanvasTab' })}
        onSetPinned={(pinned) =>
          dispatch({ pinned, type: 'setAgentCanvasPinned' })}
        registry={AGENT_CANVAS_REGISTRY}
        working={Boolean(runningRun)}
      />
    </AgentCanvasReactContext.Provider>
  )

  const timelineAndCanvas = (
    <ResizablePanelGroup
      className="min-h-0 min-w-0 flex-1 overflow-hidden"
      elementRef={canvasMotion.groupRef}
      onLayoutChanged={(layout: Record<string, number>) => {
        const size = layout[CANVAS_PANEL_ID]
        if (
          canvas.open
          && !canvasMotion.isProgrammaticLayoutChange()
          && typeof size === 'number'
          && size > 0
        ) {
          onCanvasPanelSizeChange(size)
        }
      }}
      orientation="horizontal"
    >
      <ResizablePanel
        id={AGENT_TIMELINE_PANEL_ID}
        // Identity anchor — must stay unconditional so the timeline DOM
        // survives the desktop/mobile flip.
        key={AGENT_TIMELINE_PANEL_ID}
        minSize="32%"
      >
        {timeline}
      </ResizablePanel>
      {isDesktop && (
        <>
          <AnimatedResizableHandle expanded={canvas.open} />
          <ResizablePanel
            collapsible
            collapsedSize="0%"
            defaultSize={`${canvas.open ? canvasPanelSize : 0}%`}
            id={CANVAS_PANEL_ID}
            maxSize="62%"
            minSize={canvas.open ? '30%' : '0%'}
            panelRef={canvasMotion.panelRef}
          >
            <AnimatedPanelBody expanded={canvas.open} side="right">
              {canvasHost}
            </AnimatedPanelBody>
          </ResizablePanel>
        </>
      )}
    </ResizablePanelGroup>
  )

  return (
    <section className="flex h-full min-h-0 min-w-0 flex-col overflow-hidden bg-background">
      <div className="relative flex min-h-0 w-full flex-1 overflow-hidden bg-background">
        {timelineAndCanvas}
        {!isDesktop && (
          <ResponsiveSidePanel
            closeLabel={t.agent.canvas.title}
            controlsId={CANVAS_PANEL_ID}
            onOpenChange={(open) => {
              if (open) openCanvas()
              else dispatch({ type: 'closeAgentCanvas' })
            }}
            open={canvas.open}
            showHeader={false}
            side="right"
            title={t.agent.canvas.title}
          >
            {canvasHost}
          </ResponsiveSidePanel>
        )}
      </div>
    </section>
  )
}

/** Per-view tab glyphs for the canvas tab row (host stays agnostic). */
function canvasIconFor(descriptor: CanvasViewDescriptor): LucideIcon {
  switch (descriptor.view) {
    case 'run':
      return Waypoints
    case 'document':
      return FileText
    case 'evidence':
      return descriptor.label.startsWith('W') ? Globe2 : BookOpen
    case 'file':
      return Folder
    case 'diff':
      return Repeat2
  }
}

/** A Deep Research has started: its page under "Deep Research" follows it,
 * the Agent Desk holds it no longer, and the next new session starts a
 * conversation again. */
function leaveForResearch(dispatch: Dispatch<ResearchDeskAction>, sessionId: string) {
  setStartMode('conversation')
  openResearch(`agent:${sessionId}`)
  dispatch({ sessionId: null, type: 'selectAgentSession' })
  dispatch({ type: 'setActiveView', view: 'deep-research' })
}
