import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import type {
  AgentLimitCapabilities,
  AgentPermissionModeEntry,
  AgentTierCapability,
} from '@/features/researchRuns/types'
import {
  sourceAvailabilityFromOverviewSource,
  buildAgentOverview,
  agentRunsState,
  effectiveAgentAutonomy,
  reviewOwed,
  type AgentOverviewSource,
} from './agentStatusOverview'
import { DEMO_OPERATION_DESCRIPTORS } from './demoOperationDescriptors'
import { registerOperationDescriptors } from './presentation/operationDescriptors'

/** The published entry of one operation, as the demo's twin of the server holds it. */
function published(id: string) {
  const entry = DEMO_OPERATION_DESCRIPTORS.find((candidate) => candidate.id === id)
  if (!entry) throw new Error(`no published entry ${id}`)
  return entry
}

beforeEach(() => registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS))
afterEach(() => registerOperationDescriptors([]))

describe('sourceAvailabilityFromOverviewSource', () => {
  it('reads the published controls with their reason, and nothing from the tool manifest', () => {
    expect(sourceAvailabilityFromOverviewSource({
      durable: true,
      tools: [],
      source_controls: [
        { id: 'web', default: 'available', available: true },
        { id: 'knowledge', default: 'available', available: false, reason_code: 'store_unreachable' },
      ],
    })).toEqual({ web: true, knowledge: false, knowledgeReason: 'store_unreachable' })
    // A published tool is no available source: the controls say whether its source works.
    expect(sourceAvailabilityFromOverviewSource({
      durable: true,
      tools: [published('knowledge.search')],
      source_controls: [],
    })).toEqual({ web: false, knowledge: false, knowledgeReason: null })
    expect(sourceAvailabilityFromOverviewSource(null)).toEqual({ web: false, knowledge: false, knowledgeReason: null })
  })
})

describe('effectiveAgentAutonomy', () => {
  const standardOnly = { autonomy_modes: ['strict', 'balanced'], default_autonomy: 'balanced' }

  it('keeps a selection the server offers', () => {
    expect(effectiveAgentAutonomy('strict', standardOnly)).toBe('strict')
  })

  it('takes the default for a selection the server stopped offering', () => {
    expect(effectiveAgentAutonomy('autonomous', standardOnly)).toBe('balanced')
  })

  it('takes the default without a selection', () => {
    expect(effectiveAgentAutonomy(null, { autonomy_modes: ['balanced'], default_autonomy: 'balanced' }))
      .toBe('balanced')
  })

  it('keeps a selection while nothing says what the server offers', () => {
    expect(effectiveAgentAutonomy('autonomous', undefined)).toBe('autonomous')
  })

  it('falls back to Standard when the server names no default', () => {
    expect(effectiveAgentAutonomy(null, undefined)).toBe('balanced')
  })
})

const BALANCED: AgentPermissionModeEntry = {
  kernel_gated_tools: ['load_skill', 'run_web_research', 'web_instant'],
  kernel_conditional_tools: ['search_project_knowledge'],
  kernel_always_gated: ['propose_editor_patch'],
}

const AUTONOMOUS: AgentPermissionModeEntry = {
  kernel_gated_tools: [],
  kernel_conditional_tools: [],
  kernel_always_gated: ['propose_editor_patch'],
}

const LIMITS: AgentLimitCapabilities = {
  tokens: {
    enabled: true,
    limit: 20_000,
    ceiling: 20_000,
    recoverable: false,
    extendable: false,
    reason: 'operator_ceiling_exactly_once_required',
  },

}

function source(overrides: Partial<AgentOverviewSource> = {}): AgentOverviewSource {
  return {
    durable: true,
    tools: DEMO_OPERATION_DESCRIPTORS,
    permission_modes: { autonomous: AUTONOMOUS, balanced: BALANCED },
    limits: LIMITS,
    source_controls: [],
    ...overrides,
  }
}

describe('buildAgentOverview', () => {
  it('names the kernel active, and drops a reason the server sent for an unregistered one', () => {
    const active = buildAgentOverview({
      agent: source(),
      autonomy: 'balanced',
      kernelReason: 'tool_calls_required',
      kernelSelectable: true,
    })
    expect(active.kernel).toBe('active')
    expect(active.kernelReason).toBeNull()
    expect(active.limits).toBe(LIMITS)
  })

  it('names the kernel unavailable with its reason', () => {
    const blocked = buildAgentOverview({
      agent: source(),
      autonomy: 'balanced',
      kernelReason: 'tool_calls_required',
      kernelSelectable: false,
    })
    expect(blocked.kernel).toBe('unavailable')
    expect(blocked.kernelReason).toBe('tool_calls_required')
  })

  it('renders the kernel approval rows of the selected mode', () => {
    const kernel = buildAgentOverview({
      agent: source(),
      autonomy: 'balanced',
      kernelSelectable: true,
    })
    expect(kernel.kernel).toBe('active')
    expect(kernel.approvals).toEqual([
      { id: 'web_search', state: 'asks' },
      { id: 'knowledge_search', state: 'asks', conditional: true },
      { id: 'research', state: 'asks' },
      { id: 'skill_activation', state: 'asks' },
      { id: 'editor_patch', state: 'always' },
    ])
  })

  it('groups the gated tools under their published rows while the register is still empty', () => {
    // The desk built its overview before the descriptors were registered
    // and kept it: every gated tool stood beside its own free row.
    registerOperationDescriptors([])
    const kernel = buildAgentOverview({
      agent: source(),
      autonomy: 'balanced',
      kernelSelectable: true,
    })
    expect(kernel.approvals?.map((row) => row.id)).toEqual([
      'web_search', 'knowledge_search', 'research', 'skill_activation', 'editor_patch',
    ])
  })

  it('shows explicit free rows in the autonomous kernel mode', () => {
    const kernel = buildAgentOverview({
      agent: source(),
      autonomy: 'autonomous',
      kernelSelectable: true,
    })
    expect(kernel.approvals).toEqual([
      { id: 'web_search', state: 'free' },
      { id: 'knowledge_search', state: 'free' },
      { id: 'research', state: 'free' },
      { id: 'skill_activation', state: 'free' },
      { id: 'editor_patch', state: 'always' },
    ])
  })

  it('surfaces unknown gated tools under their raw name', () => {
    const agent = source({
      permission_modes: {
        balanced: { ...BALANCED, kernel_gated_tools: [...BALANCED.kernel_gated_tools, 'summon_dragon'] },
      },
    })
    const kernel = buildAgentOverview({
      agent,
      autonomy: 'balanced',
      kernelSelectable: true,
    })
    expect(kernel.approvals?.some((row) => row.id === 'summon_dragon' && row.state === 'asks')).toBe(true)
  })

  it('hides the approvals group when the server does not publish modes', () => {
    const overview = buildAgentOverview({
      agent: source({ permission_modes: undefined }),
      autonomy: 'balanced',
      kernelSelectable: false,
    })
    expect(overview.approvals).toBeNull()
  })

  it('hides limit claims when an older server does not publish them', () => {
    const overview = buildAgentOverview({
      agent: source({ limits: undefined }),
      autonomy: 'balanced',
      kernelSelectable: true,
    })
    expect(overview.limits).toBeNull()
  })

  it('reports source availability from the published controls, other rows from the manifest', () => {
    const overview = buildAgentOverview({
      agent: source({
        tools: [
          published('knowledge.search'),
        ],
        source_controls: [
          { id: 'web', default: 'available', available: false },
          { id: 'knowledge', default: 'available', available: true },
        ],
      }),
      autonomy: 'balanced',
      kernelSelectable: false,
    })
    expect(overview.tools).toEqual([
      { id: 'web_search', available: false },
      { id: 'knowledge_search', available: true },
      { id: 'editor_access', available: false },
    ])
  })
})

describe('agent desk and agent runs', () => {
  const features = (extra: Record<string, boolean>) => ({
    embedding_provider: true, knowledge: true, multi_stack: false, openapi: true, ...extra,
  })

  it('starts a run only on the registered kernel', () => {
    expect(agentRunsState(features({ agent_desk: true, agent_kernel: true }), true)).toBe('available')
    expect(agentRunsState(features({ agent_desk: true, agent_kernel: false, workspace_agent: true }), true)).toBe('unavailable')
    // The demo starts its runs without a server.
    expect(agentRunsState(null, false)).toBe('available')
  })
})

describe('what the desk says before the server answered', () => {
  it('does not declare the agent unavailable while its capabilities load', () => {
    expect(agentRunsState(null, true)).toBe('unknown')
    expect(agentRunsState(undefined, true)).toBe('unknown')
  })
})

describe('the review a run owes', () => {
  const tiers = [
    { id: 'schnell', verify: 'labels' },
    { id: 'gruendlich', verify: 'standard' },
    { id: 'tief', verify: 'escalating' },
  ] as AgentTierCapability[]

  it('is owed by a Stufe whose level is more than labels', () => {
    expect(['schnell', 'gruendlich', 'tief'].map((tier) => reviewOwed(tier, tiers))).toEqual([false, true, true])
  })

  it('is not assumed where the Stufe is unknown', () => {
    expect([reviewOwed(undefined, tiers), reviewOwed('gruendlich', null), reviewOwed('neu', tiers)])
      .toEqual([false, false, false])
  })
})
