/**
 * The templates a runtime transcript line can name (`inqtrix.agent.narration`,
 * `template_key`) and the codes its parameters can carry, and the desk's words
 * for them. The server sends a template with its parameters, never a sentence,
 * so each template and each code needs a text in every language of the desk:
 * a missing one leaves the line unsaid. The fixture is held equal to the
 * server's catalog by `tests/harness/test_narration_payload.py`.
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import { translations } from '@/i18n/translations'
import { OUTCOME_SLOT } from './presentation/eventRenderers'

const fixture: { templates: Record<string, string[]>; codes: Record<string, string[]> } = JSON.parse(
  readFileSync(
    fileURLToPath(new URL('../../../../../tests/fixtures/narration_templates.json', import.meta.url)),
    'utf-8',
  ),
)

const slots = (text: string) => [...text.matchAll(/\{([A-Za-z_]+)\}/g)].map((match) => match[1])

describe('the templates of a transcript line', () => {
  it('reads the server catalog', () => {
    expect(fixture.templates).toEqual(expect.objectContaining({
      kernel_child_finished: ['coverage', 'title'],
      kernel_review_finished: [],
    }))
  })

  it.each(['de', 'en'] as const)('has a text for every template in %s and a singular twin for each count, and none for a template the server does not send', (locale) => {
    const templates: Record<string, string> = translations[locale].agent.narrationTemplates
    const counted = Object.keys(fixture.templates).filter((key) => fixture.templates[key].includes('count'))
    expect(Object.keys(templates).sort())
      .toEqual([...Object.keys(fixture.templates), ...counted.map((key) => `${key}One`)].sort())
    expect(Object.values(templates).every((text) => text.trim() !== '')).toBe(true)
  })

  it.each(['de', 'en'] as const)('fills in %s only the parameters a template takes, each in some form', (locale) => {
    const templates: Record<string, string> = translations[locale].agent.narrationTemplates
    for (const [key, params] of Object.entries(fixture.templates)) {
      const forms = [templates[key], ...(Object.hasOwn(templates, `${key}One`) ? [templates[`${key}One`]] : [])]
      const filled = forms.flatMap(slots)
      // The closing line of the review takes its summary from the outcome record it names.
      expect(filled.filter((name) => !params.includes(name) && name !== OUTCOME_SLOT), key).toEqual([])
      expect(params.filter((name) => !filled.includes(name)), key).toEqual([])
    }
  })

  it.each(['de', 'en'] as const)('words every code in %s, and none the server does not send', (locale) => {
    const codes: Record<string, Record<string, string>> = translations[locale].agent.narrationCodes
    expect(Object.fromEntries(Object.entries(codes).map(([name, words]) => [name, Object.keys(words).sort()])))
      .toEqual(fixture.codes)
    expect(Object.values(codes).flatMap((words) => Object.values(words)).every((text) => text.trim() !== '')).toBe(true)
  })
})
