import type {
  AgentSourceControl,
  AgentLimitCapabilities,
  AgentPermissionModeEntry,
  AgentTierCapability,
  AgentToolManifestEntry,
  InqtrixCapabilities,
} from '@/features/researchRuns/types'


/**
 * Pure derivation for the composer's run overview (AgentStatusMenu):
 * server-published facts in, typed row descriptors out. NOTHING here
 * re-derives gating semantics — the approvals group renders the
 * `permission_modes` block the server generates from its enforcing
 * policy code, and hides entirely when an older server does not
 * publish it (honest absence beats a guessed row).
 */

/** One approval line: what asks for consent in the selected mode. */
export type ApprovalRowState = 'asks' | 'free' | 'always'

export type ApprovalRow = {
  /** Known ids map to translated labels; unknown gated tools surface
   * under their raw name so a policy addition is never silently
   * missing from the overview. */
  id: 'web_search' | 'knowledge_search' | 'research' | 'skill_activation' | 'editor_patch' | string
  state: ApprovalRowState
  /** True when the gate applies only conditionally (e.g. only the
   * UN-scoped project-wide search asks). */
  conditional?: boolean
}

export type ToolAvailabilityRow = {
  id: 'web_search' | 'knowledge_search' | 'editor_access'
  available: boolean
}

export type AgentOverview = {
  /** Whether the kernel runs on this deployment — `active`, or
   * `unavailable` when the server did not register it. The composer
   * explains unavailability instead of offering an unusable choice. */
  kernel: 'active' | 'unavailable'
  /** Why the kernel is unavailable, as the server names it
   * (`feature_status.agent_kernel.reason_code`); null otherwise. */
  kernelReason: string | null
  durable: boolean
  /** Null when the server does not publish permission_modes (or the
   * selected mode is unknown) — the group hides. */
  approvals: ApprovalRow[] | null
  tools: ToolAvailabilityRow[]
  /** Null on older servers. The UI hides the group instead of inventing
   * defaults that may disagree with operator policy. */
  limits: AgentLimitCapabilities | null
  budget?: AgentOverviewSource['budget']
}

/** The approval row each availability row stands for: a tool behind that
 * row that this server built makes the row available. */
const AVAILABILITY_APPROVAL_ROWS: Record<ToolAvailabilityRow['id'], string> = {
  web_search: 'web_search',
  knowledge_search: 'knowledge_search',
  editor_access: 'editor_patch',
}

/** The approval row each gated tool belongs to, as the published entries
 * name it; a tool without one stands under its own name. Read from the
 * entries the overview is built from, so the overview follows them alone. */
function approvalRowsOf(tools: readonly AgentToolManifestEntry[]): (tool: string) => string {
  const rows = new Map(tools.flatMap((entry) => (entry.tool ? [[entry.tool, entry.approval_row] as const] : [])))
  return (tool) => rows.get(tool) || tool
}

/** Whether this server built a tool behind the approval row. */
function rowAvailable(tools: readonly AgentToolManifestEntry[], approvalRow: string): boolean {
  return tools.some((tool) => tool.approval_row === approvalRow && tool.available !== false)
}

function kernelApprovalRows(
  entry: AgentPermissionModeEntry,
  tools: readonly AgentToolManifestEntry[],
): ApprovalRow[] {
  const approvalRowOf = approvalRowsOf(tools)
  const states = new Map<string, ApprovalRow>()
  const upsert = (row: ApprovalRow) => {
    const existing = states.get(row.id)
    // A row already marked as asking never downgrades to free (the
    // research pair maps two tools onto one line).
    if (!existing || (existing.state === 'free' && row.state !== 'free')) {
      states.set(row.id, row)
    }
  }
  for (const tool of entry.kernel_always_gated) {
    upsert({ id: approvalRowOf(tool), state: 'always' })
  }
  for (const tool of entry.kernel_gated_tools) {
    upsert({ id: approvalRowOf(tool), state: 'asks' })
  }
  for (const tool of entry.kernel_conditional_tools) {
    upsert({ id: approvalRowOf(tool), state: 'asks', conditional: true })
  }
  // Free rows appear explicitly so "runs without asking" is visible,
  // not just implied by absence.
  for (const id of ['web_search', 'knowledge_search', 'research', 'skill_activation'] as const) {
    if (!states.has(id)) upsert({ id, state: 'free' })
  }
  const order = ['web_search', 'knowledge_search', 'research', 'skill_activation', 'editor_patch']
  return [...states.values()].sort((a, b) => {
    const ia = order.indexOf(a.id)
    const ib = order.indexOf(b.id)
    return (ia === -1 ? order.length : ia) - (ib === -1 ? order.length : ib)
  })
}

/** The structural subset of `capabilities.agent` the overview reads —
 * the demo provides this shape without faking the full block. */
export type AgentOverviewSource = {
  default_mode?: string | null
  durable: boolean
  tools: AgentToolManifestEntry[]
  permission_modes?: Record<string, AgentPermissionModeEntry>
  limits?: AgentLimitCapabilities
  budget?: NonNullable<InqtrixCapabilities['agent']>['budget']
  source_controls: AgentSourceControl[]
  /** The server accepts `knowledge_filters.scope = "all"` (session
   * knowledge switch); absent on older servers. */
  knowledge_scope_all?: boolean
}

/** Composer source availability, derived ONCE from the published
 * `source_controls` for the dock, the overview rows and the demo twin
 * alike. */
export type AgentSourceAvailability = {
  web: boolean
  knowledge: boolean
  /** Server reason while knowledge is unavailable; null when available or
   * unreported. */
  knowledgeReason: string | null
}

export function sourceAvailabilityFromOverviewSource(
  agent: AgentOverviewSource | null | undefined,
): AgentSourceAvailability {
  const published = agent?.source_controls ?? []
  const knowledge = published.find((entry) => entry.id === 'knowledge')
  return {
    web: published.find((entry) => entry.id === 'web')?.available === true,
    knowledge: knowledge?.available === true,
    knowledgeReason: knowledge?.reason_code ?? null,
  }
}

/** The permission mode a run starts in: the selection while the server still
 * offers it, otherwise the server's default. A selection can outlive the offer
 * when an operator turns a mode off while the desk stays open. */
export function effectiveAgentAutonomy(
  selected: string | null | undefined,
  agent: { autonomy_modes?: string[]; default_autonomy?: string } | null | undefined,
): string {
  const fallback = agent?.default_autonomy ?? 'balanced'
  if (!selected) return fallback
  return !agent?.autonomy_modes || agent.autonomy_modes.includes(selected) ? selected : fallback
}

/** Whether a run can start: on a server only with the registered kernel;
 * without it the composer shows the server's reason and sends nothing. The
 * demo always can. `unknown` while the server's capabilities have not
 * answered: the composer sends nothing yet and says nothing about it. */
export function agentRunsState(
  features: InqtrixCapabilities['features'] | null | undefined,
  serverEnabled: boolean,
): 'available' | 'unavailable' | 'unknown' {
  if (!serverEnabled) return 'available'
  if (!features) return 'unknown'
  return features.agent_kernel === true ? 'available' : 'unavailable'
}

/** Whether a run of the Stufe *tier* owes a review pass, as the published
 * Stufen say (a `verify` level of `labels` owes none). Not assumed where the
 * Stufe or the list is unknown. */
export function reviewOwed(
  tier: string | undefined,
  tiers: readonly Pick<AgentTierCapability, 'id' | 'verify'>[] | null | undefined,
): boolean {
  const verify = tier ? tiers?.find((entry) => entry.id === tier)?.verify : undefined
  return verify !== undefined && verify !== 'labels'
}

export function buildAgentOverview({
  agent,
  autonomy,
  kernelReason = null,
  kernelSelectable,
}: {
  agent: AgentOverviewSource | null
  autonomy: string
  /** The server's reason while the kernel is not registered. */
  kernelReason?: string | null
  /** True when the server registered the kernel (`features.agent_kernel`)
   * — feeds the availability row. */
  kernelSelectable: boolean
}): AgentOverview {
  // A kernel the server did not register is unavailable, so its reason
  // shows.
  const kernel: AgentOverview['kernel'] = kernelSelectable ? 'active' : 'unavailable'
  const entry = agent?.permission_modes?.[autonomy] ?? null
  const approvals = entry ? kernelApprovalRows(entry, agent?.tools ?? []) : null
  const sources = sourceAvailabilityFromOverviewSource(agent)
  const tools = (
    Object.keys(AVAILABILITY_APPROVAL_ROWS) as ToolAvailabilityRow['id'][]
  ).map((id) => ({
    id,
    available: id === 'web_search'
      ? sources.web
      : id === 'knowledge_search'
        ? sources.knowledge
        : rowAvailable(agent?.tools ?? [], AVAILABILITY_APPROVAL_ROWS[id]),
  }))
  return {
    kernel,
    kernelReason: kernel === 'unavailable' ? kernelReason : null,
    durable: agent?.durable === true,
    approvals,
    tools,
    limits: agent?.limits ?? null,
    budget: agent?.budget,
  }
}
