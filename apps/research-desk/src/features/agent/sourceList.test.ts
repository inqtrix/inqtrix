import { readFileSync } from 'node:fs'
import { describe, expect, it } from 'vitest'

import { reportSources } from './sourceList'

const cases = JSON.parse(readFileSync(new URL(
  '../../../../../tests/fixtures/source_list.json', import.meta.url,
), 'utf8')) as {
  name: string; refs: Record<string, unknown>[]; body: string; labels: string[][]; expected: string
}[]

describe('reading and copying the same cited sources', () => {
  it.each(cases)('$name', ({ body, refs, labels, expected }) => {
    const view = reportSources(body, refs, 'en')
    expect(view.groups.map(group => group.references.map(ref => ref.label))).toEqual(labels)
    expect(view.markdown).toBe(expected)
    expect(reportSources(view.markdown, refs, 'en').markdown).toBe(expected)
    expect(view.markdown).not.toContain('#kref-')
  })

  it('shows a site once when its hostname serves as the title and keeps it beside a real title', () => {
    const view = reportSources('Three [E1] [E2] [E3].', [
      { label: 'E1', url: 'https://www.example.org/first' },
      { label: 'E2', url: 'https://example.org/second', title: 'WWW.Example.org' },
      { label: 'E3', url: 'https://www.example.org/third', title: 'A guide' },
    ], 'en')
    expect(view.groups.map(group => [group.title, group.details])).toEqual([
      ['www.example.org', ''], ['WWW.Example.org', ''], ['A guide', 'example.org'],
    ])
    expect(view.markdown).toContain('[www.example.org](https://www.example.org/first)')
  })

  it('keeps all occurrences of the same explicitly linked source in a stored report', () => {
    const view = reportSources('One [E1](https://a.example/x) and two [E5](https://a.example/x).',
      [{ label: 'E1', url: 'https://a.example/x', title: 'Book' }], 'en')
    expect(view.groups).toHaveLength(1)
    expect(view.counts.get('E1')).toBe(2)
    expect(view.markdown).toContain('One [1] and two [1].')
  })

  it('maps a marked sentence back to the original source without changing literal numbers', () => {
    const { refs } = cases[0]
    const view = reportSources('Start.\n\nFor cell [1] use [K2] and [W1].\n\nEnd.', refs, 'en')
    expect(view.originalQuote(view.selectable.split('\n\n')[1])).toBe('For cell [1] use [K2] and [W1].')
  })

  it('counts links in the text, once per use, even with a linked reference section', () => {
    const { body, refs } = cases[1]
    const view = reportSources(body, refs, 'de')
    expect(view.counts.get('E3')).toBe(1)
    expect(view.linked).toContain('[[1]](#kref-E3)')
    expect(view.linked).not.toContain('## References')
    expect(view.tail).toBe('Basis of the report.')
  })
})
