import { DropdownMenuSeparator } from '@/components/ui/dropdown-menu'
import { OptionMenuHeader } from '@/components/ui/option-menu'
import { StatusRow, SummaryGroup, type StatusRowTone } from '@/components/ui/status-summary'
import { agentTierIdOf, tierLabel } from './runSetupLabels'
import type { AgentTierCapability, TierId } from '@/features/researchRuns/types'
import { useLocale } from '@/i18n/LocaleProvider'
import { effortLevelLabel } from '@/lib/modelCard'
import type {
  AgentOverview,
  ApprovalRow,
} from './agentStatusOverview'
import type {
  AgentExecutionSnapshot,
  AgentSourcePolicy,
} from './executionPolicy'
import { formatCost } from './budget/labels'
import { operationName } from './presentation/operationDescriptors'
import { resolveAgentExecutionDisplay } from './executionPolicy'
import type { AgentRunRecord } from './model'
import { knowledgeUseRow, webUseRow } from './runPresentation'

/** Map the published permission mode to the value shown under the shield. */
function approvalValue(
  row: ApprovalRow,
  o: ReturnType<typeof useLocale>['t']['agent']['overview'],
): { tone: StatusRowTone; value: string } {
  if (row.state === 'always') return { tone: 'success', value: o.stateAlways }
  if (row.state === 'asks') {
    return {
      tone: 'success',
      value: row.conditional ? o.stateAsksConditional : o.stateAsks,
    }
  }
  return { tone: 'muted', value: o.stateFree }
}

/** The kernel gate reason in words; an unknown code stays unnamed rather than raw. */
function kernelReasonText(
  reasons: Record<string, string>,
  reason: string | null,
): string | undefined {
  return reason ? reasons[reason] : undefined
}

export function AgentStatusMenu({
  autonomyLabel,
  childRuns,
  tiers,
  memoryEnabled,
  modelValue = '',
  overview,
  responseFormValue,
  responseForm,
  tier = null,
  execution = null,
  sourcePolicy,
}: {
  /** Display label of the permission mode selected for a new request. */
  autonomyLabel: string
  /** The accepted run's delegated children: a research child reports the
   * web searches it ran, which the "web used" row counts and names. */
  childRuns?: AgentRunRecord['children']
  tiers?: AgentTierCapability[] | null
  /** Account preference `enable_agent_memory` (live). */
  memoryEnabled: boolean
  /** Live model-override readout from the composer picker;
   * '' hides the row (no picker wired). */
  modelValue?: string
  overview: AgentOverview
  /** Display label of the selected response form (live). */
  responseFormValue: string
  /** Raw selected values are needed to preview directive overrides. */
  responseForm: 'auto' | 'chat' | 'canvas'
  /** The selected tier before a run starts. */
  tier?: TierId | null
  /** The executing run's snapshot, or null for a preview. */
  execution?: AgentExecutionSnapshot | null
  sourcePolicy: AgentSourcePolicy
}) {
  const { t, locale } = useLocale()
  const o = t.agent.overview
  // Only a kernel run is shown as what it did. A stored run of the retired
  // mission engine is not a kernel run: its model, depth and spend would
  // read as the kernel's, so the menu shows what the next run would do.
  const acceptedExecution = execution?.effectiveMode === 'agent_kernel' ? execution : null
  const display = resolveAgentExecutionDisplay({
    execution: acceptedExecution,
    selectedTier: tier,
    selectedResponseForm: responseForm,
  })
  const effectiveSourcePolicy = acceptedExecution?.sourcePolicy ?? sourcePolicy
  const effectiveResponseForm = display.responseForm === 'chat'
    ? t.agent.composer.responseFormChat
    : display.responseForm === 'canvas'
      ? t.agent.composer.responseFormCanvas
      : display.responseForm === 'auto'
        ? t.agent.composer.responseFormAuto
        : responseFormValue
  const effectiveModel = acceptedExecution
    ? acceptedExecution.model
      ? `${acceptedExecution.model}${acceptedExecution.reasoningEffort
        ? ` · ${effortLevelLabel(acceptedExecution.reasoningEffort, t.agent.timeline.effortLevels)}`
        : ''}`
      : o.modelAutoValue
    : modelValue
  const shownTier = agentTierIdOf(display.tier)
  const limits = tiers?.find(item => item.id === shownTier)?.limits
  // What the run did with each source, counted where its settings line
  // counts; before a run there is nothing to count.
  const webUsed = acceptedExecution ? webUseRow(acceptedExecution, childRuns, t) : null
  const knowledgeUsed = acceptedExecution ? knowledgeUseRow(acceptedExecution, childRuns, t) : null
  const tokenLimit = acceptedExecution?.limits?.tokens?.limit ?? limits?.run_token_ceiling
  const costLimit = acceptedExecution ? undefined : limits?.limits.cost_micros ?? overview.budget?.max_cost_micros_per_run
  const exclusions = (overview.budget?.unpriced_exclusions ?? []).map(
    key => (o.unpricedOperations as Record<string, string>)[key] ?? key,
  )
  const liveLimits = acceptedExecution?.limits ?? {}
  // One limit row: the numbers in the pill, the words on the line under it.
  // The pill is narrow and cuts what does not fit, so a row that carried
  // both lost the ceiling a limit can be extended to.
  const limitRow = (
    key: string,
    fallback: { limit: number; ceiling?: number },
  ): { hint?: string; value: string } => {
    const live = liveLimits[key]
    if (live) {
      const used = live.used !== null
      return {
        hint: (live.extendable
          ? (used ? o.limitHintUsedExtendable : o.limitHintExtendable)
          : (used ? o.limitHintUsedHard : o.limitHintHard)
        ).replace('{ceiling}', String(live.ceiling)),
        value: used ? `${live.used} / ${live.limit}` : String(live.limit),
      }
    }
    const ceiling = Math.max(fallback.limit, fallback.ceiling ?? fallback.limit)
    return {
      hint: ceiling > fallback.limit
        ? o.limitHintExtendable.replace('{ceiling}', String(ceiling))
        : o.limitHintHard,
      value: String(fallback.limit),
    }
  }

  const sourceValue = (
    id: 'web_search' | 'knowledge_search',
    available: boolean,
  ): { tone: StatusRowTone; value: string } => {
    if (!available) return { tone: 'warning', value: o.stateUnavailable }
    const source = id === 'web_search' ? 'web' : 'knowledge'
    return effectiveSourcePolicy[source] === 'disabled'
      ? { tone: 'muted', value: o.stateDisabledSession }
      : { tone: 'success', value: o.stateAvailable }
  }

  return (
    <>
      <OptionMenuHeader count={0} title={o.title} value={acceptedExecution ? o.activeRun : o.nextRun} />
      <div className="py-1">
        <SummaryGroup label={o.groupExecution}>
          {!acceptedExecution && <StatusRow label={t.agent.composer.autonomy} value={autonomyLabel} />}
          {overview.kernel !== 'active' && (
            <StatusRow
              label={o.brainKernel}
              tone="muted"
              value={o.stateUnavailable}
              hint={kernelReasonText(o.kernelReasons, overview.kernelReason)}
            />
          )}
          <StatusRow label={t.agent.composer.responseForm} value={effectiveResponseForm} />
          {effectiveModel && (
            <StatusRow label={o.rowModel} value={effectiveModel} />
          )}
          {shownTier && <StatusRow label={t.agent.composer.tierTitle} value={tierLabel(shownTier, t)} />}
          {!overview.durable && <StatusRow label={o.rowDurable} tone="warning" value={o.stateVolatile} />}
          {!acceptedExecution && (
            <StatusRow
              label={o.rowMemory}
              tone={memoryEnabled ? 'success' : 'muted'}
              value={memoryEnabled ? o.stateOn : o.stateOff}
            />
          )}
        </SummaryGroup>
        {overview.limits ? (
          <>
            <DropdownMenuSeparator className="mx-0 my-1" />
            <SummaryGroup label={o.groupLimits}>
              {limits && (
                <StatusRow
                  label={o.rowToolCalls}
                  {...limitRow('tool_calls', {
                    limit: limits.limits.tool_calls,
                    ceiling: limits.ceilings.tool_calls,
                  })}
                />
              )}
              <StatusRow
                label={o.rowTokens}
                tone={tokenLimit ? 'warning' : 'muted'}
                {...(tokenLimit
                  ? limitRow('tokens', { limit: tokenLimit, ceiling: limits?.token_extension_ceiling })
                  : { value: o.limitDisabled })}
              />
              {costLimit ? (
                <StatusRow
                  label={o.usageCost}
                  value={formatCost(costLimit, locale)}
                  hint={exclusions.length
                    ? o.usageCostHint + ' ' + o.usageExclusions.replace('{operations}', () => exclusions.join(', '))
                    : o.usageCostHint}
                />
              ) : null}
            </SummaryGroup>
            <div className="px-2.5 pb-1 pt-1.5 t-meta-sm text-muted-foreground">
              {o.limitExplanation}
            </div>
          </>
        ) : null}
        <DropdownMenuSeparator className="mx-0 my-1" />
        <SummaryGroup label={o.groupTools}>
          {overview.tools.map((row) => (
            <StatusRow
              key={row.id}
              label={
                row.id === 'web_search'
                  ? o.toolWebSearch
                  : row.id === 'knowledge_search'
                    ? o.toolKnowledge
                    : o.toolEditor
              }
              {...(row.id === 'editor_access'
                ? row.available
                  ? { tone: 'success' as const, value: o.stateReady }
                  : { tone: 'warning' as const, value: o.stateUnavailable }
                : sourceValue(row.id, row.available))}
            />
          ))}
          {webUsed ? (
            <StatusRow label={o.toolWebUsed} tone="success" {...webUsed} />
          ) : null}
          {knowledgeUsed ? (
            <StatusRow label={o.toolKnowledgeUsed} tone="success" {...knowledgeUsed} />
          ) : null}
        </SummaryGroup>
      </div>
    </>
  )
}

export function AgentPermissionDetails({ approvals }: { approvals: ApprovalRow[] }) {
  const { t } = useLocale()
  const o = t.agent.overview
  const approvalLabel = (row: ApprovalRow): string => {
    switch (row.id) {
      case 'web_search':
        return o.rowWebSearch
      case 'knowledge_search':
        return o.rowKnowledgeSearch
      case 'research':
        return o.rowResearch
      case 'skill_activation':
        return o.rowSkillActivation
      case 'editor_patch':
        return o.rowEditorPatch
      default:
        // A gated tool without a row of its own surfaces under its label
        // (an unknown one under its raw name) — a policy addition must
        // never silently vanish from the overview.
        return operationName(row.id, t)
    }
  }

  return (
    <>
      <DropdownMenuSeparator className="mx-0 my-1" />
      <SummaryGroup label={o.groupApprovals}>
        {approvals.map((row) => (
          <StatusRow key={row.id} label={approvalLabel(row)} {...approvalValue(row, o)} />
        ))}
      </SummaryGroup>
    </>
  )
}
