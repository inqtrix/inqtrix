import { describe, expect, it } from 'vitest'

import { keepUploadsAwaitingOffer, uploadsAwaitingOffer } from './uploadsAwaiting'

// The question: does the app keep the uploads a person has not been asked
// about for as long as it is open, apart for every scope, and let go of
// them once the offer is answered?

describe('the uploads that wait for the offer', () => {
  it('knows none where nothing was uploaded', () => {
    expect(uploadsAwaitingOffer('nobody')).toEqual([])
  })

  it('keeps what was uploaded, in its order, until it is given up', () => {
    keepUploadsAwaitingOffer('scope-a', ['b', 'a'])
    expect(uploadsAwaitingOffer('scope-a')).toEqual(['b', 'a'])
    // What is kept is what is read: the same list, not a copy that drifts.
    expect(uploadsAwaitingOffer('scope-a')).toBe(uploadsAwaitingOffer('scope-a'))
    keepUploadsAwaitingOffer('scope-a', [])
    expect(uploadsAwaitingOffer('scope-a')).toEqual([])
    // A scope that was given up reads as one that never had anything.
    expect(uploadsAwaitingOffer('scope-a')).toBe(uploadsAwaitingOffer('nobody'))
  })

  it('keeps every scope apart', () => {
    keepUploadsAwaitingOffer('scope-b', ['x'])
    keepUploadsAwaitingOffer('scope-c', ['y', 'z'])
    expect(uploadsAwaitingOffer('scope-b')).toEqual(['x'])
    expect(uploadsAwaitingOffer('scope-c')).toEqual(['y', 'z'])
    keepUploadsAwaitingOffer('scope-b', [])
    expect(uploadsAwaitingOffer('scope-b')).toEqual([])
    expect(uploadsAwaitingOffer('scope-c')).toEqual(['y', 'z'])
  })

  it('reads the same empty list every time, so that a page does not draw anew for nothing', () => {
    expect(uploadsAwaitingOffer('never')).toBe(uploadsAwaitingOffer('never-either'))
  })
})
