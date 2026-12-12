import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { LocaleProvider } from '@/i18n/LocaleProvider'
import { ThemeProvider } from '@/theme/ThemeProvider'
import type { SettingsContext } from '../settingsSections'
import { GeneralSection } from './GeneralSection'

// The question: does the section offer the model provider exactly where the
// server serves several, and nowhere a single provider leaves nothing to choose?

function section(stackOptions: string[], stackDiscoveryStatus = 'available'): string {
  const settings = {
    onStackChange: () => undefined,
    selectedStack: 'azure',
    stackDiscoveryStatus,
    stackOptions,
    unsavedWork: false,
  } as unknown as SettingsContext
  return renderToStaticMarkup(
    <LocaleProvider initialLocale="de">
      <ThemeProvider>
        <GeneralSection settings={settings} />
      </ThemeProvider>
    </LocaleProvider>,
  )
}

describe('GeneralSection', () => {
  it('offers the model provider only where the server serves several', () => {
    const several = section(['azure', 'anthropic'])
    expect(several).toContain('Modellanbieter')
    expect(several).toContain('anthropic')
    expect(section(['azure'])).not.toContain('Modellanbieter')
    expect(section(['azure', 'anthropic'], 'unsupported')).not.toContain('Modellanbieter')
  })
})
