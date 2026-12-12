import { describe, expect, it } from 'vitest'

import { reportProfileOf } from './reportProfile'

describe('reportProfileOf', () => {
  it.each([
    ['schnell', 'schnell'],
    ['compact', 'compact'],
    ['deep', 'deep'],
    ['tief', null],
    ['toString', null],
    [undefined, null],
    [7, null],
  ] as const)('names %s as the report profile %s', (value, expected) => {
    expect(reportProfileOf(value)).toBe(expected)
  })
})
