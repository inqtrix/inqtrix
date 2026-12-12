import { useEffect, useId, useState } from 'react'

import type { ClientOptions } from '@/api/inqtrixClient'
import {
  Check,
  Copy,
  Download,
  FolderInput,
  Maximize2,
  MoreHorizontal,
  PencilLine,
  Plus,
  Trash2,
} from '@/components/icons'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuSub,
  DropdownMenuSubContent,
  DropdownMenuSubTrigger,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { IconTile } from '@/components/ui/icon-tile'
import { SheetHead, SheetTitle } from '@/components/ui/sheet'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { Window, WindowDismiss, WindowHead, WindowTitle } from '@/components/ui/window'
import type { FileAssetRecord } from '@/features/project/types'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { FileState } from './FileListRow'
import { FileView } from './FileView'
import { fileStatus, formatAddedAtFull, formatBytes, typeMeta } from './helpers'
import { KnowledgeTargetItems } from './KnowledgeTargets'
import type { FileKnowledge, FileWay, KnowledgeTarget, MoveTarget } from './resourcesModel'
import type { LoadOriginal } from './useFileOriginal'
import { fill } from '@/i18n/fill'

/** How long the button says that the short name was copied. */
const COPIED_FOR_MS = 1600

export type FileSheetProps = {
  asset: FileAssetRecord
  /** Saving the original has just failed. */
  downloadFailed: boolean
  knowledge: FileKnowledge
  /** Fetches the original; null where there is none. */
  load: LoadOriginal | null
  moveTargets: readonly MoveTarget[]
  onClose: () => void
  onDelete: () => void
  /** Saves the original to the person's computer; null where there is none. */
  onDownload: (() => void) | null
  onLarge: () => void
  onMove: (sectionId: string, groupId: string | null) => void
  onRename: () => void
  options: ClientOptions | null
  /** Collection and group the file lies in. */
  place: string
  /** The id the sheet is named by. */
  titleId: string
  /** Where the file can go in the knowledge; absent where nothing can be
   * taken in, so that no way there is offered. */
  toKnowledge?: {
    /** Puts the file into an index. */
    onAdd: (indexId: string) => void
    /** Opens the sheet that creates an index, with the file chosen. */
    onNew: () => void
    targets: readonly KnowledgeTarget[]
  }
  way: FileWay
}

/**
 * What the sheet of a file shows: the file itself and the text read from
 * it, and below what there is to know about it: how it is called in an
 * order, where it lies, what it is and whether the agent can find it. The
 * button at the head's end opens the file as large as the screen allows;
 * the menu beside it renames, moves, saves and deletes the file.
 */
export function FileSheet({
  asset,
  downloadFailed,
  knowledge,
  load,
  moveTargets,
  onClose,
  onDelete,
  onDownload,
  onLarge,
  onMove,
  onRename,
  options,
  place,
  titleId,
  toKnowledge,
  way,
}: FileSheetProps) {
  const { locale, t } = useLocale()
  const r = t.resources
  const meta = typeMeta(asset)
  const callName = `@files:${asset.label}`
  const [copied, setCopied] = useState(false)
  useEffect(() => {
    if (!copied) return undefined
    const timer = window.setTimeout(() => setCopied(false), COPIED_FOR_MS)
    return () => window.clearTimeout(timer)
  }, [copied])
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(callName)
      setCopied(true)
    } catch {
      // Without the clipboard the name stays readable and selectable.
    }
  }
  const kind = [
    meta.label,
    formatBytes(asset.sizeBytes, locale),
    asset.pageCount ? countLabel(asset.pageCount, r.pagesOne, r.pages) : null,
  ].filter(Boolean).join(' · ')

  return (
    <>
      <SheetHead backLabel={t.common.back} closeLabel={t.common.close} onClose={onClose}>
        <IconTile icon={meta.Icon} size="sm" tone="quiet" />
        <SheetTitle className="ml-1" id={titleId}>{asset.fileName}</SheetTitle>
        <Tooltip>
          <TooltipTrigger asChild>
            <Button aria-label={r.viewLarge} data-file-large onClick={onLarge} size="icon" type="button" variant="ghost">
              <Maximize2 />
            </Button>
          </TooltipTrigger>
          <TooltipContent>{r.viewLarge}</TooltipContent>
        </Tooltip>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              aria-label={fill(r.more, { name: asset.fileName })}
              data-file-sheet-more
              size="icon"
              type="button"
              variant="ghost"
            >
              <MoreHorizontal />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem onSelect={onRename}>
              <PencilLine aria-hidden className="text-muted-foreground" />
              {r.renameHandle}
            </DropdownMenuItem>
            {moveTargets.length > 0 ? (
              <DropdownMenuSub>
                <DropdownMenuSubTrigger>
                  <FolderInput aria-hidden className="text-muted-foreground" />
                  {t.fileLibrary.move}
                </DropdownMenuSubTrigger>
                <DropdownMenuSubContent className="max-h-72 overflow-y-auto">
                  {moveTargets.map((target) => (
                    <DropdownMenuItem
                      disabled={target.sectionId === asset.sectionId && target.groupId === asset.groupId}
                      key={target.key}
                      onSelect={() => onMove(target.sectionId, target.groupId)}
                    >
                      {target.label}
                    </DropdownMenuItem>
                  ))}
                </DropdownMenuSubContent>
              </DropdownMenuSub>
            ) : null}
            {onDownload ? (
              <DropdownMenuItem onSelect={onDownload}>
                <Download aria-hidden className="text-muted-foreground" />
                {r.download}
              </DropdownMenuItem>
            ) : null}
            <DropdownMenuSeparator />
            <DropdownMenuItem className="text-destructive focus:text-destructive" onSelect={onDelete}>
              <Trash2 aria-hidden />
              {t.fileLibrary.remove}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SheetHead>

      <FileView asset={asset} load={load} options={options} />

      <div className="inqtrix-file-facts" data-file-facts>
        <div className="flex flex-wrap items-center gap-1">
          <code className="inqtrix-call-name t-mono" data-file-call-name>{callName}</code>
          {/* Where the name leaves no room, both buttons move below it together. */}
          <span className="ml-1 flex items-center gap-1">
            <Button onClick={() => void copy()} size="sm" type="button" variant="ghost">
              {copied ? <Check /> : <Copy />}
              {copied ? t.common.copied : r.copy}
            </Button>
            <Button onClick={onRename} size="sm" type="button" variant="ghost">
              <PencilLine />
              {r.change}
            </Button>
          </span>
        </div>
        <dl className="inqtrix-facts">
          <dt className="t-meta">{r.columnPlace}</dt>
          <dd className="t-list-regular" data-fact="place">{place}</dd>
          <dt className="t-meta">{r.factKind}</dt>
          <dd className="t-list-regular" data-fact="kind">{kind}</dd>
          <dt className="t-meta">{r.columnAdded}</dt>
          <dd className="t-list-regular" data-fact="added">{formatAddedAtFull(asset.createdAt, locale)}</dd>
          <dt className="t-meta">{r.columnKnowledge}</dt>
          {/* Whether the agent finds the file, and beside it the way into the
              knowledge; where the words leave no room, the way moves below. */}
          <dd className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-1" data-fact="knowledge">
            <FileState asset={asset} knowledge={knowledge} way={way} />
            {toKnowledge ? (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button data-file-to-knowledge size="sm" type="button" variant="ghost">
                    <Plus />
                    {r.toKnowledge}
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="start" className="max-h-72 overflow-y-auto">
                  <KnowledgeTargetItems onAdd={toKnowledge.onAdd} onNew={toKnowledge.onNew} targets={toKnowledge.targets} />
                </DropdownMenuContent>
              </DropdownMenu>
            ) : null}
          </dd>
          {fileStatus(asset) === 'truncated' ? (
            <>
              <dt className="t-meta">{r.factText}</dt>
              <dd className="t-list-regular text-warning" data-fact="text">{r.textCut}</dd>
            </>
          ) : null}
        </dl>
        {downloadFailed ? (
          <p className="t-meta text-warning" data-file-download-failed role="alert">{r.downloadFailed}</p>
        ) : null}
      </div>
    </>
  )
}

/**
 * A file as large as the screen allows: a window with the file's name, the
 * way to save it and the way out, and below the same view as the sheet's,
 * with the room to read. Escape closes it and returns to the sheet.
 */
export function FileWindow({
  asset,
  load,
  onClose,
  onDownload,
  open,
  options,
}: Pick<FileSheetProps, 'asset' | 'load' | 'onClose' | 'onDownload' | 'options'> & { open: boolean }) {
  const { t } = useLocale()
  const r = t.resources
  const titleId = useId()
  return (
    <Window className="flex-col" labelledBy={titleId} onClose={onClose} open={open} size="full">
      <WindowHead>
        <IconTile icon={typeMeta(asset).Icon} size="sm" tone="quiet" />
        <WindowTitle className="flex-1" id={titleId}>{asset.fileName}</WindowTitle>
        {onDownload ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button aria-label={r.download} data-file-download onClick={onDownload} size="icon" type="button" variant="ghost">
                <Download />
              </Button>
            </TooltipTrigger>
            <TooltipContent>{r.download}</TooltipContent>
          </Tooltip>
        ) : null}
        <WindowDismiss label={r.closeLarge} onClose={onClose} />
      </WindowHead>
      <div className="inqtrix-place flex min-h-0 flex-1 flex-col" data-file-large-view>
        <FileView asset={asset} large load={load} options={options} />
      </div>
    </Window>
  )
}
