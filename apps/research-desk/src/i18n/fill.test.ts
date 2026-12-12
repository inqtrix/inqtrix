import { readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import { fill } from './fill'

describe('the desk fills slots one way', () => {
  it('leaves no replace of a {slot} outside the Agent Desk', () => {
    // A replace filled unchecked: a slot the text did not have, or one left
    // open, showed as "{count}" on the page. The Agent Desk moves its own
    // with its cut.
    const srcRoot = path.resolve(import.meta.dirname, '..')
    const offenders = (readdirSync(srcRoot, { recursive: true }) as string[])
      .map((file) => file.split(path.sep).join('/'))
      .filter((file) => /\.tsx?$/.test(file) && !/\.test\.tsx?$/.test(file) && !file.includes('browser-tests/'))
      .filter((file) => !/^features\/(agent|canvas|composer)\//.test(file))
      .flatMap((file) => [...readFileSync(path.join(srcRoot, file), 'utf8').matchAll(/\.replace(?:All)?\(\s*'\{[A-Za-z_]+\}'/g)]
        .map(() => file))
    expect(offenders).toEqual([])
  })
})

describe('filling the slots of a text', () => {
  it('fills every slot by its name, numbers as text', () => {
    expect(fill('{count} von {total} Dateien', { count: 3, total: 12 })).toBe('3 von 12 Dateien')
  })

  it('fills a slot that stands twice at both places', () => {
    // replace('{name}', …) filled only the first.
    expect(fill('{name} und noch einmal {name}', { name: 'Ada' })).toBe('Ada und noch einmal Ada')
  })

  it('puts a value in as it is, a $ included', () => {
    expect(fill('Titel: {title}', { title: 'Kosten $& Nutzen' })).toBe('Titel: Kosten $& Nutzen')
  })

  it('leaves a double-braced slot of a template alone', () => {
    const text: string = 'Schreib {{content}} an die Stelle von {where}.'
    expect(fill(text, { where: 'oben' })).toBe('Schreib {{content}} an die Stelle von oben.')
  })

  it('checks the names against the text', () => {
    // @ts-expect-error a slot of the text is not filled
    fill('{count} Dateien' as const, {})
    // @ts-expect-error the text has no such slot
    fill('{count} Dateien' as const, { count: 1, total: 2 })
    expect(fill('{count} Dateien' as const, { count: 1 })).toBe('1 Dateien')
  })
})
