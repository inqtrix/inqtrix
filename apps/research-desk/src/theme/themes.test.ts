import { readFileSync } from 'node:fs'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import { isLocale } from '@/i18n/locales'
import { isContrastMode, isThemeMode, isThemePreset, isUserBubbleTone, THEME_PRESETS } from './themes'

// The question: does the script that sets the color theme before the app
// loads know the same themes as the app? A theme it did not know would show
// the default until the app took over.
describe('the color themes of the start script', () => {
  it('are the color themes of the app, in their order', () => {
    const page = readFileSync(path.resolve(import.meta.dirname, '../../index.html'), 'utf8')
    const named = [...page.matchAll(/storedPreset === '([a-z]+)'/g)].map((match) => match[1])
    expect(named).toEqual([...THEME_PRESETS])
  })
})

// A stored or received choice counts only by its list: whatever the list does
// not name falls back to the default where it is read.
describe('the checks of a stored choice', () => {
  it('take what their list names and nothing else', () => {
    expect([isThemeMode('dark'), isThemePreset('sage'), isContrastMode('high'), isUserBubbleTone('ink'), isLocale('en')])
      .toEqual([true, true, true, true, true])
    expect([isThemeMode('auto'), isThemePreset('dusk'), isContrastMode('low'), isUserBubbleTone('red'), isLocale('fr')])
      .toEqual([false, false, false, false, false])
    expect([isThemeMode(null), isThemePreset(undefined), isLocale(1)]).toEqual([false, false, false])
  })
})
