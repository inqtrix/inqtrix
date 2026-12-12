import { describe, expect, it } from 'vitest'

import { requestPlace, takePlaceRequest, type PlaceRequest } from './placeRequest'

// The question: does a place get a request exactly once, also where React
// runs the effect that takes it twice, and does a later request win?
describe('takePlaceRequest', () => {
  it('gives a request to its first taker only', () => {
    const request: PlaceRequest = { files: [], kind: 'upload' }
    requestPlace('database', request)
    expect(takePlaceRequest('database', request)).toBe(true)
    // The second run of the same effect, with the same request in hand.
    expect(takePlaceRequest('database', request)).toBe(false)
  })

  it('keeps a later request for the same place and lets the earlier one go', () => {
    const earlier: PlaceRequest = { id: 'a', kind: 'file' }
    const later: PlaceRequest = { id: 'b', kind: 'file' }
    requestPlace('database', earlier)
    requestPlace('database', later)
    expect(takePlaceRequest('database', earlier)).toBe(false)
    expect(takePlaceRequest('database', later)).toBe(true)
  })

  it('keeps the places apart', () => {
    const request: PlaceRequest = { kind: 'new-template', type: 'instruction' }
    requestPlace('prompt-library', request)
    expect(takePlaceRequest('database', request)).toBe(false)
    expect(takePlaceRequest('prompt-library', request)).toBe(true)
  })
})
