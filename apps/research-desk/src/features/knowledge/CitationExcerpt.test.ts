import { describe, expect, it } from 'vitest'
import { excerptHighlightRanges } from './CitationExcerpt'

describe('excerptHighlightRanges', () => {
  it('locates the cited span within the excerpt (the two-level highlight target)', () => {
    const excerpt = 'Vortext. Die Haftung ist begrenzt. Nachtext.'
    const ranges = excerptHighlightRanges(excerpt, ['Die Haftung ist begrenzt.'])
    expect(ranges).toHaveLength(1)
    expect(excerpt.slice(ranges[0].start, ranges[0].end)).toBe('Die Haftung ist begrenzt.')
  })

  it('returns no ranges when the span is not present verbatim (honest "no span")', () => {
    expect(excerptHighlightRanges('irgendein Text', ['fehlt komplett'])).toEqual([])
  })
})

