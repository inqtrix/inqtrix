import type { QuotaDimensionUsage } from '@/features/quota'
import { fill } from '@/i18n/fill'
import { formatBytes } from './helpers'

/**
 * The text of the storage meter: what the person's stored-bytes quota holds,
 * against the limit the server sets; without a limit only what the files take.
 */
export function storageMeterText(
  filesBytes: number,
  quotaRows: readonly QuotaDimensionUsage[],
  texts: { storage: string; storageUsed: string },
  locale: 'de' | 'en',
): string {
  const quota = quotaRows.find((row) => row.dimension === 'stored_bytes')
  if (quota && quota.limit !== null) {
    return fill(texts.storage, { total: formatBytes(quota.limit, locale), used: formatBytes(quota.used, locale) })
  }
  return fill(texts.storageUsed, { used: formatBytes(filesBytes, locale) })
}
