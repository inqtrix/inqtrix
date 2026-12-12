import { useMemo, useRef } from 'react'

import { fetchServerFileContent, type ClientOptions } from '@/api/inqtrixClient'
import type { FileAssetRecord } from '@/features/project/types'

export type OriginalBytes = { blob: Blob; contentType: string }
export type LoadOriginal = () => Promise<OriginalBytes>

const PDF = 'application/pdf'
/** How many pages the demo's sample has for a file that names no count. */
const SAMPLE_PAGES = 3

/** Whether a file is one whose pages can be shown. */
export function isPdf(asset: Pick<FileAssetRecord, 'fileName' | 'mimeType'>): boolean {
  return asset.mimeType === PDF || /\.pdf$/i.test(asset.fileName)
}

/**
 * Where a file's original comes from: the server that holds it or, in the
 * demo, a sample made for it. Null where there is none. What was fetched
 * last is kept, so that the sheet and the large view of one file share the
 * bytes; a failed fetch is not kept, and the next look tries again.
 */
export function useFileOriginal(
  asset: FileAssetRecord | null,
  options: ClientOptions | null,
  demo: boolean,
): LoadOriginal | null {
  const kept = useRef<{ bytes: Promise<OriginalBytes>; key: string } | null>(null)
  const id = asset?.id ?? null
  const serverFileId = asset?.serverFileId ?? null
  const sample = demo && asset !== null && !serverFileId && isPdf(asset)
  const pages = asset?.pageCount ?? SAMPLE_PAGES
  const title = asset ? asset.title || asset.fileName : ''
  return useMemo(() => {
    if (!id) return null
    const fetchBytes: LoadOriginal | null = serverFileId && options
      ? () => fetchServerFileContent(serverFileId, options)
      : sample
        ? async () => {
            const { demoOriginalPdf } = await import('@/features/project/demoOriginal')
            return { blob: demoOriginalPdf({ pages, title }), contentType: PDF }
          }
        : null
    if (!fetchBytes) return null
    const key = `${id}\u001f${serverFileId ?? ''}`
    return () => {
      if (kept.current?.key === key) return kept.current.bytes
      const bytes = fetchBytes()
      kept.current = { bytes, key }
      bytes.catch(() => {
        if (kept.current?.bytes === bytes) kept.current = null
      })
      return bytes
    }
  }, [id, options, pages, sample, serverFileId, title])
}
