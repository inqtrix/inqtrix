import { describe, expect, it } from 'vitest'

import { overflowEdges } from './overflowEdges'

// The question: does a table wider than its column say at the right edge
// that it goes on, and say nothing where it fits?
describe('overflowEdges', () => {
  it('says nothing for a table that fits, also where the measures round', () => {
    expect(overflowEdges({ clientWidth: 420, scrollLeft: 0, scrollWidth: 420 })).toEqual({ end: false, start: false })
    expect(overflowEdges({ clientWidth: 420, scrollLeft: 0, scrollWidth: 420.6 })).toEqual({ end: false, start: false })
    expect(overflowEdges({ clientWidth: 420, scrollLeft: 0, scrollWidth: 300 })).toEqual({ end: false, start: false })
  })

  it('goes on at the end only, before it is scrolled, also where the start is left by a fraction', () => {
    expect(overflowEdges({ clientWidth: 426, scrollLeft: 0, scrollWidth: 674 })).toEqual({ end: true, start: false })
    expect(overflowEdges({ clientWidth: 426, scrollLeft: 0.5, scrollWidth: 674 })).toEqual({ end: true, start: false })
  })

  it('goes on at both edges in the middle', () => {
    expect(overflowEdges({ clientWidth: 426, scrollLeft: 120, scrollWidth: 674 })).toEqual({ end: true, start: true })
  })

  it('goes on at the start only, at the end, also where the end is reached by a fraction', () => {
    expect(overflowEdges({ clientWidth: 426, scrollLeft: 248, scrollWidth: 674 })).toEqual({ end: false, start: true })
    expect(overflowEdges({ clientWidth: 426, scrollLeft: 247.5, scrollWidth: 674 })).toEqual({ end: false, start: true })
  })

  it('keeps a scroll past either end inside the table', () => {
    expect(overflowEdges({ clientWidth: 426, scrollLeft: -8, scrollWidth: 674 })).toEqual({ end: true, start: false })
    expect(overflowEdges({ clientWidth: 426, scrollLeft: 300, scrollWidth: 674 })).toEqual({ end: false, start: true })
  })
})
