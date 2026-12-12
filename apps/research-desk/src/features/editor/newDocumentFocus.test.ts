import { afterEach, describe, expect, it } from 'vitest'

import { requestNewDocumentFocus, resetNewDocumentFocus, takeNewDocumentFocus } from './newDocumentFocus'

const at = (ms: number) => ({ createdAt: new Date(ms).toISOString() })

afterEach(() => resetNewDocumentFocus())

describe('the cursor for a new document', () => {
  it('goes to a document created since the request, once', () => {
    requestNewDocumentFocus(1_000)
    expect(takeNewDocumentFocus(at(1_000))).toBe(true)
    expect(takeNewDocumentFocus(at(1_500))).toBe(false)
  })

  it('leaves the request waiting while an older document shows', () => {
    requestNewDocumentFocus(1_000)
    expect(takeNewDocumentFocus(at(999))).toBe(false)
    expect(takeNewDocumentFocus(at(1_200))).toBe(true)
  })

  it('goes nowhere without a request, or to a document without a time', () => {
    expect(takeNewDocumentFocus(at(5_000))).toBe(false)
    requestNewDocumentFocus(1_000)
    expect(takeNewDocumentFocus({ createdAt: 'not a time' })).toBe(false)
  })
})
