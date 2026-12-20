/**
 * Agent Desk demo simulator (the `buildDemoAskScript` pattern): plays the
 * kernel's arcs through the REAL reducer pipeline — synthetic wire events
 * via `appendApiRunEvent` for live state plus control-row actions for
 * approvals, clarifications and artifacts (rows are the truth).
 * Interactive: a run that asks at its gates parks at its question and at
 * the approval of its web search or its batch; the user's answer plays on.
 */

import { DEMO_COST_LIMIT, demoBudget } from './budget/demo'
import { demoInputs } from './demoInputs'
import type { Dispatch } from 'react'

import type { ResearchDeskAction } from '@/features/researchDesk/state'
import type {
  AgentTierCapability,
  ResearchRunEvent,
  ResearchRunSummary,
} from '@/features/researchRuns/types'
import type {
  AgentApprovalWire,
  AgentArtifactMetaWire,
  AgentClarificationAnswerRequest,
  AgentClarificationWire,
} from './types'
import type { AgentOverviewSource } from './agentStatusOverview'
import { DEMO_OPERATION_DESCRIPTORS } from './demoOperationDescriptors'
import type { AttachedReportsCapability } from './contextCategories'
import type { ReportRequirementCapability } from './reportRequirement'
import type {
  AgentSourcePolicy,
} from './executionPolicy'

export const DEMO_AGENT_RUN_PREFIX = 'RA-demo-'

/** Demo mirror of `capabilities.agent.tiers`, so the Stufen ladder shows
 * in the demo. */
function demoTier(
  id: AgentTierCapability['id'], default_effort: string | null, clarification_rounds: number, verify: string,
  models: [number, number], tools: [number, number], reason_code: string | null = null,
): AgentTierCapability {
  return {
    id, default_effort, clarification_rounds, verify, reason_code, available: !reason_code,
    limits: {
      limits: {
        model_calls: models[0], tool_calls: tools[0],
        cost_micros: Math.floor(DEMO_COST_LIMIT * {
          direkt: 0.02, schnell: 0.05, standard: 0.15, gruendlich: 0.3, tief: 0.6, ultra: 1,
        }[id]),
      },
      ceilings: { model_calls: models[1], tool_calls: tools[1], cost_micros: DEMO_COST_LIMIT },
    },
  }
}

export const DEMO_AGENT_TIERS: AgentTierCapability[] = [
  demoTier('direkt', null, 0, 'labels', [2, 2], [0, 0], 'direct_session_unavailable'),
  demoTier('schnell', 'low', 0, 'labels', [12, 12], [30, 30]),
  demoTier('standard', 'medium', 1, 'labels', [30, 60], [30, 60]),
  demoTier('gruendlich', 'medium', 1, 'standard', [90, 120], [30, 60]),
  demoTier('tief', 'high', 2, 'escalating', [150, 300], [60, 120]),
  demoTier('ultra', 'high', 2, 'escalating', [300, 600], [120, 240], 'ultra_unavailable'),
]

/** Demo mirror of `capabilities.agent.report_requirement`: without it the
 * demo has no rule cap and no composed ceiling, so the composer said the
 * server checks on sending while the twin checks nothing, and no cap state
 * ever showed. Kept literal on purpose, like the
 * tiers. Demo rules carry no composed size, so the size check stays
 * unchecked there — and the rule menu says so. */
export const DEMO_AGENT_REPORT_REQUIREMENT: ReportRequirementCapability = {
  max_composed_chars: 20_000,
  max_rules: 3,
}

/** Demo mirror of `capabilities.agent.attached_reports`: without it the
 * demo has no report cap, so the report category said the server checks
 * the number while the twin checks nothing, and the cap state never
 * showed. Kept literal on purpose, like the requirement mirror. */
export const DEMO_AGENT_ATTACHED_REPORTS: AttachedReportsCapability = {
  max_reports: 3,
}

/**
 * The demo's mirror of `capabilities.agent` for the composer's run
 * overview — same values a CURRENT server publishes. Kept literal on
 * purpose: the demo simulates a server, it never imports server code.
 */
export const DEMO_AGENT_OVERVIEW_SOURCE: AgentOverviewSource = {
  budget: { max_cost_micros_per_run: DEMO_COST_LIMIT, unpriced_exclusions: ['search', 'embedding', 'rerank'] },
  default_mode: 'agent_kernel',
  durable: true,
  limits: {
    tokens: {
      enabled: false,
      limit: 0,
      ceiling: 0,
      recoverable: false,
      extendable: false,
      reason: 'operator_ceiling_exactly_once_required',
    },
  },
  tools: DEMO_OPERATION_DESCRIPTORS,
  knowledge_scope_all: true,
  source_controls: [
    { id: 'web', default: 'available', available: true, reason_code: null },
    { id: 'knowledge', default: 'available', available: true, reason_code: null },
  ],
  permission_modes: {
    balanced: {
      kernel_gated_tools: [
        'delegate_batch',
        'load_skill',
        'run_web_research',
        'web_instant',
      ],
      kernel_conditional_tools: ['search_project_knowledge'],
      kernel_always_gated: [],
    },
    autonomous: {
      kernel_gated_tools: [],
      kernel_conditional_tools: [],
      kernel_always_gated: [],
    },
  },
}

type DemoStep = { delayMs: number; actions: ResearchDeskAction[]; completesChild?: string }

type DemoRuntime = {
  dispatch: Dispatch<ResearchDeskAction>
  /** Runs stopped by the user: what they had still to play stays unplayed,
   * as a stopped run on the server sends nothing more. */
  stopped: Set<string>
  timeouts: Set<number>
}

/** The run an action of the demo belongs to, where it names one. */
function actionRunId(action: ResearchDeskAction): string | null {
  const named = action as { event?: { run_id?: unknown }; runId?: unknown; summary?: { run_id?: unknown } }
  const runId = named.runId ?? named.event?.run_id ?? named.summary?.run_id
  return typeof runId === 'string' ? runId : null
}

let demoRunCounter = 0

function playSteps(runtime: DemoRuntime, steps: DemoStep[]) {
  let at = 0
  for (const step of steps) {
    at += step.delayMs
    const id = window.setTimeout(() => {
      runtime.timeouts.delete(id)
      for (const action of step.actions) {
        const runId = actionRunId(action)
        if (runId !== null && runtime.stopped.has(runId)) continue
        if (action.type === 'appendApiRunEvent') {
          const { stream_run_id, data, type } = action.event
          if (stream_run_id && runtime.stopped.has(stream_run_id)) continue
          if (type === 'inqtrix.agent.tool.finished' && step.completesChild && runtime.stopped.has(step.completesChild)) {
            runtime.dispatch({
              ...action,
              event: { ...action.event, created_at: Date.now() / 1000, data: { ...data, status: 'cancelled' } },
            })
            continue
          }
          if (type === 'inqtrix.agent.child.progress' && runtime.stopped.has(String(data.child_run_id))) {
            runtime.dispatch({
              ...action,
              event: {
                ...action.event, created_at: Date.now() / 1000,
                data: { ...data, run_status: 'cancelled', event_type: 'inqtrix.run.cancelled' },
              },
            })
            continue
          }
        }
        // Stored rows happen when their step plays. Live frames have no event clock.
        runtime.dispatch(action.type === 'appendApiRunEvent' && typeof action.event.sequence === 'number'
          ? { ...action, event: { ...action.event, created_at: Date.now() / 1000 } }
          : action)
      }
    }, at)
    runtime.timeouts.add(id)
  }
}

/** Fabricated resolution mirroring the backend shape: an explicit pick
 * reports `explicit_request`, otherwise the tier-map default. */
function demoModelResolution(
  node: string,
  selection?: {
    model: string | null
    effort: string | null
    tier: string | null
  },
) {
  if (selection?.model) {
    return {
      node,
      model: selection.model,
      effort: selection.effort ?? '',
      tier: selection.tier ?? 'high',
      model_source: 'explicit_request',
      effort_source: selection.effort ? 'explicit_request' : 'provider_default',
      requested_tier: '',
    }
  }
  return {
    node,
    model: 'claude-sonnet-4-6',
    effort: '',
    tier: selection?.tier ?? 'high',
    model_source: selection?.tier ? `tier:${selection.tier}` : 'tier:high',
    effort_source: 'provider_default',
    requested_tier: selection?.tier ?? '',
  }
}

export function demoRunSummary(
  runId: string,
  sessionId: string,
  question: string,
  autonomy: string,
  status: ResearchRunSummary['status'],
  responseForm: string = 'auto',
  sourcePolicy: AgentSourcePolicy = {
    web: 'available',
    knowledge: 'available',
  },
  modelSelection?: DemoModelSelection,
  agentTier: string = 'standard',
): ResearchRunSummary {
  const effectiveSourcePolicy = { ...sourcePolicy }
  return {
    access: { mode: 'owner' },
    run_id: runId,
    status,
    queue_position: status === 'queued' ? 1 : null,
    question,
    stack: 'demo',
    mode: 'agent_kernel',
    kind: 'agent',
    session_id: sessionId,
    agent_overrides: {
      autonomy,
      tier: agentTier,
      ...(responseForm !== 'auto' ? { response_form: responseForm } : {}),
      source_policy: effectiveSourcePolicy,
      ...(modelSelection?.model ? { model: modelSelection.model } : {}),
      ...(!modelSelection?.model && modelSelection?.tier
        ? { model_tier: modelSelection.tier }
        : {}),
    },
    created_at: Date.now() / 1000,
    started_at: status === 'queued' ? null : Date.now() / 1000,
    finished_at: null,
    elapsed_seconds: null,
    snapshot: {
      execution: demoExecutionBlock({
        autonomy,
        tier: agentTier,
        modelSelection,
        responseForm,
        sourcePolicy: effectiveSourcePolicy,
        toolUseCounts: { web: 0, knowledge: 0 },
      }),
    },
    error: null,
    events_url: `/v1/runs/${runId}/events`,
  }
}

type DemoModelSelection = {
  model: string | null
  effort: string | null
  tier: string | null
}

type DemoExecutionBlockInput = {
  autonomy: string
  tier: string
  modelSelection?: DemoModelSelection
  responseForm: string
  sourcePolicy: AgentSourcePolicy
  toolUseCounts: { web: number; knowledge: number }
  /** Web searches the run's own provider calls executed. */
  webSearches?: number
}

/** Canonical server-shape projection used by every demo run state. */
export function demoExecutionBlock({
  autonomy,
  tier,
  modelSelection,
  responseForm,
  sourcePolicy,
  toolUseCounts,
  webSearches = 0,
}: DemoExecutionBlockInput): Record<string, unknown> {
  return {
    effective_mode: 'agent_kernel',
    response_form: responseForm,
    tier,
    model: modelSelection?.model ?? 'claude-sonnet-4-6',
    reasoning_effort: modelSelection?.effort ?? '',
    source_policy: sourcePolicy,
    // The simulator models no knowledge boundary of its own: it reports the
    // session's inherited scope, so the recap line names no collection set.
    knowledge_scope: 'inherited',
    knowledge_collection_count: 0,
    consent_reason: autonomy === 'autonomous'
      ? 'autonomous_policy'
      : 'permission_policy',
    tool_use_counts: toolUseCounts,
    web_searches: webSearches,
    // The simulator's knowledge uses are searches: it models no document read.
    knowledge_searches: toolUseCounts.knowledge,
  }
}

function demoReviewNarration(runId: string, sequence: number, final: boolean): ResearchDeskAction {
  const related = [{ kind: 'phase', key: 'review' }]
  if (final) related.push({ kind: 'entity', key: `${runId}:outcome` })
  return makeEvent(runId, sequence, 'inqtrix.agent.narration', {
    narration_id: 'kernel_deep_review', kind: final ? 'finding' : 'change',
    template_key: final ? 'kernel_review_finished' : 'kernel_review_running',
    params: {}, language: 'de', phase_id: 'review', related, final,
  }, 2)
}

function completedSummary(base: ResearchRunSummary, canvas: boolean, select = false): ResearchDeskAction {
  const snapshot = base.snapshot
  return {
    type: 'upsertAgentRunSummary',
    select,
    summary: {
      ...base,
      status: 'completed',
      snapshot: {
        ...snapshot,
        execution: { ...snapshot?.execution, response_form: canvas ? 'canvas' : 'chat' },
      },
    },
  }
}

function makeEvent(
  runId: string,
  sequence: number,
  type: string,
  data: Record<string, unknown>,
  schemaVersion?: number,
): ResearchDeskAction {
  const event: ResearchRunEvent = {
    type,
    run_id: runId,
    sequence,
    created_at: Date.now() / 1000,
    ...(schemaVersion === undefined ? {} : { schema_version: schemaVersion }),
    data,
  }
  return { event, type: 'appendApiRunEvent' }
}

/** Where a demo child's row stands in its parent's tree, as the server names
 * it: the child's task, the child alone on its path, and the parent's call
 * its branch hangs at, the part of the task id before its first `:`. */
function childPlace(taskId: string, childRunId: string): Record<string, unknown> {
  return {
    task_id: taskId,
    child_run_id: childRunId,
    path: [childRunId],
    depth: 1,
    parent_invocation_id: taskId.split(':')[0],
  }
}

/** Demo collection the rag task narrows to when the user picked none —
 * matches the seeded vector index ("EU-Recht"), so the source line
 * demonstrates the id -> title mapping. */
const REPORT_SECTIONS = [
  '# Markteinschätzung: EU AI Act und der KI-Mittelstand\n\n## Kernaussagen\n\nDie Anforderungen des EU AI Act treffen mittelständische Anbieter von Hochrisiko-Systemen ab August 2026 mit voller Wirkung [K1]. Die interne Analyse zeigt: Konformitätsbewertung und technische Dokumentation binden im Schnitt 15-20% der Entwicklungskapazität [K2].',
  '\n\n## Aktuelle Entwicklung\n\nDie externe Quellenlage bestätigt eine Konsolidierungswelle: kleinere Anbieter suchen Partnerschaften mit etablierten Compliance-Plattformen [W1]. Gleichzeitig entstehen neue Beratungsangebote, die die Erstzertifizierung deutlich beschleunigen [W2].',
  '\n\n## Gegenposition\n\nKritische Stimmen halten die Compliance-Last für überzeichnet: harmonisierte Normen und Sandboxes senken die realen Kosten schneller als erwartet [W3]. Diese Einschätzung widerspricht teilweise der internen Projektion [K2] — beide Szenarien sind im Risikoboard zu führen.\n\n## Offene Punkte\n\nDie Kostenwirkung der harmonisierten Normen ist noch nicht belastbar quantifiziert.',
]

/** Demo K-citation passages. They are VERBATIM lines of the demo
 * knowledge documents (`knowledge/demo.ts`) so the evidence reader
 * highlights a real match instead of opening on nothing — the demo
 * has to exercise the same path the live desk does. A parity test
 * pins both the document ids and these excerpts. */
const DEMO_K1_PASSAGE = 'Ein KI-System gilt als Hochrisiko-KI-System, wenn es als Sicherheitsbauteil eines unter die Harmonisierungsrechtsvorschriften fallenden Produkts verwendet wird oder selbst ein solches Produkt ist.'
const DEMO_K2_PASSAGE = 'Für Hochrisiko-Anwendungen empfiehlt das BSI eine dokumentierte Risikoanalyse je Lebenszyklusphase sowie kontinuierliches Monitoring im Betrieb.'

/** The demo's knowledge citations, in ONE place: three artifacts cited
 * the same passages as separate literals, so a retarget had to be made
 * three times (and was missed once). The parity test asserts these
 * against the knowledge demo corpus. */
export const agentDemoKnowledgeRefs = [
  {
    chunkIndex: 0,
    documentId: 'kdoc-ai-act-volltext',
    label: 'K1',
    sourceText: DEMO_K1_PASSAGE,
    title: 'EU-AI-Act-Volltext.pdf',
  },
  {
    chunkIndex: 0,
    documentId: 'kdoc-bsi-kriterien',
    label: 'K2',
    sourceText: DEMO_K2_PASSAGE,
    title: 'BSI-Kriterienkatalog-KI.pdf',
  },
] as const

const demoKnowledgeRefWire = (label: 'K1' | 'K2') => {
  const reference = agentDemoKnowledgeRefs.find(
    (candidate) => candidate.label === label,
  )
  if (!reference) throw new Error(`unknown demo reference ${label}`)
  return {
    chunk_index: reference.chunkIndex,
    document_id: reference.documentId,
    label: reference.label,
    source_text: reference.sourceText,
    title: reference.title,
  }
}

/** The web sources of the demo. */
const DEMO_WEB_SOURCES = {
  W1: { title: 'Marktbericht Konsolidierung', url: 'https://example.com/markt-konsolidierung' },
  W2: { title: 'Zertifizierungs-Angebote 2026', url: 'https://example.com/zertifizierung' },
  W3: { title: 'Kommentar Compliance-Kosten', url: 'https://example.com/kritik' },
} as const
type DemoWebLabel = keyof typeof DEMO_WEB_SOURCES

/** What the demo search says and which source it cites for it, in the
 * order of its answer. W1 is cited at three places, so its evidence view
 * lists them instead of showing the first alone. */
const DEMO_WEB_STATEMENTS: [DemoWebLabel, string][] = [
  ['W1', 'Der Markt für KI-Compliance konsolidiert sich: Kleinere Anbieter suchen Partnerschaften mit etablierten Compliance-Plattformen.'],
  ['W2', 'Zertifizierungsstellen bauen ihre Angebote für Hochrisiko-Systeme aus.'],
  ['W1', 'Seit Anfang 2026 haben drei Plattformen Übernahmen angekündigt.'],
  ['W3', 'Ein Verbandskommentar hält die Compliance-Kosten kleiner Anbieter für unterschätzt.'],
  ['W1', 'Für den Mittelstand entstehen daraus gebündelte Angebote aus Beratung und Software.'],
]
const DEMO_WEB_QUERY_ID = 'query-demo-marktlage'
const demoWebCitationId = (index: number) => `citation-demo-${index + 1}`
const demoWebSourceId = (label: DemoWebLabel) => `source-demo-${label.toLowerCase()}`

/** The search record behind the demo's web citations, in the shape the
 * server stores: the provider answer, and for every place that cites a
 * source the position of the link and the statement it stands behind. */
export function demoWebSearchLedger(runId: string): Record<string, unknown> {
  let answer = ''
  const citations = DEMO_WEB_STATEMENTS.map(([label, statement], index) => {
    const source = DEMO_WEB_SOURCES[label]
    const link = `([${source.title}](${source.url}))`
    const start = answer.length + statement.length + 1
    answer += `${statement} ${link}\n\n`
    return {
      annotation_end: start + link.length,
      annotation_start: start,
      citation_id: demoWebCitationId(index),
      grounded_support: statement,
      mapping_status: 'provider_citation_marker',
      origin: 'provider',
      rank: Object.keys(DEMO_WEB_SOURCES).indexOf(label) + 1,
      source_id: demoWebSourceId(label),
      title: source.title,
      url: source.url,
    }
  })
  return {
    kind: 'web_search_ledger',
    schema_version: 1,
    searches: {
      [DEMO_WEB_QUERY_ID]: {
        citations,
        duration_ms: 4200,
        invocation_id: DEMO_WEB_QUERY_ID,
        provider: 'Demo-Websuche',
        provider_answer: answer.trimEnd(),
        query: 'Wie entwickelt sich der Markt für KI-Compliance im Mittelstand seit Anfang 2026?',
        query_id: DEMO_WEB_QUERY_ID,
        source_run_id: runId,
        status: 'completed',
      },
    },
  }
}

/** A web reference of the demo with the pointers into its search record. */
export const demoWebRefWire = (label: DemoWebLabel, runId: string) => {
  const places = DEMO_WEB_STATEMENTS.flatMap(([cited, statement], index) => (
    cited === label ? [{ citationId: demoWebCitationId(index), statement }] : []
  ))
  return {
    ...DEMO_WEB_SOURCES[label],
    citation_id: places[0].citationId,
    citation_ids: places.map((place) => place.citationId),
    grounded_support: places[0].statement,
    label,
    query_id: DEMO_WEB_QUERY_ID,
    query_ids: [DEMO_WEB_QUERY_ID],
    source_id: demoWebSourceId(label),
    source_run_id: runId,
  }
}

/** The evidence bundle of a demo run: it carries the search record the
 * evidence view of a web citation reads. */
function demoEvidenceBundleAction(runId: string): ResearchDeskAction {
  return {
    artifact: {
      artifact_id: `evidence-${runId}`,
      content_markdown: '',
      created_at: Date.now() / 1000,
      kind: 'evidence_bundle',
      payload: { web_search_ledger: demoWebSearchLedger(runId) },
      refs: [],
      refs_count: 0,
      revision: 1,
      revisions: [{ revision: 1, created_by: 'agent', created_at: Date.now() / 1000, status: 'ready' }],
      run_id: runId,
      session_id: null,
      status: 'ready',
      title: 'Belege',
      updated_at: Date.now() / 1000,
      updated_by: 'agent',
    },
    runId,
    type: 'setAgentRunArtifactDetail',
  }
}

const ANSWER_MARKDOWN = `Kurzantwort: Der EU AI Act trifft den KI-Mittelstand ab August 2026 mit voller Wirkung [K1]. Die wichtigsten Punkte im Vergleich:

| Aspekt | Einschätzung | Beleg |
| --- | --- | --- |
| Pflichten | Konformitätsbewertung + technische Dokumentation | [K1] |
| Aufwand | 15–20 % der Entwicklungskapazität | [K2] |
| Markt | Konsolidierung, Compliance-Partnerschaften | [W1] |

Der Ablauf bis zur Konformität:

\`\`\`mermaid
flowchart LR
  A[Risikoklassifizierung] --> B[Gap-Analyse]
  B --> C[Technische Doku]
  C --> D[Konformitätsbewertung]
  D --> E[CE-Kennzeichnung]
\`\`\`

Offen bleibt die endgültige Auslegung der Normenreihe — hier lohnt ein Blick auf die laufende Harmonisierung [W2].`

/** Open points of a record that names none, per kind. */
const DEMO_NOTHING_OPEN = {
  information: 0, text_defect: 0, revised: 0, finding: 0, marked: 0, not_checked: 0,
}

/** The summaries of a review that left nothing open, in the server's
 * words: its statements by state. The answer cites four references in
 * five statements, the memo five in six; each rests on stored source text
 * (the knowledge passages, which state none of them word for word) or on
 * the search provider's context. */
const DEMO_CLEAN_REVIEW_SUMMARY = {
  4: 'Geprüft · 5 Aussagen: 3 mit Quelltext, 2 vom Anbieter zugeschrieben',
  5: 'Geprüft · 6 Aussagen: 3 mit Quelltext, 3 vom Anbieter zugeschrieben',
} as const

/** What that review did besides, in the record's details. */
const DEMO_CLEAN_REVIEW_DETAILS = {
  4: 'ohne Befund · 4 von 4 zitierten Belegen nachgelesen',
  5: 'ohne Befund · 5 von 5 zitierten Belegen nachgelesen',
} as const

/** Those statements counted by state, as the record carries them. */
const DEMO_CLEAN_REVIEW_CLAIMS = {
  4: { total: 5, verified: 0, source_text: 3, attributed: 2, insufficient: 0 },
  5: { total: 6, verified: 0, source_text: 3, attributed: 3, insufficient: 0 },
} as const

/** The outcome record of a demo run whose review ran and left nothing
 * open, every cited reference re-read — the shape the server sends. */
function demoCleanReviewOutcome(
  runId: string,
  cited: keyof typeof DEMO_CLEAN_REVIEW_SUMMARY,
): Record<string, unknown> {
  return {
    outcome_id: `${runId}:outcome`,
    final: 'completed',
    review: 'completed',
    round: 1,
    revision: 'none',
    accounting: 'complete',
    applied: 0,
    reach: { reread: cited, cited },
    codes: [],
    limits: [],
    open: { by_code: {}, by_kind: DEMO_NOTHING_OPEN },
    lines: [],
    claims: { [cited === 4 ? 'chat' : `memo-${runId}`]: DEMO_CLEAN_REVIEW_CLAIMS[cited] },
    summary: DEMO_CLEAN_REVIEW_SUMMARY[cited],
    details: DEMO_CLEAN_REVIEW_DETAILS[cited],
  }
}

/** The summaries of a run that completed without a review, in the
 * server's words: one that ended before a review, and one whose Stufe
 * skips it. */
const DEMO_UNREVIEWED_SUMMARY = {
  not_run: 'Ohne Prüfung beendet',
  waived: 'Ohne Prüfung (Stufe)',
} as const

/** The outcome record of a demo run that completed without a review: the
 * record exists and every surface stays quiet about it. */
export function demoUnreviewedOutcome(
  runId: string,
  review: keyof typeof DEMO_UNREVIEWED_SUMMARY,
): Record<string, unknown> {
  return {
    outcome_id: `${runId}:outcome`,
    final: 'completed',
    review,
    round: 0,
    revision: 'none',
    accounting: 'incomplete',
    applied: 0,
    codes: [],
    limits: [],
    open: { by_code: {}, by_kind: DEMO_NOTHING_OPEN },
    lines: [],
    summary: DEMO_UNREVIEWED_SUMMARY[review],
  }
}

/** Whether a Stufe skips the review — the demo's mirror of the server's
 * `review_required`: a Stufe whose `verify` level is `labels` owes none.
 * A run without a Stufe keeps the review. */
function demoTierWaivesReview(tier: string): boolean {
  return DEMO_AGENT_TIERS.find((entry) => entry.id === tier)?.verify === 'labels'
}

/** The kernel's review in the delegation lane (Stufe tief): one finding
 * applied, one passage marked as insufficiently supported, one point the
 * review could not check. */
/** The answer the Tief run shows while its review runs: the reviewed
 * answer qualifies the date the draft states bare, which the reviewed
 * answer marks. */
const DEMO_DEEP_REVIEW_DRAFT = ANSWER_MARKDOWN.replace(
  'ab August 2026 mit voller Wirkung [K1]',
  'ab August 2026 [K1]',
)

const DEMO_DEEP_REVIEW_SUMMARY =
  'Geprüft · 5 Aussagen: 3 mit Quelltext, 1 vom Anbieter zugeschrieben, 1 nicht ausreichend belegt'

const DEMO_DEEP_REVIEW_DETAILS =
  '1 Befund überarbeitet, nicht nachgeprüft · 1 Punkt nicht geprüft · 5 von 5 zitierten Belegen nachgelesen'

/** The passage of the answer the review could measure only against the
 * search provider's summary: it stays as written, marked. */
const DEMO_DEEP_REVIEW_MARKED = '| Markt | Konsolidierung, Compliance-Partnerschaften | [W1] |'
const DEMO_DEEP_REVIEW_MARKED_FINDING = 'W1 berichtet die Konsolidierung, nennt aber keine Compliance-Partnerschaften.'
/** The same passage in the report a Deep Research writes into the canvas. */
const DEMO_REPORT_MARKED = 'kleinere Anbieter suchen Partnerschaften mit etablierten Compliance-Plattformen [W1]'

function answerMeta(
  runId: string,
  revision: number,
  status: 'writing' | 'ready',
): AgentArtifactMetaWire {
  return {
    artifact_id: `answer-${runId}`,
    run_id: runId,
    session_id: null,
    kind: 'answer',
    title: 'Antwort',
    status,
    revision,
    updated_by: 'agent',
    refs_count: 4,
    created_at: Date.now() / 1000,
    updated_at: Date.now() / 1000,
  }
}

function answerDetailAction(
  runId: string,
  revision: number,
  status: 'writing' | 'ready',
  draftRevision?: number,
  partial?: string,
): ResearchDeskAction {
  return {
    artifact: {
      ...answerMeta(runId, revision, status),
      content_markdown: partial ?? ANSWER_MARKDOWN,
      refs: partial ? [] : [
        demoKnowledgeRefWire('K1'),
        demoKnowledgeRefWire('K2'),
        demoWebRefWire('W1', runId),
        demoWebRefWire('W2', runId),
      ],
      revisions: Array.from({ length: revision }, (_, index) => ({
        revision: index + 1,
        created_by: 'agent',
        created_at: Date.now() / 1000,
        // The demo memo streams like the real one: only the last flush
        // of a pass is a version the reader can pick. A reviewed answer
        // starts from its draft.
        status: index + 1 === draftRevision ? 'draft' : index + 1 < revision ? 'writing' : 'ready',
      })),
    },
    runId,
    type: 'setAgentRunArtifactDetail',
  }
}

/** The answer a reviewed run shows before its review: the event names the
 * draft's revision of the answer, and the demo hands the run its text as the
 * run hook does once it has read that revision. */
function draftActions(runId: string, sequence: number): ResearchDeskAction[] {
  return [
    makeEvent(runId, sequence, 'inqtrix.answer.draft', {
      artifact_id: `answer-${runId}`,
      draft_id: `drf-${runId}`,
      revision: 1,
      reference_labels: ['K1', 'K2', 'W1', 'W2'],
    }, 2),
    { markdown: DEMO_DEEP_REVIEW_DRAFT, revision: 1, runId, type: 'setAgentAnswerDraftText' },
  ]
}

/** The report the demo writes into the canvas: the output form of the
 * Stufe Tief, and of a run that asks for a canvas. */
const REPORT_TITLE = 'Markteinschätzung: EU AI Act und der KI-Mittelstand'

function reportMeta(
  runId: string,
  revision: number,
  status: 'writing' | 'ready',
): AgentArtifactMetaWire {
  return {
    artifact_id: `deliverable-${runId}`,
    run_id: runId,
    session_id: null,
    kind: 'deliverable',
    title: REPORT_TITLE,
    status,
    revision,
    updated_by: 'agent',
    refs_count: 5,
    created_at: Date.now() / 1000,
    updated_at: Date.now() / 1000,
  }
}

function reportDetailAction(
  runId: string,
  revision: number,
  status: 'writing' | 'ready',
  sections: number,
): ResearchDeskAction {
  return {
    artifact: {
      ...reportMeta(runId, revision, status),
      content_markdown: REPORT_SECTIONS.slice(0, sections).join(''),
      refs: [
        demoKnowledgeRefWire('K1'),
        demoKnowledgeRefWire('K2'),
        demoWebRefWire('W1', runId),
        demoWebRefWire('W2', runId),
        demoWebRefWire('W3', runId),
      ],
      revisions: Array.from({ length: revision }, (_, index) => ({
        revision: index + 1,
        created_by: 'agent',
        created_at: Date.now() / 1000,
        // The report streams like the real one: only the last flush of a
        // pass is a version the reader can pick.
        status: index + 1 < revision ? 'writing' : 'ready',
      })),
    },
    runId,
    type: 'setAgentRunArtifactDetail',
  }
}

/** The kernel writes its report into the canvas (`write_canvas`) in two
 * flushes, with the evidence bundle its citations open on. */
function demoReportSteps(runId: string, next: () => number): DemoStep[] {
  return [
    // The model writes the call that writes the document: the head of the
    // run says so, without naming the tool.
    { delayMs: 500, actions: [demoModelTurnFrame(runId, 1, 'writing_document')] },
    {
      delayMs: 800,
      actions: [
        makeEvent(runId, next(), 'inqtrix.agent.tool.started', {
          tool: 'write_canvas', tool_call_id: `demo-canvas-${runId}`, args_preview: REPORT_TITLE,
        }),
        { artifacts: [reportMeta(runId, 1, 'writing')], runId, type: 'setAgentRunArtifacts' },
        reportDetailAction(runId, 1, 'writing', 1),
        demoEvidenceBundleAction(runId),
        makeEvent(runId, next(), 'inqtrix.agent.artifact.created', {
          artifact_id: `deliverable-${runId}`, kind: 'deliverable', revision: 1, updated_by: 'agent',
        }),
      ],
    },
    {
      delayMs: 1500,
      actions: [
        { artifacts: [reportMeta(runId, 2, 'ready')], runId, type: 'setAgentRunArtifacts' },
        reportDetailAction(runId, 2, 'ready', REPORT_SECTIONS.length),
        makeEvent(runId, next(), 'inqtrix.agent.artifact.updated', {
          artifact_id: `deliverable-${runId}`, kind: 'deliverable', revision: 2, updated_by: 'agent',
        }),
        makeEvent(runId, next(), 'inqtrix.agent.tool.finished', {
          tool: 'write_canvas', tool_call_id: `demo-canvas-${runId}`, status: 'success',
        }),
      ],
    },
  ]
}

/**
 * The kernel's deep lane (Stufe Tief), after its batch: it writes its report
 * into the canvas (unless the run asked for the chat, which comes before the
 * Stufe's default), shows the answer while its review ROLE re-reads the
 * evidence, and ends with the reviewed answer and its outcome record. Its
 * first step takes the run up (run started, execution), so a lane that
 * follows the batch drops those two events. Pure: returns the steps, so the
 * parity test can inspect every payload without timers.
 */
export function demoDeepLane(
  runId: string,
  next: () => number,
  initialSummary: ResearchRunSummary,
  canvas = true,
  /** A Deep Research: the review marks its passage in the report, the
   * text the research delivers, not in the answer. */
  markReport = false,
): DemoStep[] {
  const reviewRole = (data: Record<string, unknown>, runStatus = 'running') =>
    makeEvent(runId, next(), 'inqtrix.agent.child.progress', {
      ...childPlace('role-review', `${runId}-review`),
      run_status: runStatus,
      ...data,
    })
  const todos = (statuses: [string, string, string]) =>
    makeEvent(runId, next(), 'inqtrix.agent.todo.updated', {
      todos: [
        { content: 'Auftrag und Zeitraum festlegen', status: statuses[0] },
        { content: canvas ? 'Bericht im Canvas schreiben' : 'Antwort im Chat schreiben', status: statuses[1] },
        { content: canvas ? 'Kurzfazit mit Dokumentverweis formulieren' : 'Belege der Antwort prüfen', status: statuses[2] },
      ],
    })
  const waiting = { ...initialSummary, status: 'waiting_for_children' as const }
  return [
    {
      delayMs: 300,
      actions: [
        makeEvent(runId, next(), 'inqtrix.run.started', {}),
        makeEvent(runId, next(), 'inqtrix.agent.phase.changed', { phase: 'execution' }),
        todos(['completed', 'in_progress', 'pending']),
      ],
    },
    ...(canvas ? demoReportSteps(runId, next) : []),
    { delayMs: 300, actions: [todos(['completed', 'completed', 'in_progress'])] },
    // Stufe Tief ends with the review ROLE: a bounded child run that re-reads
    // the evidence and hands back a typed verdict. Its delegation row rides
    // the tool-row protocol, joined to the child by the role's origin key.
    {
      delayMs: 900,
      actions: [
        // The answer is read while the review runs (`inqtrix.answer.draft`).
        ...draftActions(runId, next()),
        demoReviewNarration(runId, next(), false),
        makeEvent(runId, next(), 'inqtrix.agent.tool.started', {
          tool: 'review_role', tool_call_id: 'role-review', invocation_id: 'role-review', args_preview: '',
        }),
        { select: true, summary: waiting, type: 'upsertAgentRunSummary' },
        // The role's snapshot as its segment begins, then a change of its phases as it ends.
        reviewRole({ event_type: 'inqtrix.run.snapshot', snapshot: { phase: 'execution' } }),
        // The role's settled steps cross like the server's projection:
        // the tool's name and the call count, first call and every fifth.
        reviewRole({ event_type: 'inqtrix.agent.tool.finished', tool: 'read_evidence', tool_calls: 1 }),
      ],
    },
    {
      delayMs: 700,
      actions: [
        reviewRole({ event_type: 'inqtrix.agent.tool.finished', tool: 'read_project_document', tool_calls: 5 }),
      ],
    },
    {
      delayMs: 1300,
      actions: [
        reviewRole({ event_type: 'inqtrix.budget.updated', ...demoBudget(true) }, 'completed'),
        makeEvent(runId, next(), 'inqtrix.budget.updated', demoBudget()),
        reviewRole({ event_type: 'inqtrix.agent.phase.changed', phase_id: 'write', state: 'done', counts: {} }, 'completed'),
        makeEvent(runId, next(), 'inqtrix.agent.tool.finished', {
          tool: 'review_role', tool_call_id: 'role-review', invocation_id: 'role-review',
          status: 'success', result_preview: '2 Befunde gemeldet',
        }),
        { select: true, summary: { ...initialSummary, status: 'running' as const }, type: 'upsertAgentRunSummary' },
        makeEvent(runId, next(), 'inqtrix.agent.review.findings', {
          findings: [
            {
              target: 'chat', marked: false, quote: 'ab August 2026 [K1]',
              finding: 'Die Frist der Kennzeichnungspflicht steht ohne ihre Bedingung.',
            },
            {
              target: 'chat', marked: true, quote: DEMO_DEEP_REVIEW_MARKED,
              finding: DEMO_DEEP_REVIEW_MARKED_FINDING,
            },
          ],
          unapplied: [],
          revision: null,
        }),
        // The final narration after a verdict names the record, and says its summary.
        demoReviewNarration(runId, next(), true),
      ],
    },
    {
      delayMs: 900,
      actions: [
        makeEvent(runId, next(), 'inqtrix.agent.phase.changed', { phase: 'done', previous_phase: 'execution' }),
        // The published answer revises the draft: its empty start, then the
        // reviewed text, the draft one version below.
        {
          artifacts: canvas
            ? [reportMeta(runId, 2, 'ready'), answerMeta(runId, 3, 'ready')]
            : [answerMeta(runId, 3, 'ready')],
          runId,
          type: 'setAgentRunArtifacts',
        },
        answerDetailAction(runId, 3, 'ready', 1),
        makeEvent(runId, next(), 'inqtrix.agent.artifact.updated', {
          artifact_id: `answer-${runId}`, kind: 'answer', revision: 3, updated_by: 'agent',
        }),
        todos(['completed', 'completed', 'completed']),
        makeEvent(runId, next(), 'inqtrix.agent.outcome', {
          outcome_id: `${runId}:outcome`,
          final: 'completed',
          review: 'completed',
          round: 1,
          revision: 'unverified',
          accounting: 'complete',
          applied: 1,
          reach: { reread: 5, cited: 5 },
          codes: [],
          limits: [],
          open: { by_code: {}, by_kind: { ...DEMO_NOTHING_OPEN, marked: 1, not_checked: 1 } },
          lines: [{
            kind: 'not_checked',
            text: 'Die Kostenwirkung der harmonisierten Normen ist nur über eine Sekundärquelle belegt; die Primärquelle war nicht lesbar.',
            reasons: [],
          }, {
            kind: 'marked',
            text: `Nicht ausreichend belegt, nur am Text des Suchanbieters messbar: ${DEMO_DEEP_REVIEW_MARKED_FINDING}`,
            reasons: ['provider_context_only'],
          }],
          claims: { chat: { total: 5, verified: 0, source_text: 3, attributed: 1, insufficient: 1 } },
          marks: [{
            output_id: markReport ? `deliverable-${runId}` : 'chat',
            quote: markReport ? DEMO_REPORT_MARKED : DEMO_DEEP_REVIEW_MARKED,
            state: 'insufficient',
            reason: 'finding',
            note: `Nicht ausreichend belegt: ${DEMO_DEEP_REVIEW_MARKED_FINDING}`,
          }],
          summary: DEMO_DEEP_REVIEW_SUMMARY,
          details: DEMO_DEEP_REVIEW_DETAILS,
        }),
        makeEvent(runId, next(), 'inqtrix.run.completed', { status: 'completed' }),
        completedSummary(initialSummary, canvas, true),
      ],
    },
  ]
}

export type AgentDemoActions = {
  inputs: ReturnType<typeof demoInputs>
  answerClarification: (
    runId: string,
    clarificationId: string,
    answer: AgentClarificationAnswerRequest,
  ) => Promise<unknown>
  decideApproval: (
    runId: string,
    approvalId: string,
    decision: {
      decision: string
      actions?: { tool: string; args: Record<string, unknown> }[]
      approval_scope?: 'once' | 'run'
    },
  ) => Promise<unknown>
  submit: (input: {
    budgetCheckpoint?: import('@/features/researchRuns').BudgetCheckpoint
    autonomy: string
    question: string
    /** A Deep Research: its research reports rounds, figures and progress
     * before the report is written into the canvas. */
    research?: boolean
    sessionId: string
    /** Output form: 'chat' plays the inline-answer variant. */
    responseForm?: string
    /** Attached rule ids, resolved like the server resolves them (from
     * the project's own rules) and recorded with the same event. */
    ruleIds?: string[]
    sourcePolicy?: AgentSourcePolicy
    agentTier?: string
    /** Model-picker selection: feeds the fabricated model_resolution
     * event so the answer chip is demo-visible. */
    modelSelection?: {
      model: string | null
      effort: string | null
      tier: string | null
    }
  }) => void
  cancelChild: (parentRunId: string, childRunId: string) => void
  cancel: (runId: string) => void
  dispose: () => void
}

/** One library rule as the demo resolves it: label, revision and title. */
export type DemoRuleResolver = (
  ruleId: string,
) => { label: string; revision: number; title?: string } | null

/** One stored rule part, shaped like the server's: the title on one line
 * and only when the rule has one — a part never invents a title. */
function demoRulePart(
  ruleId: string,
  rule: { label: string; revision: number; title?: string },
): DemoRequirementParts['rules'][number] {
  const title = (rule.title ?? '').split(/\s+/).filter(Boolean).join(' ')
  return { label: rule.label, revision: rule.revision, template_id: ruleId, ...(title ? { title } : {}) }
}

/** The wire shape of a requirement's parts (gate payload, decision). */
type DemoRequirementParts = {
  free_text: string
  rules: { label: string; revision: number; template_id: string; title?: string }[]
}

/** Build the interactive demo runtime bound to the reducer dispatch.
 * `resolveRule` stands where the server reads its rule catalog: it
 * resolves an attached rule id to its label and revision, or `null` for
 * one it does not know.
 */
export function createAgentDemo(
  dispatch: Dispatch<ResearchDeskAction>,
  resolveRule: DemoRuleResolver = () => null,
): AgentDemoActions {
  const inputs = demoInputs((sessionId, message) => {
    const options = message.options!
    const overrides = options.agentOverrides
    submit({
      sessionId, question: message.text, autonomy: options.autonomy!,
      budgetCheckpoint: overrides?.budgetCheckpoint, agentTier: overrides?.tier, responseForm: options.responseForm,
      sourcePolicy: options.sourcePolicy,
      modelSelection: { tier: overrides?.modelTier ?? null, model: overrides?.model ?? null, effort: overrides?.effort ?? null },
    })
  })
  const runtime: DemoRuntime = {
    dispatch(action) {
      dispatch(action)
      if (action.type === 'appendApiRunEvent') inputs.event(action.event)
    },
    stopped: new Set(), timeouts: new Set(),
  }
  const responseForms = new Map<string, string>()
  const sourcePolicies = new Map<string, AgentSourcePolicy>()
  const acceptedSummaries = new Map<string, ResearchRunSummary>()
  /** The runs that are a Deep Research: an answer to their question starts
   * the research. */
  const researchRuns = new Set<string>()
  // Runs whose Stufe skips the review.
  const waivedReviews = new Set<string>()
  // Model-picker selection per run.
  const modelSelections = new Map<
    string,
    { model: string | null; effort: string | null; tier: string | null }
  >()
  // The tool gate of a run that asks at its gates (its web search, the
  // batch of subtasks of a deep run): the run HOLDS
  // the rest of its execution until the tool approval is decided; the
  // resume thunk is played by decideApproval's apr-tool branch.
  const heldToolGate = new Map<
    string,
    (decision: {
      decision: string
      actions?: { tool: string; args: Record<string, unknown> }[]
      approval_scope?: 'once' | 'run'
    }) => void
  >()
  // Runs whose quick web search was rejected at its gate: the search is
  // skipped, the run goes on without it.
  const refusedQuickWeb = new Set<string>()

  const submit: AgentDemoActions['submit'] = ({
    autonomy,
    question,
    sessionId,
    responseForm,
    ruleIds = [],
    sourcePolicy = { web: 'available', knowledge: 'available' },
    agentTier = 'standard',
    budgetCheckpoint,
    research = false,
    modelSelection,
  }) => {
    demoRunCounter += 1
    const runId = `${DEMO_AGENT_RUN_PREFIX}${demoRunCounter}`
    const continuing = inputs.started(runId, sessionId)
    const effectiveSourcePolicy = { ...sourcePolicy }
    sourcePolicies.set(runId, effectiveSourcePolicy)
    if (demoTierWaivesReview(agentTier)) waivedReviews.add(runId)
    if (modelSelection) modelSelections.set(runId, modelSelection)
    // The kernel answers in the chat unless the run asks for a canvas.
    responseForms.set(runId, responseForm === 'canvas' ? 'canvas' : 'chat')
    const queueExample = question.trim() === 'Demo: Warteschlange'
    const initialSummary = demoRunSummary(
      runId,
      sessionId,
      question,
      autonomy,
      queueExample ? 'queued' : 'running',
      responseForm ?? 'auto',
      sourcePolicy,
      modelSelection,
      agentTier,
    )
    if (budgetCheckpoint) {
      initialSummary.agent_overrides = { ...initialSummary.agent_overrides, budget_checkpoint: budgetCheckpoint }
    }
    const timeExample = question.trim() === 'Demo: Zeitlimit'
    if (timeExample) {
      initialSummary.created_at -= 2 * 3600
      initialSummary.started_at = initialSummary.created_at
    }
    acceptedSummaries.set(runId, initialSummary)
    dispatch({
      select: !continuing,
      summary: initialSummary,
      type: 'upsertAgentRunSummary',
    })
    let seq = 0
    const next = () => (seq += 1)
    const rules = ruleIds.flatMap((ruleId) => {
      const rule = resolveRule(ruleId)
      if (!rule) {
        // The server refuses the whole run for an unknown rule; the demo
        // has no refusal path at submit, so it says so and goes on.
        console.warn(`Demo: unknown rule ${ruleId} is not attached.`)
        return []
      }
      return [demoRulePart(ruleId, rule)]
    })
    if (rules.length > 0) {
      // Recorded once, when the run starts — the server's own event.
      dispatch(makeEvent(runId, next(), 'inqtrix.agent.requirement.attached', {
        free_text_chars: 0,
        // Like the server: the kernel's review judges each attached rule.
        review: demoTierWaivesReview(agentTier) ? 'none' : 'per_rule',
        rules,
      }))
    }
    if (question.trim() === 'Demo: Anbieterkapazität') {
      const firstStepMs = 2000
      playSteps(runtime, [
        { delayMs: firstStepMs, actions: [demoProgressFrame(runId, {
          scope: 'run', scope_id: 'model_turn', operation_id: null, seq: 1, stage: 'thinking',
          liveness: { provider_calls: 0, retries: 0, waiting_for: 'capacity', waiting_since: initialSummary.created_at + firstStepMs / 1000 },
        })] },
        { delayMs: 6500, actions: [demoModelTurnFrame(runId, 2, 'thinking')] },
        ...kernelAnswerSteps(runId, next),
      ])
      return
    }
    if (queueExample) {
      playSteps(runtime, [
        { delayMs: 8000, actions: [makeEvent(runId, next(), 'inqtrix.run.started', {})] },
        ...kernelAnswerSteps(runId, next),
      ])
      return
    }
    if (timeExample) {
      playSteps(runtime, [{
        delayMs: 400,
        actions: [
          { clarifications: [demoTimeQuestion(runId)], runId, type: 'setAgentRunClarifications' },
          makeEvent(runId, next(), 'inqtrix.run.waiting', { status: 'waiting_for_input' }),
        ],
      }])
      return
    }
    if (research) {
      // A Deep Research goes at least "Gründlich": a run that asks at its
      // gates puts that Stufe's question first; the answer starts the
      // research (`answerClarification`).
      researchRuns.add(runId)
      if (autonomy !== 'autonomous') {
        playSteps(runtime, [
          {
            delayMs: 400,
            actions: [makeEvent(runId, next(), 'inqtrix.agent.phase.changed', { phase: 'intake' })],
          },
          {
            delayMs: 900,
            actions: [
              { clarifications: [demoClarification(runId)], runId, type: 'setAgentRunClarifications' },
              makeEvent(runId, next(), 'inqtrix.run.waiting', { status: 'waiting_for_input' }),
            ],
          },
        ])
        return
      }
      playSteps(runtime, demoResearchLane(runId, next, initialSummary))
      return
    }
    if (agentTier === 'tief') {
      // Stufe Tief: the kernel delegates a batch of subtasks, analyses a
      // whole document with project knowledge, writes its report into the
      // canvas and lets its review role re-read the evidence. The batch
      // follows the source switches of the run; with both sources off
      // nothing is left to delegate.
      const batch = demoBatchAction(effectiveSourcePolicy)
      if (!batch) {
        playSteps(runtime, demoDeepLane(runId, next, initialSummary, responseForm !== 'chat'))
        return
      }
      // With project knowledge the run analyses a whole document after its
      // batch; only the strict mode would ask first, and it does not play
      // here. The lane's steps are built only when they play: their events
      // take their place after the batch's.
      const analysis = () => (effectiveSourcePolicy.knowledge === 'available' && autonomy !== 'strict'
        ? demoDocumentAnalysis(runId, next)
        : [])
      const lane = () => withoutResumeEvents(
        demoDeepLane(runId, next, initialSummary, responseForm !== 'chat'),
      )
      if (autonomy === 'autonomous') {
        playSteps(runtime, [
          ...demoBatchStart(runId, next),
          ...demoBatchSettled(runId, next, initialSummary, batch, true),
          ...analysis(),
          ...lane(),
        ])
        return
      }
      // A run that asks at its gates parks at the approval of the batch.
      playSteps(runtime, [...demoBatchStart(runId, next), demoBatchGate(runId, next, batch)])
      heldToolGate.set(runId, (decision) => {
        const rejected = decision.decision === 'reject'
        const status = rejected ? 'rejected' : decision.decision === 'edit' ? 'edited' : 'approved'
        dispatch({
          approvals: [{
            ...demoBatchApproval(runId, batch),
            status,
            decision: decision.decision,
            decision_payload: toolDecisionPayload(decision),
            decided_at: Date.now() / 1000,
          }],
          runId,
          type: 'setAgentRunApprovals',
        })
        playSteps(runtime, [
          {
            delayMs: 200,
            actions: [
              makeEvent(runId, next(), 'inqtrix.agent.approval.decided', { approval_id: `apr-tool-${runId}`, status }),
              makeEvent(runId, next(), 'inqtrix.run.started', {}),
            ],
          },
          ...demoBatchSettled(runId, next, initialSummary, batch, !rejected),
          ...analysis(),
          ...lane(),
        ])
      })
      return
    }
    // Schnell and Gründlich: the kernel answers in the chat (or into the
    // canvas, when the run asks for one). A run that asks at its gates puts
    // the question of its Stufe to the user first (`ask_user`; Schnell asks
    // none) and asks before its web search; a run that decides for itself
    // goes straight to its searches and its answer.
    const asks = autonomy !== 'autonomous'
    const tier = DEMO_AGENT_TIERS.find((entry) => entry.id === agentTier)
    const start: DemoStep = {
      delayMs: 400,
      actions: [
        makeEvent(runId, next(), 'inqtrix.agent.phase.changed', { phase: 'intake' }),
        makeEvent(runId, next(), 'inqtrix.agent.phase.changed', { phase: 'execution', previous_phase: 'intake' }),
      ],
    }
    if (asks && (tier?.clarification_rounds ?? 1) > 0) {
      playSteps(runtime, [
        start,
        {
          delayMs: 900,
          actions: [
            { clarifications: [demoClarification(runId)], runId, type: 'setAgentRunClarifications' },
            makeEvent(runId, next(), 'inqtrix.run.waiting', { status: 'waiting_for_input' }),
          ],
        },
      ])
      return
    }
    if (asks && effectiveSourcePolicy.web === 'available') {
      playSteps(runtime, [start, webGate(runId, next)])
      holdWebGate(runId, next)
      return
    }
    playSteps(runtime, [start, ...kernelAnswerSteps(runId, next)])
  }

  const decideApproval: AgentDemoActions['decideApproval'] = (
    runId,
    approvalId,
    decision,
  ) => {
    // Every gate of a kernel run is a tool gate: the held call resumes
    // (approve/edit) or settles as refused — all choreography lives in the
    // thunk its run stored.
    if (approvalId.startsWith('apr-tool-')) {
      const resume = heldToolGate.get(runId)
      heldToolGate.delete(runId)
      resume?.(decision)
    }
    return Promise.resolve()
  }

  const answerClarification: AgentDemoActions['answerClarification'] = (
    runId,
    clarificationId,
    answer,
  ) => {
    const timed = clarificationId === `time-${runId}`
    const choice = timed ? demoTimeChoice(answer) : null
    if (timed && !choice) return Promise.reject(new Error('Choose a time limit option.'))
    dispatch({
      clarifications: [
        {
          ...(timed ? demoTimeQuestion(runId) : demoClarification(runId)),
          clarification_id: clarificationId,
          status: 'answered',
          answer: answer.answer ?? '',
          option_id: answer.option_id ?? '',
          answers: answer.answers ?? {},
          answered_at: Date.now() / 1000,
        },
      ],
      runId,
      type: 'setAgentRunClarifications',
    })
    let seq = 200
    const next = () => (seq += 1)
    const summary = acceptedSummaries.get(runId)
    if (researchRuns.has(runId) && summary) {
      playSteps(runtime, [
        {
          delayMs: 100,
          actions: [makeEvent(runId, next(), 'inqtrix.agent.clarification.answered', { clarification_id: clarificationId })],
        },
        ...demoResearchLane(runId, next, summary),
      ])
      return Promise.resolve()
    }
    const answered: DemoStep = {
      delayMs: 100,
      actions: [
        makeEvent(runId, next(), 'inqtrix.agent.clarification.answered', {
          clarification_id: clarificationId,
        }),
        // The run takes its execution up once, here, before its web gate.
        makeEvent(runId, next(), 'inqtrix.run.started', {}),
      ],
    }
    if (timed) {
      if (choice === 'cancel') {
        cancel(runId)
      } else if (choice === 'partial') {
        playSteps(runtime, [answered, {
          delayMs: 100,
          actions: [
            { artifacts: [answerMeta(runId, 1, 'ready')], runId, type: 'setAgentRunArtifacts' },
            answerDetailAction(runId, 1, 'ready', undefined, '## Teilstand\n\nDie Arbeitszeit ist abgelaufen. Es liegen noch keine gesicherten Belege vor.'),
            makeEvent(runId, next(), 'inqtrix.run.completed', {}),
            completedSummary(requireSummary(runId), false),
          ],
        }])
      } else {
        playSteps(runtime, [answered, ...kernelAnswerSteps(runId, next)])
      }
      return Promise.resolve()
    }
    if ((sourcePolicies.get(runId)?.web ?? 'available') !== 'available') {
      playSteps(runtime, [answered, ...kernelAnswerSteps(runId, next)])
      return Promise.resolve()
    }
    playSteps(runtime, [answered, webGate(runId, next)])
    holdWebGate(runId, next)
    return Promise.resolve()
  }

  const cancel: AgentDemoActions['cancel'] = (runId) => {
    playSteps(runtime, [
      {
        delayMs: 200,
        actions: [makeEvent(runId, 900, 'inqtrix.run.cancelled', {})],
      },
    ])
    // The cancel event plays; nothing the run had still to play follows it.
    window.setTimeout(() => runtime.stopped.add(runId), 200)
  }

  return {
    inputs,
    answerClarification,
    cancelChild(runId, childRunId) {
      runtime.stopped.add(childRunId)
      dispatch({ childRunId, runId, type: 'markAgentChildCancelRequested' })
    },
    cancel,
    decideApproval,
    dispose: () => {
      for (const id of runtime.timeouts) window.clearTimeout(id)
      runtime.timeouts.clear()
    },
    submit,
  }

  /** References the run's output cites: a chat answer four, the memo five. */
  function citedByOutput(runId: string): keyof typeof DEMO_CLEAN_REVIEW_SUMMARY {
    return responseForms.get(runId) === 'chat' ? 4 : 5
  }

  /** The record a run sends at its end: a run whose Stufe skips the
   * review records it as waived, every other run its clean review. */
  function endOutcome(runId: string): Record<string, unknown> {
    return waivedReviews.has(runId)
      ? demoUnreviewedOutcome(runId, 'waived')
      : demoCleanReviewOutcome(runId, citedByOutput(runId))
  }

  function requireSummary(runId: string): ResearchRunSummary {
    const base = acceptedSummaries.get(runId)
    if (!base) throw new Error(`Missing accepted demo summary for ${runId}`)
    return base
  }

  function demoUsedSummaryAction(
    runId: string,
    used: { web: number; knowledge: number },
  ): ResearchDeskAction {
    const base = requireSummary(runId)
    const snapshot = base.snapshot ?? {}
    const execution = snapshot.execution && typeof snapshot.execution === 'object'
      ? snapshot.execution as Record<string, unknown>
      : {}
    const updated: ResearchRunSummary = {
      ...base,
      snapshot: {
        ...snapshot,
        execution: {
          ...execution,
          tool_use_counts: { web: used.web, knowledge: used.knowledge },
          web_searches: used.web,
        },
      },
    }
    acceptedSummaries.set(runId, updated)
    return { select: false, summary: updated, type: 'upsertAgentRunSummary' }
  }

  /** The run parks at the approval of its web search, which shows the
   * question and the form the search is asked to answer in. */
  function webGate(runId: string, next: () => number): DemoStep {
    return {
      delayMs: 700,
      actions: [
        { approvals: [demoToolApproval(runId)], runId, type: 'setAgentRunApprovals' },
        makeEvent(runId, next(), 'inqtrix.agent.approval.requested', {
          approval_id: `apr-tool-${runId}`, kind: 'tool',
        }),
        makeEvent(runId, next(), 'inqtrix.run.waiting', { status: 'waiting_for_approval' }),
      ],
    }
  }

  /** The decision on the web gate: approved or edited, the search runs;
   * rejected, the run answers without it. */
  function holdWebGate(runId: string, next: () => number): void {
    heldToolGate.set(runId, (decision) => {
      const rejected = decision.decision === 'reject'
      const status = rejected
        ? 'rejected'
        : decision.decision === 'edit' ? 'edited' : 'approved'
      dispatch({
        approvals: [
          {
            ...demoToolApproval(runId),
            status,
            decision: decision.decision,
            decision_payload: toolDecisionPayload(decision),
            decided_at: Date.now() / 1000,
          },
        ],
        runId,
        type: 'setAgentRunApprovals',
      })
      if (rejected) refusedQuickWeb.add(runId)
      playSteps(runtime, [
        {
          delayMs: 200,
          actions: [
            makeEvent(runId, next(), 'inqtrix.run.resumed', {}),
            makeEvent(runId, next(), 'inqtrix.agent.approval.decided', {
              approval_id: `apr-tool-${runId}`,
              status,
            }),
          ],
        },
        ...kernelAnswerSteps(runId, next),
      ])
    })
  }

  /**
   * The kernel's work after its gates: one search in the project knowledge
   * and one web search where the run has those sources (a web search
   * rejected at its gate is skipped), the report into the canvas when the
   * run asks for one, then the answer, the outcome record and the end.
   */
  function kernelAnswerSteps(runId: string, next: () => number): DemoStep[] {
    const policy = sourcePolicies.get(runId)
      ?? { web: 'available', knowledge: 'available' }
    const knowledge = policy.knowledge === 'available'
    const searched = policy.web === 'available' && !refusedQuickWeb.has(runId)
    const canvas = responseForms.get(runId) === 'canvas'
    const webCall = `call-web-${runId}`
    const tool = (name: string, callId: string, preview: string, progress?: ResearchDeskAction): DemoStep[] => [
      {
        delayMs: 500,
        actions: [
          makeEvent(runId, next(), 'inqtrix.agent.tool.started', {
            tool: name, tool_call_id: callId, args_preview: preview,
          }),
          ...(progress ? [progress] : []),
        ],
      },
      {
        delayMs: 1300,
        actions: [
          makeEvent(runId, next(), 'inqtrix.agent.tool.finished', {
            tool: name, tool_call_id: callId, status: 'success',
          }),
        ],
      },
    ]
    return [
      ...(knowledge
        ? tool('search_project_knowledge', `call-knowledge-${runId}`, 'Pflichten für Hochrisiko-Systeme im EU AI Act')
        : []),
      ...(searched
        ? tool('web_instant', webCall, DEMO_QUICK_WEB_ACTION.args.query,
          demoProgressFrame(runId, { scope: 'invocation', scope_id: webCall, operation_id: 'web.search.instant', seq: 1, stage: 'retrieve' }))
        : []),
      ...(canvas ? demoReportSteps(runId, next) : []),
      // An answer in the chat shows while the model writes it; a document
      // has no live text.
      ...(canvas ? [] : demoLiveAnswerSteps(runId)),
      ...(waivedReviews.has(runId) ? [] : [
        { delayMs: 200, actions: [demoReviewNarration(runId, next(), false)] },
        { delayMs: 1600, actions: [demoReviewNarration(runId, next(), true)] },
      ]),
      {
        delayMs: 900,
        actions: [
          demoUsedSummaryAction(runId, { web: searched ? 1 : 0, knowledge: knowledge ? 1 : 0 }),
          makeEvent(runId, next(), 'inqtrix.node.model_resolution', demoModelResolution('agent_kernel', modelSelections.get(runId))),
          { artifacts: [answerMeta(runId, 1, 'writing')], runId, type: 'setAgentRunArtifacts' as const },
          answerDetailAction(runId, 1, 'writing'),
          ...(canvas ? [] : [demoEvidenceBundleAction(runId)]),
          makeEvent(runId, next(), 'inqtrix.agent.artifact.created', { artifact_id: `answer-${runId}`, kind: 'answer', revision: 1, updated_by: 'agent' }),
        ],
      },
      {
        delayMs: 1600,
        actions: [
          {
            artifacts: [...(canvas ? [reportMeta(runId, 2, 'ready')] : []), answerMeta(runId, 2, 'ready')],
            runId,
            type: 'setAgentRunArtifacts' as const,
          },
          answerDetailAction(runId, 2, 'ready'),
          makeEvent(runId, next(), 'inqtrix.agent.artifact.updated', { artifact_id: `answer-${runId}`, kind: 'answer', revision: 2, updated_by: 'agent' }),
          makeEvent(runId, next(), 'inqtrix.agent.phase.changed', { phase: 'done', previous_phase: 'execution' }),
          makeEvent(runId, next(), 'inqtrix.agent.outcome', endOutcome(runId)),
          makeEvent(runId, next(), 'inqtrix.run.completed', {}),
          completedSummary(requireSummary(runId), canvas),
        ],
      },
    ]
  }
}

/** What the server stores with a tool-gate decision: an edit its own
 * arguments, a run-wide approval its scope (`approval_scope: 'run'`). */
function toolDecisionPayload(decision: {
  decision: string
  actions?: { tool: string; args: Record<string, unknown> }[]
  approval_scope?: 'once' | 'run'
}): Record<string, unknown> {
  return {
    ...(decision.decision === 'edit' && decision.actions ? { actions: decision.actions } : {}),
    ...(decision.approval_scope === 'run' ? { approval_scope: 'run' } : {}),
  }
}

/** The document analysis a deep demo run with project knowledge runs after
 * its batch of subtasks, before it writes its report: the tool row with what
 * the analysis is for, and under it the call's progress, as the server sends
 * it: frames of the call's scope that read, map and verify the document's
 * windows, the document it opened among their references. The demo shows
 * four of them. */
export const DEMO_ANALYSIS_CALL = 'demo-analysis-1'
export const DEMO_ANALYSIS_OBJECTIVE =
  'Pflichten für Betreiber von Hochrisiko-Systemen aus der KI-Verordnung herausziehen'
const DEMO_ANALYSIS_DOCUMENT = { id: 'kd-demo-ki-verordnung', title: 'KI-Verordnung (EU) 2024/1689', windows: 32 }

/* Transient progress has a sequence within its scope, never a stored event sequence. */
function demoProgressFrame(runId: string, frame: {
  scope: 'phase' | 'invocation' | 'run'
  scope_id: string
  operation_id: string | null
  seq: number
  stage: string
  done?: number
  total?: number
  unit?: string
  liveness?: { provider_calls: number; retries: number; waiting_for: 'capacity'; waiting_since: number }
  latest?: { kind: string; ref_id: string; title: string }[]
}, parent?: string): ResearchDeskAction {
  const event = {
    ...(parent ? { parent_run_id: parent, stream_run_id: parent } : {}),
    type: 'inqtrix.operation.progress',
    run_id: runId,
    segment_id: `${runId}-segment-1`,
    attempt: 1,
    data: { facts: {}, latest: [], warnings: [], final: false, ...frame },
  } as unknown as ResearchRunEvent
  return { event, type: 'appendApiRunEvent' }
}

function demoAnalysisFrame(runId: string, seq: number, stage: 'read' | 'map' | 'verify', done: number) {
  return demoProgressFrame(`${runId}-reading`, {
    scope: 'phase', scope_id: 'document_analysis', operation_id: 'documents.analyze',
    seq, stage, done, total: DEMO_ANALYSIS_DOCUMENT.windows, unit: 'window',
    latest: [{ kind: 'document', ref_id: DEMO_ANALYSIS_DOCUMENT.id, title: DEMO_ANALYSIS_DOCUMENT.title }],
  }, runId)
}

/** The parts the demo's model writes a text in, as the run's writer bundles
 * them: about 160 characters each, cut after a space. */
function writtenParts(text: string, size = 160): string[] {
  const parts: string[] = []
  let rest = text
  while (rest.length > size) {
    const cut = rest.lastIndexOf(' ', size)
    const end = cut > 0 ? cut + 1 : size
    parts.push(rest.slice(0, end))
    rest = rest.slice(end)
  }
  if (rest) parts.push(rest)
  return parts
}

/**
 * The live text of the demo's answer turn: its frames as the hub delivers
 * them, without a sequence, from the run's segment, the last one saying the
 * turn wrote the answer. They come before the answer is published, as an
 * agent run's do.
 */
export function demoLiveAnswerSteps(runId: string, text: string = ANSWER_MARKDOWN): DemoStep[] {
  const encoder = new TextEncoder()
  const parts = writtenParts(text)
  let offset = 0
  return parts.map((delta, ordinal) => {
    const event = {
      type: 'inqtrix.answer.delta',
      run_id: runId,
      segment_id: `${runId}-segment-1`,
      attempt: 1,
      data: {
        message: { message_id: `msg_${runId.slice(-12)}_1_7`, attempt: 1 },
        ordinal,
        offset,
        delta,
        after_sequence: 0,
        ...(ordinal === parts.length - 1 ? { turn_outcome: 'answer' } : {}),
        received_at: Date.now() / 1000,
      },
    } as unknown as ResearchRunEvent
    offset += encoder.encode(delta).byteLength
    return { delayMs: ordinal === 0 ? 600 : 140, actions: [{ event, type: 'appendApiRunEvent' as const }] }
  })
}

function demoModelTurnFrame(runId: string, seq: number, stage: 'thinking' | 'writing_document'): ResearchDeskAction {
  return demoProgressFrame(runId, { scope: 'run', scope_id: 'model_turn', operation_id: null, seq, stage })
}

export function demoDocumentAnalysis(runId: string, next: () => number): DemoStep[] {
  return [
    {
      delayMs: 400,
      actions: [
        makeEvent(runId, next(), 'inqtrix.agent.tool.started', {
          tool: 'analyze_document', tool_call_id: DEMO_ANALYSIS_CALL, invocation_id: DEMO_ANALYSIS_CALL,
          args_preview: DEMO_ANALYSIS_OBJECTIVE,
        }),
        makeEvent(runId, next(), 'inqtrix.agent.child.progress', {
          ...childPlace(DEMO_ANALYSIS_CALL, `${runId}-reading`), run_status: 'running',
          event_type: 'inqtrix.agent.phase.changed', phase_id: 'document_analysis', state: 'active',
        }),
        demoAnalysisFrame(runId, 1, 'read', DEMO_ANALYSIS_DOCUMENT.windows),
      ],
    },
    { delayMs: 900, actions: [demoAnalysisFrame(runId, 2, 'map', 15)] },
    { delayMs: 900, actions: [demoAnalysisFrame(runId, 3, 'map', 30)] },
    {
      delayMs: 700,
      completesChild: `${runId}-reading`,
      actions: [
        demoAnalysisFrame(runId, 4, 'verify', DEMO_ANALYSIS_DOCUMENT.windows),
        makeEvent(runId, next(), 'inqtrix.agent.child.progress', {
          ...childPlace(DEMO_ANALYSIS_CALL, `${runId}-reading`), run_status: 'completed',
          event_type: 'inqtrix.run.completed', snapshot: { done: true },
        }),
        makeEvent(runId, next(), 'inqtrix.agent.tool.finished', {
          tool: 'analyze_document', tool_call_id: DEMO_ANALYSIS_CALL, invocation_id: DEMO_ANALYSIS_CALL,
          status: 'success',
        }),
      ],
    },
  ]
}

/** The research a demo Deep Research delegates: one child run that reports
 * where it stands as the server does (round, searches, sources by level,
 * statements by state, confidence, its own estimate of the progress, the
 * section it writes), so the page of a running research has every figure to
 * show. It then hands over to the deep lane: the report in the canvas and the
 * review. Pure: returns the steps. */
export function demoResearchSteps(runId: string, next: () => number): DemoStep[] {
  const callId = 'demo-research'
  const progress = (data: Record<string, unknown>, runStatus = 'running') =>
    makeEvent(runId, next(), 'inqtrix.agent.child.progress', {
      ...childPlace(callId, `${runId}-recherche`),
      run_status: runStatus,
      ...data,
    })
  const tiers = (primary: number, mainstream: number, stakeholder: number, unknown: number, low = 0) => (
    { low, mainstream, primary, stakeholder, unknown }
  )
  return [
    {
      delayMs: 300,
      actions: [
        makeEvent(runId, next(), 'inqtrix.run.started', {}),
        makeEvent(runId, next(), 'inqtrix.agent.phase.changed', { phase: 'execution' }),
        makeEvent(runId, next(), 'inqtrix.agent.tool.started', {
          tool: 'run_web_research', tool_call_id: callId, args_preview: REPORT_TITLE,
        }),
        progress({ event_type: 'inqtrix.run.started', current_node: 'analyze', message: 'Frage wird eingeordnet',
          research_question: `${REPORT_TITLE}. Welche Pflichten gelten für Anbieter und Betreiber? Nenne für jede Frist die Fundstelle im Original.`,
          snapshot: { current_node: 'analyze', last_message: 'Frage wird eingeordnet', max_rounds: 3, progress_estimate: 0.05 } }),
      ],
    },
    {
      delayMs: 1400,
      actions: [progress({ current_node: 'search', message: 'Suche 2 von 4', snapshot: {
        active_round: 1, completed_rounds: 0, current_node: 'search', executed_queries: 2, last_message: 'Suche 2 von 4',
        max_rounds: 3, progress_estimate: 0.2, source_tier_counts: tiers(2, 2, 0, 1), total_queries: 4, total_sources: 5,
      } })],
    },
    {
      delayMs: 1400,
      actions: [progress({ current_node: 'evaluate', message: 'Runde 1 bewertet', snapshot: {
        active_round: 1, claim_status_counts: { attributed: 3, contested: 0, unverified: 1, verified: 2 }, completed_rounds: 1,
        confidence: 5, current_node: 'evaluate', executed_queries: 4, last_message: 'Runde 1 bewertet', max_rounds: 3,
        progress_estimate: 0.4, source_tier_counts: tiers(3, 3, 1, 2), total_queries: 4, total_sources: 9,
      } })],
    },
    {
      delayMs: 1400,
      actions: [progress({ current_node: 'search', message: 'Suche 6 von 7', snapshot: {
        active_round: 2, claim_status_counts: { attributed: 3, contested: 0, unverified: 1, verified: 2 }, completed_rounds: 1,
        confidence: 5, current_node: 'search', executed_queries: 6, last_message: 'Suche 6 von 7', max_rounds: 3,
        progress_estimate: 0.55, source_tier_counts: tiers(4, 4, 1, 3), total_queries: 7, total_sources: 12,
      } })],
    },
    {
      delayMs: 1400,
      actions: [progress({ current_node: 'evaluate', message: 'Runde 2 bewertet', snapshot: {
        active_round: 2, claim_status_counts: { attributed: 4, contested: 0, unverified: 1, verified: 4 }, completed_rounds: 2,
        confidence: 8, current_node: 'evaluate', executed_queries: 7, last_message: 'Runde 2 bewertet', max_rounds: 3,
        progress_estimate: 0.7, source_tier_counts: tiers(5, 5, 2, 2, 1), total_queries: 7, total_sources: 15,
      } })],
    },
    {
      delayMs: 1000,
      actions: [progress({ current_node: 'answer', message: 'Abschnitt 2 von 4', snapshot: {
        active_round: 2, claim_status_counts: { attributed: 4, contested: 0, unverified: 1, verified: 4 }, completed_rounds: 2,
        confidence: 8, current_node: 'answer', executed_queries: 7, last_message: 'Abschnitt 2 von 4', max_rounds: 3,
        progress_estimate: 0.85, sections_total: 4, source_tier_counts: tiers(5, 5, 2, 2, 1), total_queries: 7, total_sources: 15,
        writing_section: 2,
      } })],
    },
    {
      delayMs: 1000,
      actions: [
        progress({ event_type: 'inqtrix.run.completed', current_node: 'answer', message: 'completed', snapshot: {
          active_round: 2, claim_status_counts: { attributed: 4, contested: 0, unverified: 1, verified: 4 }, completed_rounds: 2,
          confidence: 8, current_node: 'answer', done: true, executed_queries: 7, max_rounds: 3, progress_estimate: 1,
          source_tier_counts: tiers(5, 5, 2, 2, 1), total_citations: 11, total_queries: 7, total_sources: 15,
        } }, 'completed'),
        makeEvent(runId, next(), 'inqtrix.agent.tool.finished', {
          tool: 'run_web_research', tool_call_id: callId, status: 'success',
        }),
      ],
    },
  ]
}

/** A Deep Research once it runs: its research reports its rounds, then the
 * kernel writes the report into the canvas and lets its review re-read it.
 * Pure: returns the steps. */
export function demoResearchLane(runId: string, next: () => number, initialSummary: ResearchRunSummary): DemoStep[] {
  return [
    ...demoResearchSteps(runId, next),
    ...withoutResumeEvents(demoDeepLane(runId, next, initialSummary, true, true)),
  ]
}

/** Drop the two events that take a parked run up again (run started,
 * phase changed) from a step sequence that begins with them: for a run
 * that never parked, or that took its execution up before these steps. */
function withoutResumeEvents(steps: DemoStep[]): DemoStep[] {
  return steps.map((step, index) => (
    index === 0 ? { ...step, actions: step.actions.slice(2) } : step
  ))
}

/** The batch of subtasks a deep demo run delegates first, with
 * both sources switched on: one question to the project knowledge and one
 * web research with a time window, so its gate shows both lines a batch can
 * carry — the collections a knowledge assignment searches and the window a
 * research prefers. */
export const DEMO_BATCH_ACTION = {
  tool: 'delegate_batch',
  args: {
    assignments: [
      {
        objective: 'Welche Pflichten nennen unsere Unterlagen zum EU AI Act für Anbieter von Hochrisiko-Systemen?',
        mode: 'knowledge',
      },
      {
        objective: 'Welche Leitlinien zum EU AI Act hat die EU-Kommission zuletzt veröffentlicht?',
        mode: 'research',
        recency: 'month',
      },
    ],
  },
}

type DemoBatchAction = typeof DEMO_BATCH_ACTION

/** The collections the demo run may search, as its gate names them. */
export const DEMO_BATCH_KNOWLEDGE_SCOPE = ['EU-Recht']

const DEMO_BATCH_CALL = 'demo-batch-1'

/** What the child of an assignment is called. */
const DEMO_BATCH_CHILD: Record<string, { name: string }> = {
  knowledge: { name: 'wissen' },
  research: { name: 'recherche' },
}

/** The batch under the source switches of the run: an assignment whose
 * source is switched off is not delegated, as the server would refuse it.
 * `null` where nothing is left to delegate. */
export function demoBatchAction(policy: { web: string; knowledge: string }): DemoBatchAction | null {
  const assignments = DEMO_BATCH_ACTION.args.assignments.filter((assignment) => (
    (assignment.mode === 'knowledge' ? policy.knowledge : policy.web) === 'available'
  ))
  return assignments.length > 0 ? { tool: 'delegate_batch', args: { assignments } } : null
}

function demoBatchApproval(runId: string, action: DemoBatchAction): AgentApprovalWire {
  // The gate names the collections only where the batch asks them.
  const asksKnowledge = action.args.assignments.some((assignment) => assignment.mode === 'knowledge')
  return {
    ...demoApprovalBase(runId),
    subject_id: DEMO_BATCH_CALL,
    payload: {
      actions: [action],
      ...(asksKnowledge ? { knowledge_scope: DEMO_BATCH_KNOWLEDGE_SCOPE } : {}),
    },
  }
}

/** A deep kernel run takes up its work and calls the batch. */
function demoBatchStart(runId: string, next: () => number): DemoStep[] {
  return [{
    delayMs: 300,
    actions: [
      makeEvent(runId, next(), 'inqtrix.run.started', {}),
      makeEvent(runId, next(), 'inqtrix.agent.phase.changed', { phase: 'execution' }),
      makeEvent(runId, next(), 'inqtrix.agent.tool.started', {
        tool: 'delegate_batch', tool_call_id: DEMO_BATCH_CALL, args_preview: '',
      }),
    ],
  }]
}

/** The run parks at the approval of its batch. */
function demoBatchGate(runId: string, next: () => number, action: DemoBatchAction): DemoStep {
  return {
    delayMs: 600,
    actions: [
      { approvals: [demoBatchApproval(runId, action)], runId, type: 'setAgentRunApprovals' },
      makeEvent(runId, next(), 'inqtrix.agent.approval.requested', {
        approval_id: `apr-tool-${runId}`, kind: 'tool',
      }),
      makeEvent(runId, next(), 'inqtrix.run.waiting', { status: 'waiting_for_approval' }),
    ],
  }
}

/**
 * How the batch ends. Approved, each assignment runs as a child of the
 * call — joined to its row by the call id and its place — and hands back
 * one result line; refused, the call settles as a failed step and no child
 * starts. A knowledge child and a research child report no tasks: their
 * line says that they work, and their result says the rest.
 */
function demoBatchSettled(
  runId: string,
  next: () => number,
  initialSummary: ResearchRunSummary,
  action: DemoBatchAction,
  approved: boolean,
): DemoStep[] {
  if (!approved) {
    return [{
      delayMs: 300,
      actions: [
        makeEvent(runId, next(), 'inqtrix.agent.tool.finished', {
          tool: 'delegate_batch', tool_call_id: DEMO_BATCH_CALL, status: 'error',
        }),
      ],
    }]
  }
  const children = action.args.assignments.map((assignment, place) => ({
    assignment, place, ...DEMO_BATCH_CHILD[assignment.mode],
  }))
  const progress = (place: number, name: string, data: Record<string, unknown>, runStatus = 'running') =>
    makeEvent(runId, next(), 'inqtrix.agent.child.progress', {
      ...childPlace(`${DEMO_BATCH_CALL}:${place}`, `${runId}-${name}`),
      run_status: runStatus,
      ...data,
    })
  return [
    {
      delayMs: 400,
      actions: [
        ...children.flatMap(({ place, name }) => [
          progress(place, name, { event_type: 'inqtrix.run.queued' }, 'queued'),
          progress(place, name, { event_type: 'inqtrix.run.started' }),
        ]),
        { select: true, summary: { ...initialSummary, status: 'waiting_for_children' as const }, type: 'upsertAgentRunSummary' },
      ],
    },
    ...children.map(({ assignment, place, name }) => (assignment.mode === 'knowledge'
      ? {
        delayMs: 1500,
        actions: [
          progress(place, name, {
            event_type: 'inqtrix.knowledge.grounding.checked', status: 'verified',
            metrics: { quotes_total: 4, quotes_verified: 4 },
          }),
          progress(place, name, {
            event_type: 'inqtrix.run.completed', current_node: 'knowledge', message: 'completed',
            snapshot: { current_node: 'knowledge', total_queries: 1, total_citations: 8 },
          }, 'completed'),
        ],
      }
      : {
        delayMs: 1300,
        actions: [
          progress(place, name, {
            event_type: 'inqtrix.run.completed', message: 'completed',
            snapshot: { total_queries: 4, executed_queries: 4, total_citations: 6 },
          }, 'completed'),
        ],
      })),
    {
      delayMs: 200,
      actions: [
        { select: true, summary: { ...initialSummary, status: 'running' as const }, type: 'upsertAgentRunSummary' },
        ...children.map(({ assignment, name }) => makeEvent(runId, next(), 'inqtrix.agent.narration', {
          narration_id: `n-child-${runId}-${name}`, kind: 'finding', template_key: 'kernel_child_finished',
          params: { title: assignment.objective, coverage: 'complete' }, language: 'de',
          related: [{ kind: 'invocation', key: DEMO_BATCH_CALL }], final: true,
        })),
        makeEvent(runId, next(), 'inqtrix.agent.tool.finished', {
          tool: 'delegate_batch', tool_call_id: DEMO_BATCH_CALL, status: 'success',
        }),
      ],
    },
  ]
}

/** The quick web search a demo run asks approval for. It names a form for
 * the answer, so the gate shows what the search is asked for and its edit
 * offers the forms as a choice. */
export const DEMO_QUICK_WEB_ACTION = {
  tool: 'web_instant',
  args: {
    query:
      'Welche Kritik an den Compliance-Kosten des EU AI Act für den Mittelstand '
      + 'wurde seit Anfang 2026 veröffentlicht?',
    answer_form: 'timeline',
  },
}

function demoToolApproval(runId: string): AgentApprovalWire {
  return {
    ...demoApprovalBase(runId),
    subject_id: `call-web-${runId}`,
    payload: { actions: [DEMO_QUICK_WEB_ACTION] },
  }
}

function demoApprovalBase(runId: string): AgentApprovalWire {
  return {
    approval_id: `apr-tool-${runId}`,
    run_id: runId,
    kind: 'tool',
    status: 'pending',
    subject_type: 'tool',
    subject_id: '',
    payload: {},
    decision: '',
    note: '',
    decided_by_user_id: null,
    created_at: Date.now() / 1000,
    decided_at: null,
  }
}

function demoTimeChoice(answer: AgentClarificationAnswerRequest) {
  const value = (answer.option_id || answer.answer || '').trim().toLowerCase()
  if (['extend', 'erweitern', 'weitermachen', 'continue'].includes(value)) return 'extend'
  if (['cancel', 'abbrechen', 'lauf abbrechen', 'cancel the run'].includes(value)) return 'cancel'
  if (['partial', 'teilstand übernehmen', 'take the partial result'].includes(value)) return 'partial'
  return null
}

function demoTimeQuestion(runId: string): AgentClarificationWire {
  return {
    ...demoClarification(runId),
    clarification_id: `time-${runId}`,
    question: 'Weitermachen? Der Auftrag läuft seit 2 h. Wartezeiten auf dich sind abgezogen.',
    questions: [],
    options: [
      { id: 'extend', label: 'Auf 4 h erweitern', description: 'Am gespeicherten Stand fortsetzen.' },
      { id: 'partial', label: 'Teilstand übernehmen', description: 'Die gesicherten Ergebnisse anzeigen.' },
      { id: 'cancel', label: 'Lauf abbrechen', description: 'Den Auftrag beenden.' },
    ],
    default_assumption: '',
  }
}

function demoClarification(runId: string): AgentClarificationWire {
  return {
    clarification_id: `clr-${runId}`,
    run_id: runId,
    question:
      'Sollen auch Nicht-EU-Märkte betrachtet werden? '
      + 'Welche Aspekte sind am wichtigsten?',
    options: [],
    questions: [
      {
        id: 'q1',
        prompt: 'Sollen auch Nicht-EU-Märkte betrachtet werden?',
        options: [
          { id: 'q1_o1', label: 'Nur EU', description: '' },
          {
            id: 'q1_o2',
            label: 'EU + wichtigste Drittmärkte',
            description: 'USA, UK und Schweiz zusätzlich',
          },
        ],
        multi_select: false,
      },
      {
        id: 'q2',
        prompt: 'Welche Aspekte sind am wichtigsten?',
        options: [
          { id: 'q2_o1', label: 'Pflichten', description: '' },
          { id: 'q2_o2', label: 'Fristen', description: '' },
          { id: 'q2_o3', label: 'Sanktionen', description: '' },
        ],
        multi_select: true,
      },
    ],
    answers: {},
    default_assumption: 'Nur EU',
    status: 'pending',
    answer: '',
    option_id: '',
    answered_by_user_id: null,
    created_at: Date.now() / 1000,
    answered_at: null,
  }
}
