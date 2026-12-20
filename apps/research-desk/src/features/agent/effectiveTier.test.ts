import { describe, expect, it } from 'vitest'

import type { AgentTierCapability } from '@/features/researchRuns/types'

import { DEMO_AGENT_TIERS } from './demo'
import { effectiveAgentTier, offeredAgentModel, researchTiers } from './runSetupLabels'

function published(...ids: AgentTierCapability['id'][]): AgentTierCapability[] {
  return DEMO_AGENT_TIERS.filter(item => ids.includes(item.id))
}

const SERVER = published('schnell', 'gruendlich', 'tief')

describe('the Stufe the agent composer starts on', () => {
  it('takes a pick made on this page before everything else', () => {
    expect(effectiveAgentTier({
      defaultTier: 'gruendlich', last: 'schnell', selected: 'tief', tiers: SERVER,
    })).toBe('tief')
  })

  it('starts on the last pick when the server still publishes it', () => {
    expect(effectiveAgentTier({
      defaultTier: 'gruendlich', last: 'schnell', selected: null, tiers: SERVER,
    })).toBe('schnell')
  })

  it('starts on the published default when the last pick is no longer offered', () => {
    expect(effectiveAgentTier({
      defaultTier: 'tief', last: 'schnell', selected: null, tiers: published('gruendlich', 'tief'),
    })).toBe('tief')
  })

  it('reads a value outside the ladder as no pick', () => {
    expect(effectiveAgentTier({
      defaultTier: 'gruendlich', last: 'standard', selected: null, tiers: SERVER,
    })).toBe('gruendlich')
  })

  it('starts on the published default without a pick', () => {
    expect(effectiveAgentTier({
      defaultTier: 'tief', last: '', selected: null, tiers: SERVER,
    })).toBe('tief')
  })

  it('does not invent a default when the server names none', () => {
    expect(effectiveAgentTier({
      defaultTier: undefined, last: '', selected: null, tiers: SERVER,
    })).toBeNull()
  })

  it('starts on the last pick in the demo, which publishes its own ladder', () => {
    expect(effectiveAgentTier({
      defaultTier: undefined, last: 'tief', selected: null, tiers: DEMO_AGENT_TIERS,
    })).toBe('tief')
  })

  it('never sends a disabled tier even if it is stored or was selected before a policy change', () => {
    for (const selected of [null, 'ultra', 'direkt'] as const) {
      expect(effectiveAgentTier({
        defaultTier: 'standard', last: 'ultra', selected, tiers: DEMO_AGENT_TIERS,
      })).toBe('standard')
    }
  })

  it('offers no Stufe where the server publishes no ladder', () => {
    expect(effectiveAgentTier({
      defaultTier: 'gruendlich', last: 'schnell', selected: 'tief', tiers: null,
    })).toBeNull()
  })
})

it('keeps a model during discovery and clears only a choice the selected stack no longer offers', () => {
  const catalog = [{ model_id: 'chosen' }]
  expect(offeredAgentModel('chosen', [], [])).toBe('chosen')
  expect(offeredAgentModel('chosen', catalog, [])).toBe('chosen')
  expect(offeredAgentModel('chosen', [], [{ model: 'chosen' }])).toBe('chosen')
  expect(offeredAgentModel('chosen', catalog, [], 'chosen')).toBe('chosen')
  expect(offeredAgentModel('gone', catalog, [])).toBeNull()
})

it('preserves the distinction between an unknown and an empty research selection', () => {
  expect(researchTiers(undefined)).toBeNull()
  expect(researchTiers(DEMO_AGENT_TIERS)?.map(item => item.id)).toEqual(['gruendlich', 'tief'])
  const capped = DEMO_AGENT_TIERS.map(item => ({ ...item, available: item.id === 'standard' }))
  expect(researchTiers(capped)).toEqual([])
})
