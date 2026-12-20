export type NodeModelResolution = {
  node?: string
  model?: string
  tier?: string
  effort?: string
  model_source?: string
  effort_source?: string
  requested_tier?: string
}

export type ChatModelTier = 'high' | 'mid' | 'fast'

/** A saved tier preference, where `''` means "no preference" and the
 * deployment default applies — the same thing the picker shows as its
 * server-default entry. Lives beside {@link ChatModelTier} rather than next to
 * its consumers because both the theme layer and the project layer need it,
 * and this module imports nothing. */
export type ModelTierPreference = '' | ChatModelTier

/** The report profile last picked in the research composer, where `''` means
 * no pick yet and the composer starts on its default. Lives here for the same
 * reason as {@link ModelTierPreference}. */
export type LastResearchProfile = '' | NonNullable<AgentOverrides['reportProfile']>

/** The Stufe last picked in the Agent Desk composer, where `''` means no pick
 * yet and the composer starts on the published default. */
export type LastAgentTier = '' | TierId

export type ChatModelOption = NodeModelResolution & {
  tier: ChatModelTier | string
}

export type ModelCardCategory = 'high' | 'mid' | 'fast'

export type ModelCard = {
  id: string
  display_name: string
  vendor: string
  category: ModelCardCategory
  speed: 'langsam' | 'mittel' | 'schnell'
  description: string
  context_window_tokens: number
  max_output_tokens: number
  reasoning_levels: string[]
  capabilities: string[]
  input_modalities: string[]
  knowledge_cutoff?: string | null
  pricing: { input_per_mtok: number; output_per_mtok: number }
}

export type ModelCatalogEntry = {
  model_id: string
  // null when the backend has no curated card for this id (degrade gracefully)
  card: ModelCard | null
}

export type InqtrixHealth = {
  status: 'ok' | 'degraded'
  auth_required: boolean
  /** Active auth mode; absent on older servers (then `auth_required`
   * implies `apikey`). `oidc` switches the UI to the SSO login;
   * `local` switches it to the credential form + owner setup; `gateway`
   * shows the state of the sign-in a gateway in front of Inqtrix made. */
  auth_mode?: 'none' | 'apikey' | 'oidc' | 'local' | 'gateway'
  model_tier?: ChatModelTier | ''
  report_profile?: string
  testing_mode?: boolean
  high_risk_score_threshold?: number
  /** App version of the server build; absent on older servers. */
  version?: string
  /** Server-side legal metadata. `copyright`, `notice` and
   * `warranty_notice` stay part of the contract for API consumers; the
   * licensing panel renders only `project`, `license` and `source_url`
   * (the attribution lives in NOTICE and this endpoint). */
  legal?: {
    copyright: string
    license: string
    notice: string
    project: string
    source_url: string
    warranty_notice?: string
  }
  /** AI-transparency metadata; absent on older servers. `marker` and
   * `producer` are locale-neutral machine tokens and are the values the
   * client writes into `data-ai-*` attributes and exported document
   * properties. The two disclosure sentences are English-only: user-facing
   * surfaces render the localized `t.aiTransparency.*` wording instead. */
  ai_disclosure?: {
    marker: string
    producer: string
    system_disclosure: string
    content_disclosure: string
  }
  llm: {
    provider: string
    status: 'ready' | 'unavailable'
  }
  search: {
    provider: string
    status: 'ready' | 'unavailable'
  }
}

export type InqtrixStackList = {
  default: string
  stacks: InqtrixStack[]
}

export type StackDiscoveryStatus = 'available' | 'unknown'

export type InqtrixStack = {
  name: string
  description?: string
  llm?: string
  search?: string
  ready: boolean
  models?: InqtrixStackModels
}

/** The models of one stack as `GET /v1/stacks` reports them: the one source of
 * model names, the picker catalog and the context window. */
export type InqtrixStackModels = {
  classify_model?: string
  evaluate_model?: string
  reasoning_model?: string
  search_model?: string
  node_models?: Record<string, NodeModelResolution>
  chat_model_options?: ChatModelOption[]
  models_catalog?: ModelCatalogEntry[]
  context_window_tokens?: number | null
}

export type ResearchRunMode =
  | 'agent_kernel'
  | 'direct_llm'
  | 'knowledge'
  | 'research'
  | 'workspace_agent'

export type ResearchRunMessage = {
  content: string
  role: 'assistant' | 'system' | 'user'
}

/** Scope filters for `mode: 'knowledge'` requests. Serialized to the
 * backend `knowledge_filters` body field. */
export type KnowledgeChatFilters = {
  collectionIds: string[]
  /** The Agent Desk session switch: every collection the signed-in user may
   * see, resolved and pinned by the server (`knowledge_filters.scope`). Only
   * meaningful with an empty `collectionIds`; chips always win. */
  scope?: 'all'
  topK?: number
  /** Surfaced-evidence count override (`final_k`). Omitted = the profile's
   * factor applies. Serialized to `knowledge_filters.final_k`. */
  finalK?: number
  /** Retrieval profile id (`schnell` | `standard` | `gruendlich` | `tief`). Omitted = server default. Valid ids come from the
   * capability manifest (`knowledge.profiles`), never a hardcoded list. */
  profile?: string
}

/** One entry of `capabilities.knowledge.profiles`. Each entry describes its effective stages. */
export type KnowledgeProfileManifestEntry = {
  id: string
  /** Multiplier on the request `top_k` for the FINAL surfaced-evidence count;
   * lets the client render the effective `final_k` per profile (only `tief`
   * raises it above 1.0). */
  final_k_factor?: number
  stages?: {
    rerank: boolean
    gate_rounds: number
    grounding: boolean
    vocabulary_bridge: boolean
    decompose: boolean
    report: boolean
  }
  degraded?: string[]
}

/** One retrieval hit from `POST /v1/knowledge/search`. */
export type KnowledgeSearchHit = {
  reference_id: string
  chunk_id: string
  document_id: string
  collection_id: string
  document_title: string
  chunk_index: number
  /** Original source evidence only; synthetic retrieval context is never sent. */
  excerpt: string
  page_number: number | null
  source_span: {
    start: number
    end: number
    offset_unit: 'utf8_byte'
    document_content_hash: string
  } | null
  revision_id: string | null
  generation_id: string | null
  provenance_status: 'verified_span' | 'legacy_unspanned'
  rank: number
  score: number
}

/** Bounded technical shortfall reported by the shared Knowledge retrieval
 * layer. It is evidence metadata, not a provider error: results may still be
 * useful, but the requested breadth was not fully filled. */
export type KnowledgeRetrievalDegradation = {
  reason: string
  retrieval_mode: string
  /** Retrieval stage at which the bounded shortfall occurred. */
  stage: string
  /** Candidate depth requested before final ranking/reranking. */
  requested_candidate_pool: number
  /** Active, verified candidates actually available to final ranking. */
  returned_candidate_pool: number
  /** Requested width of the final evidence set. */
  final_top_k: number
  /** True when the shallower candidate pool still filled final evidence. */
  final_evidence_complete: boolean
  /** Compatibility counters; these describe the final evidence outcome. */
  requested_top_k: number
  returned_hits: number
  candidate_cap: number | null
}

/** One warning from the synchronous Knowledge-search envelope. Known
 * retrieval degradations carry the bounded counters above; other warnings
 * (visibility filtering, legacy chunks) retain their server message and
 * optional count without being collapsed into a retrieval claim. */
export type KnowledgeSearchWarning = Partial<KnowledgeRetrievalDegradation> & {
  code: string
  /** Search envelopes carry the server's English API message, text-free
   * native run receipts omit it; the desk never renders it and localizes by
   * code alone. */
  message?: string
  count?: number
  filtered_ids?: string[]
  recommended_action?: string | null
}

export type KnowledgeSearchResponse = {
  data: KnowledgeSearchHit[]
  warnings: KnowledgeSearchWarning[]
}

/** Payload of `GET /v1/knowledge/documents/{id}/text` (document reader). */
export type KnowledgeDocumentText = {
  id: string
  collection_id: string
  title: string
  /** May contain `file_id` (original binary) when server-file ingested. */
  metadata: Record<string, unknown>
  chunk_count: number
  created_at: number
  text: string
}

export type EmbeddingCardInfo = {
  dims: number
  display_name: string
  id: string
  last_verified: string
  max_input_tokens: number
  multilingual: boolean
  pricing_input_per_mtok: number | null
  source_url: string
  vendor: string
}

export type EmbeddingCatalogEntry = {
  card: EmbeddingCardInfo | null
  model_id: string
}

/** One phase a workflow declares, as its manifest entry publishes it: the
 * text key of its three tenses (`<label_key>.upcoming|running|done`) and
 * whether a run may leave it out. */
export type WorkflowPhaseEntry = {
  phase_id: string
  label_key: string
  optional: boolean
}

export type AlgorithmManifestEntry = {
  display_name: string
  id: string
  supports_chat_completions?: boolean
  /** The phases its runs go through, in the order their list shows them;
   * absent on older servers. */
  phases?: WorkflowPhaseEntry[]
  [key: string]: unknown
}

/** Where one phase of a run stands, as a change of it (`phase.changed` in
 * its second version) and the run's snapshot (`phases`) say it. A stop of
 * the run ends the phase it stopped in `stopped`; `failed` is an error's. */
export type RunPhaseEntry = {
  phase_id: string
  state: 'active' | 'done' | 'failed' | 'skipped' | 'stopped'
  count?: number | null
  total?: number | null
  started_at?: number | null
  finished_at?: number | null
}

/** One operation as `capabilities.agent.tools` publishes it: its facts, and
 * how the interface shows it (the register in
 * `features/agent/presentation/operationDescriptors.ts` reads it). Every
 * entry names its operation; `tool` is null for an operation only the host
 * calls. */
export type AgentToolManifestEntry = {
  id: string
  tool: string | null
  version?: number
  summary?: string
  effect?: 'read' | 'write' | 'destructive'
  read_only?: boolean
  destructive?: boolean
  idempotent?: boolean
  label_key: string
  /** One of the glyphs of `ICON_KEYS`. */
  icon_key: string
  group_key: string
  gate_title_key: string
  gate_hint_key: string
  approval_row: string
  renderer_id: string
  timeline: 'row' | 'hidden'
  gate_context: string[]
  /** The stages and the unit a call's progress reports in, each stage with the
   * translation key of its words; null where the operation declares none.
   * Absent from older servers. */
  progress?: { stages: { stage_id: string; label_key: string }[]; unit: string | null } | null
  skill_restrictable: boolean
  always_gated: boolean
  /** Whether this server built the tool's plugin; absent in the snapshot. */
  available?: boolean
}

/** One run event type as `capabilities.events` publishes it from the
 * server's catalog (the register in
 * `features/agent/presentation/eventRenderers.ts` reads it). A type the
 * desk has no handler of its own for shows as `presentation` says, one row
 * per `entity_key`; a type the catalog does not name is not applied. */
export type RunEventCatalogEntry = {
  type: string
  owner: string
  durability: 'durable' | 'transient'
  /** The version of the type's payload model; a row records it as its own. */
  schema_version: number
  schema_hash: string
  /** The payload field the desk keeps one row per entity by, or none. */
  entity_key: string | null
  /** Whether a child run's event of the type crosses into its parent's log. */
  child_visible: boolean
  /** The fields that cross with it: a name, `group.key` for one key of a
   * group, `group.key=field` for a field placed in a group. */
  projected_fields: string[]
  presentation: {
    /** `step` and `notice` show a row; `control` and `hidden` none. */
    timeline: 'step' | 'notice' | 'control' | 'hidden'
    label_key: string | null
    detail_fields: string[]
  }
}

/** What ONE permission mode gates (`capabilities.agent.permission_modes`).
 * Generated server-side from the ENFORCING policy code (published ==
 * enforced) — the composer's run overview renders this verbatim and
 * never re-derives gating semantics client-side. */
export type AgentPermissionModeEntry = {
  /** Kernel tools that unconditionally gate in this mode. */
  kernel_gated_tools: string[]
  /** Kernel tools that gate conditionally (e.g. only UN-scoped search). */
  kernel_conditional_tools: string[]
  /** Kernel tools gated in EVERY mode (write effects). */
  kernel_always_gated: string[]
}

/** GET /v1/capabilities — feature discovery so the UI never hardcodes
 * which algorithms/backends a deployment offers. `null` from the hook
 * means the endpoint is absent (older backend) and every knowledge
 * affordance stays hidden. */
/** Why a composer source control is unavailable; the wire also carries
 * future values, so consumers compare against these and treat the rest as
 * "not set up". */
export type KnowledgeSourceReason = 'operator_disabled' | 'store_unreachable'

/** One composer source control as `/v1/capabilities` publishes it — the
 * single declaration the manifest type, the overview source and the demo
 * twin share. */
export type AgentSourceControl = {
  id: 'web' | 'knowledge'
  default: 'available' | 'disabled'
  available: boolean
  /** Absent on older servers and when available. */
  reason_code?: KnowledgeSourceReason | string | null
}

export type InqtrixCapabilities = {
  session_titles?: { enabled: boolean; available: boolean; model: string | null; reason: string | null; max_chars: number; max_words: number }
  algorithms: AlgorithmManifestEntry[]
  /** The run event contract the server speaks (see `eventContract.ts`).
   * Absent on older servers: then nothing is compared. */
  event_contract_version?: number
  /** Every run event type of the server's catalog. Absent on older servers. */
  events?: RunEventCatalogEntry[]
  features: {
    embedding_provider: boolean
    knowledge: boolean
    /** Whether GET /v1/stacks exists; only the multi-stack factory mounts it. */
    multi_stack: boolean
    openapi: boolean
    [key: string]: boolean
  }
  /** Additive operator-facing module state. `features.*` remains the simple
   * runtime gate; this map distinguishes deliberately disabled modules from
   * configured infrastructure that is currently degraded. */
  feature_status?: Record<string, {
    available: boolean
    configured: boolean
    reason_code: string | null
    state: 'enabled' | 'disabled' | 'degraded'
  }>
  collaboration?: {
    configured: boolean
    mode: string
    protocol_version: number
    schema_version: number
    service_available: boolean
    transport_path: string
  }
  files?: {
    max_file_bytes: number
  }
  knowledge?: {
    default_embedding_model: string
    default_top_k: number
    /** Hard ceiling on the FINAL evidence count (`final_k`); bounds the
     * client's final_k override field. */
    evidence_k_max?: number
    embedding_catalog: EmbeddingCatalogEntry[]
    /** Selectable retrieval profiles; absent on backends without the
     * profile engine — the picker then stays hidden. */
    profiles?: KnowledgeProfileManifestEntry[]
    default_profile?: string
    /** Configured reranker provider id, shown in the run overview when the
     * rerank stage is active. */
    reranker_provider?: string
    /** Configured vector backend NAME (e.g. "qdrant") — a descriptive
     * label for retrieval-source displays, not a reachability claim. */
    vector_backend?: string
  }
  /** Effective server-side HTTP wait deadlines (seconds). The client derives
   * its own AbortController timeouts from these (server wait + margin) instead
   * of hardcoding them, so a raised server-side timeout is not silently capped
   * by the browser. Optional: absent on older backends -> client falls back. */
  timeouts?: {
    editor_wait_seconds: number
    chat_wait_seconds: number
    text_wait_seconds: number
    reasoning_operation_seconds?: number
    editor_operation_seconds?: number
    search_operation_seconds?: number
    claim_extract_operation_seconds?: number
    research_run_seconds?: number
    max_attempts?: number
  }
  /** Workspace-agent limits + vocabulary. Absent on backends without
   * the agent platform -> the Agent Desk stays hidden. */
  agent?: {
    inputs?: import('@/features/agent/types').AgentInputLimits
    autonomy_modes: string[]
    default_autonomy: string
    /** The desk's mode: `agent_kernel` once the kernel registered, `null`
     * when it did not (the reason is `feature_status.agent_kernel`). */
    default_mode?: string | null
    /** Two-mode UI presets: the composer
     * shows Ask/Auto mapped onto the unchanged wire vocabulary.
     * Absent on older servers -> legacy three-way control. */
    mode_presets?: { id: string; autonomy: string }[]
    tiers?: AgentTierCapability[]
    default_tier?: TierId
    /** True republishes the legacy three-way control (incl. strict). */
    advanced_autonomy?: boolean
    /** Result requirement limits: published == enforced, so the
     * composer renders the server's own numbers instead of a second copy
     * that can drift out of agreement with it. Absent on older servers ->
     * no pre-check, and the composer says so. */
    report_requirement?: {
      /** Counts DISTINCT rules. */
      max_rules: number
      /** Ceiling of the composed requirement, checked before the submit
       * against each template's published `composed_chars`. No fallback:
       * a server that publishes none is not pre-checked (visibly). */
      max_composed_chars?: number
    }
    /** How many research reports one run may carry (published ==
     * enforced, so the composer disables the next chip rather than the
     * server refusing the submission afterwards). */
    attached_reports?: { max_reports: number }
    /** Server-enforced Agent Desk boundaries. Values are descriptive facts,
     * never client-authored budget inputs. */
    limits?: AgentLimitCapabilities
    budget?: { max_cost_micros_per_run?: number; unpriced_exclusions?: string[] }
    durable: boolean
    tools: AgentToolManifestEntry[]
    /** The composer's source controls (web, knowledge), as the server
     * derives them from the registries its runs dispatch through. */
    source_controls: AgentSourceControl[]
    /** The server accepts `knowledge_filters.scope = "all"` (session
     * knowledge switch); absent on older servers. */
    knowledge_scope_all?: boolean
    /** By stack name (a run that names no stack runs on `default`): whether
     * the stack's model writes an agent run's answer while the run shows it
     * live; `false` where the answer comes only once it is written. Absent on
     * older servers. */
    live_text?: Record<string, boolean>
    /** Per-mode gating facts for the run overview; absent on older
     * servers -> the overview hides its approvals group (never guesses). */
    permission_modes?: Record<string, AgentPermissionModeEntry>
    /** Skill limits; the skill list itself comes from the
     * authenticated GET /v1/skills. */
    skills?: {
      max_attached: number
      disclosure_budget_chars: number
    }
  }
}

export type AgentLimitCapabilities = {
  tokens: {
    enabled: boolean
    limit: number
    ceiling: number
    recoverable: false
    extendable: false
    reason: string
  }

}

export type KnowledgeCollectionInfo = {
  /** Authoritative caller relationship for this server collection. */
  access: ResearchRunAccess
  created_at: number
  document_count: number
  embedding_dim: number
  embedding_model: string
  id: string
  name: string
}

export type KnowledgeDocumentInfo = {
  chunk_count: number
  collection_id: string
  created_at: number
  id: string
  metadata: Record<string, unknown>
  title: string
}

export const tierIds = ['direkt', 'schnell', 'standard', 'gruendlich', 'tief', 'ultra'] as const
export type TierId = typeof tierIds[number]

/** One published Stufe (wire projection of the server's tier policy). */
export type AgentTierCapability = {
  id: TierId
  available: boolean
  reason_code: string | null
  default_effort: string | null
  limits: {
    limits: { tool_calls: number; model_calls: number; cost_micros?: number }
    ceilings: { tool_calls: number; model_calls: number; cost_micros?: number }
    run_token_ceiling?: number
    token_extension_ceiling?: number
  }
  clarification_rounds: number
  verify: string
}

export type BudgetCheckpoint = {
  meter: 'model_calls' | 'tool_calls' | 'cost_micros'
  value: number
}

export type AgentOverrides = {
  budgetCheckpoint?: BudgetCheckpoint
  maxRounds?: number
  minRounds?: number
  confidenceStop?: number
  reportProfile?: 'schnell' | 'compact' | 'deep'
  maxTotalSeconds?: number
  firstRoundQueries?: number
  skipSearch?: boolean
  modelTier?: ChatModelTier
  /** Explicit model id from the model picker (bypasses tier for direct chat). */
  model?: string
  /** Reasoning effort for the picked model (model-dependent). */
  effort?: string
  tier?: TierId
}

export type CreateResearchRunRequest = {
  question: string
  messages?: ResearchRunMessage[]
  stack?: string
  mode?: ResearchRunMode
  agentOverrides?: AgentOverrides
  /** Retrieval scope + profile; only meaningful with `mode: 'knowledge'`. */
  knowledgeFilters?: KnowledgeChatFilters
  /** Approval policy of an agent run (server default when omitted;
   * vocabulary from `capabilities.agent.autonomy_modes`). */
  autonomy?: string
  /** Saved Agent or Knowledge session that owns this run. */
  sessionId?: string
  /** Interface language of a `mode: 'agent_kernel'` run (and of a
   * `mode: 'knowledge'` ask): the language of the answer, its checks and the
   * server's words where the question leaves its own language open. */
  uiLanguage?: 'de' | 'en'
  /** IANA time zone of the browser (`Europe/Berlin`): the date in the run's
   * prompts follows it; the server takes its operator's zone for a missing
   * or unknown one. */
  timeZone?: string

  /** Target editor document for a patch assignment; the agent
   * proposes always-gated edits against it instead of only a memo. */
  documentId?: string
  /** Output-form override of an agent run: `chat` forces the inline
   * answer, `canvas` a canvas document; `auto` (or omitted) leaves it to
   * the agent and the tier's default. */
  responseForm?: 'auto' | 'chat' | 'canvas'
  /** Explicitly attached skill chips; the server
   * admits them (visibility + count cap). Agent modes only. */
  skillIds?: string[]
  /** Per-session availability policy for optional agent sources. */
  sourcePolicy?: import('@/features/agent/executionPolicy').AgentSourcePolicy
  /** Canvas attachment: open document + queued selection comments.
   * A DEDICATED field — never serialized into `question`. Kernel only. */
  canvasContext?: import('@/features/agent/canvas/commentQueue').AgentCanvasSubmitContext
  /** Research-Desk reports attached as INPUT. Ids only — the
   * server resolves name and visibility, and the kernel fetches each
   * body on demand with `read_research_report`. A real report has a
   * median of ~54k characters, so nothing is inlined here. */
  reportIds?: string[]
  /** Prompt-library rules attached as the result requirement. IDS ONLY
   * (the server template ids): the server resolves label, revision and
   * text from the caller's own catalog, so a client can never put
   * unchecked text into the writing prompts. Agent modes only. */
  reportRuleIds?: string[]
}

export type ResearchRunStatus =
  | 'queued'
  | 'running'
  | 'waiting_for_approval'
  | 'waiting_for_input'
  | 'waiting_for_children'
  | 'completed'
  | 'failed'
  | 'cancelled'

export type RunBudget = {
  run_token_ceiling?: number | null
  meters: Record<string, { committed: number; limit: number | null; held: number; leased: number }>
  cost_known: boolean
  unknown_calls: number
  unknown_leases: number
  children: { active: number; started: number }
}

export type ResearchRunSnapshot = {
  stop_reason?: string
  budget?: RunBudget
  current_node?: string
  completed_rounds?: number
  active_round?: number
  max_rounds?: number
  total_queries?: number
  /** Searches the provider executed (a planned query a deadline stopped
   * is none); only a run that records searches carries it. */
  executed_queries?: number
  /** Searches of the knowledge base a knowledge run executed; only that
   * run carries it. */
  knowledge_queries?: number
  total_citations?: number
  total_sources?: number
  confidence?: number
  source_tier_counts?: Record<SourceTier | string, number>
  source_quality_score?: number
  claim_status_counts?: Record<string, number>
  claim_quality_score?: number
  evidence_record_count?: number
  consolidated_claim_count?: number
  aspect_coverage?: number
  evidence_consistency?: number
  evidence_sufficiency?: number
  done?: boolean
  progress_estimate?: number
  last_message?: string
  /** A delegated kernel run reports its phase here (a stored run's
   * delegated mission did, too); research runs do not. */
  phase?: string
  /** The phases the run entered, as its workflow's reporter last wrote them. */
  phases?: RunPhaseEntry[]
  /** The section a research run's writer is on, counted in write order
   * (k of n); present only while it writes. */
  writing_section?: number
  sections_total?: number
  /** Effective Agent Desk route metadata. Older runs omit this block. */
  execution?: {
    effective_mode?: string
    response_form?: string
    tier?: TierId
    live_text?: boolean
    model?: string | null
    reasoning_effort?: string | null
    source_policy?: {
      web: 'available' | 'disabled'
      knowledge: 'available' | 'disabled'
    }
    /** Which knowledge boundary the run searched (session switch, attached
     * chips, or the session's inherited scope); absent on older servers. */
    knowledge_scope?: 'all' | 'pinned' | 'inherited' | null
    knowledge_collection_count?: number
    consent_reason?: string | null
    tool_use_counts?: { web?: number; knowledge?: number }
    /** Web searches the run's own provider calls executed; a delegated
     * research reports its own (`executed_queries`). Absent on older
     * servers. */
    web_searches?: number
    /** Searches of the knowledge base the run executed itself; null for a
     * mission, which records none. Absent on older servers. */
    knowledge_searches?: number | null
    limits?: Record<string, {
      used?: number | null
      limit: number
      ceiling: number
      recoverable: boolean
      extendable: boolean
      reason?: string
    }>
  }
}

/** Canonical caller relationship emitted by every resource list. */
export type ResearchRunAccess = ResourceAccess

export type ResearchRunSummary = {
  run_id: string
  status: ResearchRunStatus
  queue_position: number | null
  question: string
  /** The stored `question` is shorter than what was asked. Emitted only
   * when true. Lists carry this FLAG and not the text: keeping list rows
   * small is why the column is clipped at all. */
  question_clipped?: boolean
  /** What the user actually asked. Only `GET /v1/runs/{id}` carries it,
   * and only for a clipped question. */
  question_full?: string
  stack: string
  workspace_id?: string | null
  mode: ResearchRunMode
  agent_overrides: Record<string, unknown>
  created_at: number
  started_at: number | null
  finished_at: number | null
  elapsed_seconds: number | null
  /** Present for agent runs whose execution can park and resume. Wall time
   * remains anchored at the immutable first `started_at`; these counters
   * separate actual execution, explicit waits and queueing. */
  timing?: {
    total_seconds: number | null
    active_seconds: number
    waiting_seconds: number
    /** Start of the current queue interval only, in server seconds. */
    queued_since?: number | null
    queued_seconds: number
    segment_count: number
    resume_count: number
    current_segment_id: string | null
  }
  /** The run's event position when this summary was read, on every run's
   * summary (older servers send it for agent runs only). A summary is a snapshot of the row
   * while the event stream keeps moving, so a client that consumes both
   * needs this to tell which of the two is ahead. */
  last_event_sequence?: number
  /** The run list (`GET /v1/runs`) leaves out `execution`; the single-run
   * read, `/children`, the event stream and its replay carry it. */
  snapshot: ResearchRunSnapshot
  error: InqtrixError | null
  events_url: string
  access: ResearchRunAccess
  /** Emitted only as `true` while a cancel of a still-running run is
   * pending (the status stays `running` until the worker stops). */
  cancel_requested?: boolean
  /** Run tree/session extras — emitted only when non-default (agent runs). */
  kind?: 'standard' | 'agent' | 'agent_child'
  parent_run_id?: string
  root_run_id?: string
  session_id?: string
}

export type ResearchRunEvent = {
  type: string
  run_id: string
  sequence: number
  /** The sequence of the frame the same response delivered before this one
   * (the first frame of a response to `after=N` names `N`). A property of the
   * delivery, never stored; absent from servers that do not send it. */
  prev_sequence?: number
  created_at: number
  /** The version of the payload model of the event's type; events stored
   * before the field existed read 1. Absent from servers that do not send it. */
  schema_version?: number
  /** The execution segment and its claim attempt that wrote the event, and the
   * call it belongs to; `null` where no segment wrote it (a change of the
   * run's state, a user's own write), where it belongs to no call, and on
   * events stored before the fields existed. Absent from servers that do not
   * send them. */
  segment_id?: string | null
  attempt?: number | null
  invocation_id?: string | null
  /** The parent of the run a progress frame comes from; `null` for a run
   * without one. Only progress frames carry it. */
  parent_run_id?: string | null
  /** The run whose stream delivered the event, where that is not the run the
   * event comes from: a run's stream also brings the progress of every run
   * below it. A property of the delivery, set where the stream is read. */
  stream_run_id?: string
  data: Record<string, unknown>
}

export type SourceTier = 'primary' | 'mainstream' | 'stakeholder' | 'unknown' | 'low'

export type ResearchSource = {
  url: string
  tier: SourceTier | string
}

export type ReportReference = {
  label: string
  url: string
  tier: SourceTier | string
  /** How the tier came about: `structural:<role>`, `model:<role>`, `unjudged`; absent on older payloads. */
  tier_reason?: string | null
  /** The extractor's evidence for a judged role, a few words; empty for structural/unjudged sources. */
  role_reason?: string | null
  /** false: the writer saw the source but the report body does not cite it ("Weitere geprüfte Quellen"). Absent on older payloads = cited. */
  cited?: boolean
  title?: string | null
  /** Stable evidence-ledger identity. Optional for imported and legacy runs. */
  reference_id?: string | null
  source_id?: string | null
  query_id?: string | null
  query_ids?: string[]
  citation_id?: string | null
  citation_ids?: string[]
  source_run_id?: string | null
  source_run_ids?: string[]
  provider_snippet?: string | null
  document_id?: string | null
  collection_id?: string | null
  chunk_id?: string | null
  chunk_index?: number | null
  excerpt?: string | null
  source_text?: string | null
  /** Verbatim quotes a published Knowledge answer grounded on this reference; absent on older payloads. */
  quotes?: Array<{ text: string; verified: boolean; artifact_tolerated?: boolean }>
  grounded_support?: string | null
  page_number?: number | null
  source_span?: {
    start: number
    end: number
    offset_unit: 'utf8_byte' | string
    document_content_hash?: string | null
  } | null
  revision_id?: string | null
  generation_id?: string | null
  provenance_status?: string | null
  /** Statements the research ties to this source: status, and whether the search provider's excerpt of this source was checked. Absent on older payloads. */
  statements?: Array<{ text: string; status: string; checked: boolean }>
}

export type ResearchClaim = {
  text: string
  status: 'verified' | 'attributed' | 'contested' | 'unverified' | string
  claim_type: 'fact' | 'actor_claim' | 'forecast' | string
  needs_primary: boolean
  status_reason: string
  support_count: number
  contradict_count: number
  source_tier_counts: Record<SourceTier | string, number>
  sources: string[]
}

export type SourceMetrics = {
  tier_counts: Record<SourceTier | string, number>
  quality_score: number
}

export type ClaimMetrics = {
  status_counts: Record<string, number>
  quality_score: number
}

/** The research result's metrics. The optional fields explain the evidence
 * contract; a result stored before the server recorded them lacks them, and
 * a reader then shows that they were not recorded instead of a guess. */
export type ResearchMetrics = {
  answer_bound_claims_count: number
  aspect_coverage: number
  /** References flagged as cited. */
  cited_reference_count?: number
  claims: ClaimMetrics
  completion_tokens: number
  confidence: number
  /** The ceiling the evidence contract put on `confidence` (3, 4 or 6), or null. */
  confidence_cap?: number | null
  /** Why the ceiling applied, as server reason codes (`no_cross_checked_claims`, ...). */
  confidence_cap_reasons?: string[]
  elapsed_seconds: number
  /** `provider_context`, `evidence`, `none`, or `unknown` for a result stored before the field. */
  evidence_basis?: string
  evidence_consistency: number
  /** What holds the contract at `needs_review` (`unknown_citation`, ...). */
  evidence_contract_causes?: string[]
  evidence_contract_status: string
  /** Why the evidence-depth gap was active. */
  evidence_depth_gap_reasons?: string[]
  evidence_sufficiency: number
  prompt_tokens: number
  /** Cited references that carry only what the search provider returned. */
  provider_only_reference_count?: number
  rounds: number
  sources: SourceMetrics
  total_citations: number
  total_queries: number
  unbound_answer_citations_count: number
  verified_claims_used_count: number
}

export type ResearchRunResult = {
  run_id: string
  status: 'completed'
  answer: string
  metrics: ResearchMetrics
  references?: ReportReference[]
  web_search_ledger?: Record<string, unknown>
  top_sources: ResearchSource[]
  top_claims: ResearchClaim[]
  session_id?: string | null
  usage?: {
    prompt_tokens: number
    completion_tokens: number
    total_tokens: number
    /** What the count covers: the whole run, or one parked segment of it.
     * Additive -- an older payload without it says nothing, which is the
     * state this field exists to end rather than a value to guess at. */
    scope?: 'run' | 'segment'
  }
  // -- knowledge-mode extras (result_state projection) --
  // All optional and read defensively: the export payload guarantees
  // only the research-shaped keys above; knowledge deployments add the
  // block below. Absence degrades the UI (no quote highlighting, no
  // gate meta), it never breaks it.
  queries?: string[]
  knowledge_gate?: {
    enabled: boolean
    sufficient?: boolean
    reason?: string
    rounds_used?: number
    max_rounds?: number
    second_pass?: boolean
  }
  knowledge_grounding?: {
    enabled: boolean
    marker?: string
    quotes_total?: number
    quotes_verified?: number
  }
  report_references?: ReportReference[]
  knowledge_profile?: {
    id: string
    requested?: string | null
    auto_selected?: boolean
    auto_reason?: string | null
    degraded_stages?: string[]
  }
  knowledge_candidates?: number
  knowledge_evidence_used?: number
  knowledge_collections?: string[]
  knowledge_retrieval?: {
    degradations?: KnowledgeRetrievalDegradation[]
    warnings?: KnowledgeSearchWarning[]
  }
}

export type InqtrixError = {
  reason?: string
  code?: string
  available_stacks?: string[]
  message: string
  status?: string
  type: string
}
import type { ResourceAccess } from '@/features/sharing/types'
