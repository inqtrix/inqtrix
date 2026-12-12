import { memo, type DragEvent, type MouseEvent as ReactMouseEvent, type ReactNode } from 'react'

import { FolderInput, MoreHorizontal, PencilLine, RotateCcw, Trash2 } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { DataListCell, DataListCheck, DataListName, DataListRow } from '@/components/ui/data-list'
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
import { State } from '@/components/ui/state'
import type { FileAssetRecord } from '@/features/project/types'
import { useLocale } from '@/i18n/LocaleProvider'
import { FILE_DRAG_TYPE } from './constants'
import { fileStatus, formatAddedAtFull, formatAddedDay, formatBytes, typeMeta } from './helpers'
import { fileAtWork, type FileKnowledge, type FileWay, type MoveTarget } from './resourcesModel'
import { fill } from '@/i18n/fill'

export type FileListRowProps = {
  asset: FileAssetRecord
  /** Where the file lies beyond the level the list shows; null leaves the
   * column out, as the list's head does. */
  place: string | null
  /** Whether the file's bytes are still held, so that a failed upload can run again. */
  canRetryUpload: boolean
  /** The row whose file is open. */
  current: boolean
  knowledge: FileKnowledge
  moveTargets: readonly MoveTarget[]
  onDelete: (fileId: string) => void
  onMove: (fileId: string, sectionId: string, groupId: string | null) => void
  onOpen: (fileId: string) => void
  onRename: (fileId: string) => void
  onRetryDeletion: (operationId: string) => void
  onRetryUpload: (fileId: string) => void
  onToggleSelect: (fileId: string, options: { additive?: boolean; range?: boolean }) => void
  selected: boolean
  way: FileWay
}

/** A state of a file: a dot and its words (`components/ui/state`).
 * Where the place is narrower than the words, they are cut short. */
function Words({
  children,
  kind,
  more,
  tone,
}: {
  children: ReactNode
  kind: string
  /** In how many further indexes the file is. */
  more?: number
  tone?: 'attention' | 'done'
}) {
  return (
    <State className="min-w-0" data-file-state={kind} tone={tone}>
      <span className="truncate" data-file-words>{children}</span>
      {more ? <span className="flex-none t-hint text-muted-foreground">+{more}</span> : null}
    </State>
  )
}

/**
 * What a file says about itself in the last column: where it is on its way,
 * or whether the agent can find it. Green: the agent finds it, in the index
 * named. Yellow: something needs a person. Grey: it rests or is on its way.
 */
export function FileState({ asset, knowledge, way }: Pick<FileListRowProps, 'asset' | 'knowledge' | 'way'>) {
  const { t } = useLocale()
  const r = t.resources
  if (way.kind === 'leaving') return <Words kind="leaving">{t.common.deleting}</Words>
  if (way.kind === 'leave-failed') return <Words kind="leave-failed" tone="attention">{r.leaveFailed}</Words>
  if (way.kind === 'upload-failed') return <Words kind="upload-failed" tone="attention">{r.uploadFailed}</Words>
  if (way.kind === 'coming') return <Words kind="coming">{r.coming[way.step]}</Words>
  if (fileStatus(asset) === 'failed') return <Words kind="no-text" tone="attention">{r.noText}</Words>
  if (knowledge.kind === 'in') return <Words kind="in" more={knowledge.more} tone="done">{knowledge.title}</Words>
  if (knowledge.kind === 'joining') return <Words kind="joining">{r.joining}</Words>
  if (knowledge.kind === 'waiting') return <Words kind="waiting">{fill(r.waiting, { title: knowledge.title })}</Words>
  if (knowledge.kind === 'no-text') return <Words kind="no-text" tone="attention">{r.noText}</Words>
  return <Words kind="none">{r.notInKnowledge}</Words>
}

/**
 * A file as a row of the list: its tile and name with how it is called, the
 * place it lies in, its size, the day it was added and whether the agent can
 * find it. The row opens the file; its check selects it; its menu renames,
 * moves and deletes it. In a narrow place the row leaves the room of its
 * menu to the name, and the menu stands in the file's sheet; only a row
 * that offers to run a failed upload again keeps what it offers. A file on
 * its way in or out says so in the last column, with a line along the row
 * while a job runs on it or an index takes it in, and offers the next step
 * where one has failed. It can be dragged onto a collection.
 */
export const FileListRow = memo(function FileListRow({
  asset,
  canRetryUpload,
  current,
  knowledge,
  moveTargets,
  onDelete,
  onMove,
  onOpen,
  onRename,
  onRetryDeletion,
  onRetryUpload,
  onToggleSelect,
  place,
  selected,
  way,
}: FileListRowProps) {
  const { locale, t } = useLocale()
  const r = t.resources
  const atRest = way.kind === 'rest' || way.kind === 'coming' || way.kind === 'upload-failed'
  const retryUpload = way.kind === 'upload-failed' && canRetryUpload
  const check = (event: ReactMouseEvent) => onToggleSelect(asset.id, { additive: true, range: event.shiftKey })
  const drag = atRest
    ? {
        draggable: true,
        onDragStart: (event: DragEvent) => {
          event.dataTransfer.setData(FILE_DRAG_TYPE, asset.id)
          event.dataTransfer.effectAllowed = 'move'
        },
      }
    : {}
  return (
    <DataListRow
      current={current}
      data-file={asset.id}
      muted={way.kind === 'leaving'}
      progress={fileAtWork(asset, knowledge, way) ? 'running' : undefined}
      selected={selected}
      {...drag}
    >
      <DataListCheck
        checked={selected}
        label={fill(t.fileLibrary.selectFile, { label: asset.fileName })}
        onChange={check}
      />
      {/* The short name works in an instruction in the editor; it stands in
          the file's sheet, ready to copy, not in every row. */}
      <DataListName
        leading={<IconTile icon={typeMeta(asset).Icon} size="sm" tone="quiet" />}
        onClick={() => onOpen(asset.id)}
        title={asset.fileName}
      />
      {place === null ? null : (
        <DataListCell className="truncate t-list-regular text-muted-foreground" data-file-place from="roomy">
          <span className="truncate">{place}</span>
        </DataListCell>
      )}
      <DataListCell className="t-list-regular tabular-nums text-muted-foreground" from="wide">
        {formatBytes(asset.sizeBytes, locale)}
      </DataListCell>
      <DataListCell className="t-list-regular text-muted-foreground" from="wide" title={formatAddedAtFull(asset.createdAt, locale)}>
        {formatAddedDay(asset.createdAt, locale)}
      </DataListCell>
      <DataListCell className="justify-between">
        <FileState asset={asset} knowledge={knowledge} way={way} />
        {way.kind === 'leaving' ? null : way.kind === 'leave-failed' ? (
          asset.deletionOperationId ? (
            <Button
              aria-label={t.fileLibrary.deletionRetry}
              data-file-retry
              onClick={() => onRetryDeletion(asset.deletionOperationId as string)}
              size="icon"
              type="button"
              variant="ghost"
            >
              <RotateCcw />
            </Button>
          ) : null
        ) : (
          <span className="inqtrix-list-actions" data-narrow={retryUpload ? undefined : 'away'}>
            {retryUpload ? (
              <Button aria-label={t.fileLibrary.uploadRetry} data-file-retry onClick={() => onRetryUpload(asset.id)} size="icon" type="button" variant="ghost">
                <RotateCcw />
              </Button>
            ) : null}
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button aria-label={fill(r.more, { name: asset.fileName })} data-file-more size="icon" type="button" variant="ghost">
                  <MoreHorizontal />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onSelect={() => onRename(asset.id)}>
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
                          onSelect={() => onMove(asset.id, target.sectionId, target.groupId)}
                        >
                          {target.label}
                        </DropdownMenuItem>
                      ))}
                    </DropdownMenuSubContent>
                  </DropdownMenuSub>
                ) : null}
                <DropdownMenuSeparator />
                <DropdownMenuItem className="text-destructive focus:text-destructive" onSelect={() => onDelete(asset.id)}>
                  <Trash2 aria-hidden />
                  {t.fileLibrary.remove}
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          </span>
        )}
      </DataListCell>
    </DataListRow>
  )
})
