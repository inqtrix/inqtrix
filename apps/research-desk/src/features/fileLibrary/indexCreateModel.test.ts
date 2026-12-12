import { describe, expect, it } from 'vitest'

import type { FileAssetRecord } from '@/features/project/types'
import { draftSummary, stepAfter, stepBefore, stepGap, type IndexDraft } from './indexCreateModel'

// The question: does creating an index go on from a step only once the step
// has what it needs, and does the last step say truthfully what the draft
// comes to: which files, from which collections, and about how many
// sections?

const draft = (over: Partial<IndexDraft> = {}): IndexDraft => ({
  fileIds: new Set(['a']),
  model: 'text-embedding-3-large',
  name: 'Recht',
  ...over,
})

describe('stepGap', () => {
  it('lets the content go on once the index has a name and a file', () => {
    expect(stepGap('content', draft())).toBeNull()
    expect(stepGap('content', draft({ name: '   ' }))).toBe('name')
    expect(stepGap('content', draft({ fileIds: new Set() }))).toBe('files')
    // The name is asked for first.
    expect(stepGap('content', draft({ fileIds: new Set(), name: '' }))).toBe('name')
    // The content does not wait for a model.
    expect(stepGap('content', draft({ model: null }))).toBeNull()
  })

  it('lets the method go on once a model is chosen, whatever the content lacks', () => {
    expect(stepGap('method', draft())).toBeNull()
    expect(stepGap('method', draft({ model: null }))).toBe('model')
    expect(stepGap('method', draft({ fileIds: new Set() }))).toBeNull()
  })

  it('creates only what lacks nothing in any step', () => {
    expect(stepGap('review', draft())).toBeNull()
    expect(stepGap('review', draft({ name: '' }))).toBe('name')
    expect(stepGap('review', draft({ fileIds: new Set() }))).toBe('files')
    expect(stepGap('review', draft({ model: null }))).toBe('model')
    expect(stepGap('review', draft({ fileIds: new Set(), model: null }))).toBe('files')
  })
})

describe('the order of the steps', () => {
  it('goes from the content over the method to the review and back', () => {
    expect([stepAfter('content'), stepAfter('method'), stepAfter('review')]).toEqual(['method', 'review', null])
    expect([stepBefore('content'), stepBefore('method'), stepBefore('review')]).toEqual([null, 'content', 'method'])
  })
})

describe('draftSummary', () => {
  const file = (id: string, sectionId: string, pageCount: number | null, sizeBytes = 2_600): FileAssetRecord => ({
    id,
    pageCount,
    sectionId,
    sizeBytes,
  } as FileAssetRecord)
  const files = [file('a', 'law', 10), file('b', 'market', null, 26_000), file('c', 'law', 1), file('d', 'own', 2)]
  const title = (sectionId: string) => ({ law: 'Recht', market: 'Markt', own: 'Eigenes' })[sectionId] ?? ''

  it('names the chosen files in the order of the library, their collections once each, and their sections', () => {
    const summary = draftSummary({ fileIds: new Set(['c', 'b', 'a']) }, files, title)
    expect(summary.fileIds).toEqual(['a', 'b', 'c'])
    expect(summary.sources).toEqual(['Recht', 'Markt'])
    // 43 for ten pages, 10 for 26 kB without pages, 4 for one page.
    expect(summary.sections).toBe(57)
  })

  it('does not count a chosen file that is no longer in the library', () => {
    expect(draftSummary({ fileIds: new Set(['a', 'gone']) }, files, title)).toEqual({ fileIds: ['a'], sections: 43, sources: ['Recht'] })
    expect(draftSummary({ fileIds: new Set() }, files, title)).toEqual({ fileIds: [], sections: 0, sources: [] })
  })
})
