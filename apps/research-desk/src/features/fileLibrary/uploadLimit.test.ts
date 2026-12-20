import { describe, expect, it } from 'vitest'

import { splitByUploadLimit } from './uploadLimit'

describe('splitByUploadLimit', () => {
  const sized = (name: string, bytes: number) => new File(['x'.repeat(bytes)], name)

  it('lets every file through when the server publishes no limit', () => {
    const files = [sized('a.txt', 5), sized('b.txt', 5_000)]
    for (const limit of [undefined, null, 0]) {
      const { fitting, refused } = splitByUploadLimit(files, limit)
      expect(fitting.map((file) => file.name)).toEqual(['a.txt', 'b.txt'])
      expect(refused).toBeNull()
    }
  })

  it('leaves a file larger than the limit behind by name, and one of the limit fits', () => {
    const { fitting, refused } = splitByUploadLimit(
      [sized('klein.txt', 10), sized('genau.txt', 1_024), sized('gross.txt', 1_025)],
      1_024,
    )
    expect(fitting.map((file) => file.name)).toEqual(['klein.txt', 'genau.txt'])
    expect(refused).toEqual({ limitBytes: 1_024, names: ['gross.txt'] })
  })
})
