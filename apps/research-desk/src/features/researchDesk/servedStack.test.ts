import { describe, expect, it } from 'vitest'

import { servedStack } from './servedStack'

describe('the stack the desk asks the server for', () => {
  it('replaces a choice the server does not serve with its default, the seed of a fresh project too', () => {
    expect(servedStack('anthropic_perplexity', ['azure', 'anthropic'], 'azure')).toBe('azure')
  })

  it('keeps a choice the server serves', () => {
    expect(servedStack('anthropic', ['azure', 'anthropic'], 'azure')).toBe('anthropic')
  })

  it('keeps the choice while the server names no default', () => {
    expect(servedStack('anthropic_perplexity', [], '')).toBe('anthropic_perplexity')
  })
})
