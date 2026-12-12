import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import { editorCopy } from '@/features/editor/editorCopy'

import { copyLeaves, localeFiles } from './shippedCopy'
import { translations } from './translations'

/** Every key path in `value`, joined with dots. Arrays and functions are
 * leaves: their identity as a key is what matters here, not their shape. */
function keyPaths(value: unknown, prefix = ''): string[] {
  if (
    typeof value !== 'object'
    || value === null
    || Array.isArray(value)
  ) {
    return prefix ? [prefix] : []
  }
  return Object.entries(value).flatMap(([key, child]) =>
    keyPaths(child, prefix ? `${prefix}.${key}` : key),
  )
}

function missingFrom(reference: unknown, candidate: unknown): string[] {
  const candidateKeys = new Set(keyPaths(candidate))
  return keyPaths(reference).filter((path) => !candidateKeys.has(path))
}

/** The `TranslationDictionary` union type already errors when a CONSUMED key
 * is missing from one locale, but it stays silent about a key that exists on
 * only one side and is never read — the kind that surfaces as an untranslated
 * string months later. These tests make the parity explicit. */
describe('locale parity', () => {
  it('every German key has an English counterpart', () => {
    expect(missingFrom(translations.de, translations.en)).toEqual([])
  })

  it('every English key has a German counterpart', () => {
    expect(missingFrom(translations.en, translations.de)).toEqual([])
  })

  it('every German editor string has an English counterpart', () => {
    expect(missingFrom(editorCopy.de, editorCopy.en)).toEqual([])
  })

  it('every English editor string has a German counterpart', () => {
    expect(missingFrom(editorCopy.en, editorCopy.de)).toEqual([])
  })
})

const srcRoot = path.resolve(import.meta.dirname, '..')

/** The German leaves of every locale file whose prose matches `pattern`. */
function germanMatches(pattern: RegExp): string[] {
  return localeFiles(srcRoot).flatMap((file) => (
    copyLeaves(readFileSync(path.join(srcRoot, file), 'utf8'), file, 'de')
      .filter((leaf) => pattern.test(leaf.fragments.join(' ')))
      .map((leaf) => `${file} ${leaf.key}`)
  ))
}

describe('German copy', () => {
  it('reads every texts file of an owner', () => {
    // The dictionary spreads the texts files; a guard that read only it
    // would see none of their copy.
    expect(localeFiles(srcRoot)).toEqual(expect.arrayContaining([
      'i18n/translations.ts', 'i18n/sharedTexts.ts', 'features/promptLibrary/texts.ts', 'features/editor/editorCopy.ts',
    ]))
  })

  it('names a fallback path in German, never with the English word', () => {
    expect(germanMatches(/fallback/i)).toEqual([])
  })

  it('names a rule a Regel, never with the English word', () => {
    // The agent desk said "Regeln" while the chat and the prompt library
    // said "Rules", side by side in one menu.
    expect(germanMatches(/(^|[^A-Za-z])Rules?([^A-Za-z]|$)/)).toEqual([])
  })
})

/** The words every surface shares, which `common` holds once. */
const SHARED_WORDS = ['back', 'cancel', 'clearSearch', 'close', 'copied', 'delete', 'deleteFailed', 'deleting', 'remove', 'retry', 'save'] as const

/** Keys that repeat a shared word on purpose, each with its reason. */
const OWN_WORD: Record<string, string> = {
  'frame.activity.states.leaving': 'a table of states, read by the state code',
  'resources.indexState.leaving': 'a table of states, read by the state code',
  'authLock.gateway.actions.retry': 'a table of actions, read by the code the gateway sends',
  'deepResearch.stop': 'stops a running research, an action of its own that shares the word',
  'adminUsers.erasing': 'the erasure of an account, which English names "Deleting"',
}

/** The groups that move to their owner only with the Agent Desk. */
const AGENT_DESK_GROUPS = /^(agent|chat|report|runCard)\./

function leaves(value: unknown, prefix = ''): [string, string][] {
  if (typeof value === 'string') return [[prefix, value]]
  if (typeof value !== 'object' || value === null || Array.isArray(value)) return []
  return Object.entries(value).flatMap(([key, child]) => leaves(child, prefix ? `${prefix}.${key}` : key))
}

describe('shared words', () => {
  it('stand once, in common, and nowhere else', () => {
    // "Abbrechen" stood under eleven keys, "Suche leeren" under seven, and
    // their English drifted apart ("Clear search", "Clear the search").
    const shared = new Set<string>(SHARED_WORDS.map((key) => translations.de.common[key]))
    const repeated = leaves(translations.de)
      .filter(([key, text]) => shared.has(text) && !key.startsWith('common.') && !AGENT_DESK_GROUPS.test(key))
      .map(([key]) => key)
      .filter((key) => !(key in OWN_WORD))
    expect(repeated).toEqual([])
  })

  it('keeps every exemption current', () => {
    const shared = new Set<string>(SHARED_WORDS.map((key) => translations.de.common[key]))
    const texts = new Map(leaves(translations.de))
    expect(Object.keys(OWN_WORD).filter((key) => !shared.has(texts.get(key) ?? ''))).toEqual([])
  })
})

describe('where a text stands', () => {
  it('leaves no German-or-English choice of a text in code outside the Agent Desk', () => {
    // A text chosen in code ("locale === 'de' ? '…' : '…'") is missed by
    // every copy guard and drifts; it belongs to its owner's texts file.
    // lib/time.ts maps the language, editorCopy.ts picks a date format.
    const srcRoot = path.resolve(import.meta.dirname, '..')
    const offenders = (readdirSync(srcRoot, { recursive: true }) as string[])
      .map((file) => file.split(path.sep).join('/'))
      .filter((file) => /\.tsx?$/.test(file) && !/\.test\.tsx?$/.test(file) && !file.includes('browser-tests/'))
      .filter((file) => !/^(lib\/time\.ts|features\/editor\/editorCopy\.ts|features\/(agent|canvas|composer)\/)/.test(file))
      .flatMap((file) => [...readFileSync(path.join(srcRoot, file), 'utf8').matchAll(/locale === 'de'\s*\?\s*['`]/g)].map(() => file))
    expect(offenders).toEqual([])
  })
})

describe('AI transparency strings', () => {
  it('states that Inqtrix is an AI system on both notice lists', () => {
    expect(translations.de.authLock.notices[0]).toContain('KI-System')
    expect(translations.en.authLock.notices[0]).toContain('AI system')
  })

  it('carries a first-interaction line and an export notice per locale', () => {
    for (const locale of [translations.de, translations.en]) {
      expect(locale.aiTransparency.firstInteraction.trim()).not.toBe('')
      expect(locale.aiTransparency.exportNotice.trim()).not.toBe('')
    }
  })
})
