import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { AuthMode } from '@/features/auth/authMode'
import type { InqtrixHealth, InqtrixStackModels } from '@/features/researchRuns/types'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import type { SettingsContext } from '../settingsSections'
import { ConnectionSection } from './ConnectionSection'

// The question: does the section say the state of the server as a dot and a
// word, green only when the server answers well, yellow where a person has
// to do something, and quiet where nothing is known or nothing is wrong?

const health = (over: Partial<InqtrixHealth> = {}) => ({
  auth_required: false,
  llm: { provider: 'fixture' },
  search: { provider: 'fixture' },
  status: 'ok',
  ...over,
}) as InqtrixHealth

function section(
  apiHealth: InqtrixHealth | null,
  authMode: AuthMode = 'none',
  stackModels?: InqtrixStackModels,
): string {
  const settings = {
    apiError: null,
    apiHealth,
    authMode,
    onStackChange: () => undefined,
    selectedStack: 'azure',
    stackDiscoveryStatus: 'available',
    stackModels,
    stackOptions: ['azure', 'anthropic'],
  } as unknown as SettingsContext
  return renderToStaticMarkup(<LocaleProvider initialLocale="de"><ConnectionSection settings={settings} /></LocaleProvider>)
}

/** The tone and the word of one of the row's states; `null` if it is absent. */
function state(markup: string, name: string): { tone: string; word: string } | null {
  const found = new RegExp(`<span([^>]*data-connection-state="${name}"[^>]*)>([^<]*)<`).exec(markup)
  if (!found) return null
  return { tone: /data-state-tone="(\w+)"/.exec(found[1])?.[1] ?? 'rest', word: found[2] }
}

describe('ConnectionSection', () => {
  it('says the state of the server as a dot and a word: green when it answers well, yellow otherwise, quiet without an answer', () => {
    expect(state(section(health()), 'server')).toEqual({ tone: 'done', word: 'ok' })
    expect(state(section(health({ status: 'degraded' })), 'server')).toEqual({ tone: 'attention', word: 'degraded' })
    expect(state(section(null), 'server')).toEqual({ tone: 'rest', word: 'Nicht verbunden' })
    expect(section(health())).toContain('inqtrix-state')
  })

  it('asks for attention where a token is needed, and stays quiet where the session signs in', () => {
    expect(state(section(health()), 'auth')).toBeNull()
    expect(state(section(health({ auth_required: true }), 'apikey'), 'auth')?.tone).toBe('attention')
    expect(state(section(health({ auth_required: true }), 'none'), 'auth')?.tone).toBe('attention')
    expect(state(section(health({ auth_required: true }), 'oidc'), 'auth')?.tone).toBe('rest')
  })

  it('names the models of the chosen stack, the one source of model names', () => {
    const markup = section(health({ report_profile: 'deep' }), 'none', {
      classify_model: 'gpt-6-luna',
      reasoning_model: 'gpt-6.1-terra',
      search_model: 'fast-search',
    })
    const shown = markup.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ')
    expect(shown).toContain('gpt-6.1-terra')
    expect(shown).toContain('gpt-6-luna')
    expect(shown).toContain('fast-search')
    expect(shown).toContain('deep')
  })

  it('marks the testing mode as needing attention', () => {
    expect(state(section(health()), 'testing')).toBeNull()
    expect(state(section(health({ testing_mode: true })), 'testing')?.tone).toBe('attention')
  })

  it('offers no second place to choose the model provider, even with two stacks', () => {
    const markup = section(health())
    expect(markup).not.toContain('anthropic')
    expect(markup).not.toContain('role="combobox"')
  })
})
