import { useMemo, useState } from 'react'

import type { ClientOptions } from '@/api/inqtrixClient'
import { Segmented, type SegmentedOption } from '@/components/ui/segmented'
import { FilePreviewBody, useFilePreviewTabs, type FilePreviewTab } from '@/features/files/FilePreviewBody'
import type { FileAssetRecord } from '@/features/project/types'
import { useLocale } from '@/i18n/LocaleProvider'
import { cn } from '@/lib/utils'
import { isPdf, type LoadOriginal } from './useFileOriginal'

/** The widest a page is drawn at 100 % in the large view, in px: a page as
 * wide as a large screen would show only its first lines. */
const LARGE_PAGE_PX = 880

/**
 * A file to look at: the file itself, page by page, where its original can
 * be shown, and the text read from it. The bar above chooses between the two
 * and carries the pages' controls: which page is being read, and the zoom.
 * Where the pages cannot be shown the bar says why, and the text stands
 * alone. `large` is the view that has the screen: the pages beside a strip
 * of all of them and no wider than they read well, the text in a column.
 */
export function FileView({
  asset,
  large = false,
  load,
  options,
}: {
  asset: FileAssetRecord
  large?: boolean
  /** Fetches the original; null where there is none. */
  load: LoadOriginal | null
  options: ClientOptions | null
}) {
  const { t } = useLocale()
  const r = t.resources
  // The pages of a file are shown where its original can be fetched and is
  // of a kind that has pages to draw.
  const pages = load && isPdf(asset) ? load : null
  const paged = pages !== null
  const { originalOpened, switchTab, tab } = useFilePreviewTabs(paged ? 'original' : 'markdown')
  const [controls, setControls] = useState<HTMLDivElement | null>(null)
  const viewer = useMemo(
    () => ({ controlsTarget: controls, pageMax: large ? LARGE_PAGE_PX : undefined, rail: large }),
    [controls, large],
  )
  const views: SegmentedOption<FilePreviewTab>[] = [
    { label: r.viewFile, value: 'original' },
    { label: r.viewText, value: 'markdown' },
  ]
  return (
    <div className="inqtrix-file-view" data-file-view={tab === 'original' ? 'file' : 'text'}>
      <div className="inqtrix-file-bar">
        {paged ? (
          <Segmented label={r.viewOf} onChange={switchTab} options={views} value={tab} />
        ) : (
          <p className="min-w-0 t-meta text-muted-foreground" data-file-text-only>
            {load ? r.textOnlyNoPages : r.textOnlyNoOriginal}
          </p>
        )}
        <div
          className={cn('ml-auto flex shrink-0 items-center gap-1', tab !== 'original' && 'hidden')}
          data-file-controls
          ref={setControls}
        />
      </div>
      <FilePreviewBody
        asset={asset}
        loadOriginal={pages ?? undefined}
        measure={large}
        options={options}
        originalOpened={originalOpened}
        tab={tab}
        viewer={viewer}
      />
    </div>
  )
}
