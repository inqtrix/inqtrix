import { describe, expect, it } from 'vitest'

import type { QuotaDimensionUsage } from '@/features/quota'
import { storageMeterText } from './storageMeter'

const TEXTS = { storage: '{used} von {total}', storageUsed: '{used} belegt' }

function storedBytes(used: number, limit: number | null): QuotaDimensionUsage {
  return { dimension: 'stored_bytes', limit, period_start: 0, remaining: limit === null ? null : limit - used, reset_at: 0, used }
}

describe('the storage meter', () => {
  it('measures against the stored-bytes quota the server sets for the person', () => {
    const gib = 1024 * 1024 * 1024
    expect(storageMeterText(5, [storedBytes(gib / 4, gib)], TEXTS, 'de')).toBe('256 MB von 1,0 GB')
  })

  it('says only what the files take when the server sets no limit', () => {
    expect(storageMeterText(2 * 1024 * 1024, [], TEXTS, 'de')).toBe('2,0 MB belegt')
    expect(storageMeterText(2 * 1024 * 1024, [storedBytes(10, null)], TEXTS, 'de')).toBe('2,0 MB belegt')
  })
})
