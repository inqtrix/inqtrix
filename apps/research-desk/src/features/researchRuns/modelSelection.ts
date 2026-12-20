import type { AgentOverrides, ChatModelTier, TierId } from './types'

/**
 * The ONE picker-selection -> `agent_overrides` slice builder.
 * An explicitly picked model wins over the tier (mirrors the backend's
 * `explicit_request` resolution); an empty effort inherits the provider
 * default. Returns `undefined` when nothing is selected so callers can
 * spread it away entirely.
 */
export function modelOverridesFromSelection(
  tier: ChatModelTier | null,
  model: string | null,
  effort: string | null,
): Pick<AgentOverrides, 'model' | 'modelTier' | 'effort'> | undefined {
  if (model) return effort ? { model, effort } : { model }
  if (tier) return { modelTier: tier }
  return undefined
}

/** The execution tier sets effort for the agent. Chat and editor have their own picker. */
export function agentOverridesFromSelection(
  tier: TierId | null,
  modelTier: ChatModelTier | null,
  model: string | null,
): AgentOverrides {
  return {
    ...(tier ? { tier } : {}),
    ...modelOverridesFromSelection(modelTier, model, null),
  }
}
