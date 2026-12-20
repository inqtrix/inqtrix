import { tierIds, type AgentTierCapability, type TierId } from '@/features/researchRuns/types'
import type { TranslationDictionary } from '@/i18n/translations'

/** The run-setup vocabulary — engine, permission, Stufe — shared by the
 * composer capsule (before a run) and the transcript recap (after it), so
 * both surfaces name the same choice with the same word. */
const AGENT_TIER_IDS: ReadonlySet<string> = new Set(tierIds)

export function agentTierIdOf(value: unknown): TierId | null {
  return typeof value === 'string' && AGENT_TIER_IDS.has(value)
    ? (value as TierId)
    : null
}

export function researchTiers(tiers?: readonly AgentTierCapability[] | null) {
  return tiers?.filter(item => item.available && (item.id === 'gruendlich' || item.id === 'tief')) ?? null
}

export function offeredAgentModel(
  selected: string | null,
  catalog: readonly { model_id: string }[],
  options: readonly { model?: string }[],
  defaultModel?: string,
): string | null {
  if (!selected || (!catalog.length && !options.length)) return selected
  return selected === defaultModel || catalog.some(entry => entry.model_id === selected)
    || options.some(entry => entry.model === selected) ? selected : null
}

/** An unavailable or retired choice cannot override the deployment default. */
export function effectiveAgentTier({
  defaultTier,
  last,
  selected,
  tiers,
}: {
  defaultTier: TierId | undefined
  last: string
  selected: TierId | null
  tiers: readonly AgentTierCapability[] | null
}): TierId | null {
  if (!tiers) return null
  const pick = selected ?? last
  return tiers.find(tier => tier.available && tier.id === pick)?.id
    ?? tiers.find(tier => tier.available && tier.id === defaultTier)?.id
    ?? null
}

/** The engine's name in the run setup: the kernel picks its own way. */
export function engineModeLabel(t: TranslationDictionary): string {
  return t.agent.composer.engineAuto
}

export function autonomyModeLabel(
  mode: string,
  t: TranslationDictionary,
): string {
  if (mode === 'strict') return t.agent.composer.autonomyStrict
  if (mode === 'autonomous') return t.agent.composer.autonomyAutonomous
  return t.agent.composer.autonomyBalanced
}

/** Stufe display — one label per tier id. */
export function tierLabel(
  tier: TierId,
  t: TranslationDictionary,
): string {
  if (tier === 'direkt') return t.agent.composer.tierDirect
  if (tier === 'standard') return t.agent.composer.tierStandard
  if (tier === 'ultra') return t.agent.composer.tierUltra
  if (tier === 'schnell') return t.agent.composer.tierSchnell
  if (tier === 'tief') return t.agent.composer.tierTief
  return t.agent.composer.tierGruendlich
}

/** The run-setup capsule text — what ONE turn will do and how much it
 * may do: engine · permission · Stufe · response form. The Stufe belongs
 * here because it decides the run's cost class (one search, research
 * children, a review pass); a Stufe the user cannot see before sending is a
 * Stufe they cannot correct.
 *
 * The response form belongs here for the same reason, and it closes a
 * measured gap: picking "Canvas" changed the capsule by nothing at all, so
 * an armed session state was legible only inside the opened menu. `auto`
 * stays silent — it is the default and says nothing the engine label does
 * not already say. */
export function runSetupSummary(
  selection: {
    autonomy: string
    responseForm?: 'auto' | 'chat' | 'canvas'
    tierMode: TierId | null
  },
  t: TranslationDictionary,
): string {
  const parts = [
    engineModeLabel(t),
    autonomyModeLabel(selection.autonomy, t),
  ]
  if (selection.tierMode) parts.push(tierLabel(selection.tierMode, t))
  if (selection.responseForm && selection.responseForm !== 'auto') {
    parts.push(responseFormLabel(selection.responseForm, t))
  }
  return parts.join(' \u00b7 ')
}

/** Response-form display — one label per form, shared by the capsule and the
 * run-setup menu so both name the same choice with the same word. */
export function responseFormLabel(
  form: 'auto' | 'chat' | 'canvas',
  t: TranslationDictionary,
): string {
  if (form === 'chat') return t.agent.composer.responseFormChat
  if (form === 'canvas') return t.agent.composer.responseFormCanvas
  return t.agent.composer.responseFormAuto
}
