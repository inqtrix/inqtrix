import { useImperativeHandle, useRef, useState, type DragEvent, type ReactNode, type Ref } from 'react'

import {
  ArrowUpDown,
  ChevronRight,
  Folder,
  FolderOpen,
  FolderPlus,
  HardDrive,
  Inbox,
  MoreHorizontal,
  PencilLine,
  RotateCcw,
  Search,
  Trash2,
  Upload,
} from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Card, CardFoot, CardHead, CardText, Gallery } from '@/components/ui/card'
import { DataList, DataListBody, DataListCheck, DataListColumn, DataListHead } from '@/components/ui/data-list'
import { Dialog } from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { EmptyState } from '@/components/ui/empty-state'
import { IconTile } from '@/components/ui/icon-tile'
import { Input } from '@/components/ui/input'
import type { FileAssetRecord } from '@/features/project/types'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { isInternalFileDrag, FILE_DRAG_TYPE, type SortMode, type ViewMode } from './constants'
import { storageMeterText } from './storageMeter'
import { useQuotaUsageData } from '@/features/quota'
import { FileListRow, FileState } from './FileListRow'
import { formatAddedDay, formatBytes, typeMeta } from './helpers'
import { fileWay, placeColumn, type FileKnowledge, type MoveTarget } from './resourcesModel'
import { fill } from '@/i18n/fill'

/** Where a person is among the files: all of them, a collection, or one of
 * its groups. */
export type FilesLevel = { kind: 'all' } | { groupId?: string | null; kind: 'collection'; sectionId: string }

/** A collection or a group as the level above the list shows it. */
export type LevelEntry = {
  count: number
  deletionError?: string | null
  deletionOperationId?: string | null
  id: string
  lifecycleStatus?: 'active' | 'deleting' | 'delete_failed'
  /** A group's handle as a mention names it, after `@filegroups:`. */
  mention?: string
  /** One a person made: it can be renamed and deleted, and files can be
   * put into it. The place of files from sessions and the editor is not. */
  own: boolean
  title: string
}

const NO_KNOWLEDGE: FileKnowledge = { kind: 'none' }
// In a narrow place the name has the room of the row: what a file says about
// itself takes 160 px at the most, which holds "not in the knowledge" in
// either language, and a longer word is cut short there. Left to its
// content, the longest word of any row would set the column for all.
const COLUMNS = {
  narrow: 'minmax(0, 1fr) fit-content(10rem)',
  roomy: 'minmax(0, 1.6fr) minmax(0, 1fr) 13rem',
  wide: 'minmax(0, 1.8fr) minmax(0, 1fr) 5.5rem 6.5rem 15rem',
}
// The same list where its place goes without saying: the name takes the
// room of the column of places.
const COLUMNS_WITHOUT_PLACE = {
  narrow: COLUMNS.narrow,
  roomy: 'minmax(0, 1fr) 13rem',
  wide: 'minmax(0, 1fr) 5.5rem 6.5rem 15rem',
}

type Ask =
  | { kind: 'rename-file'; id: string; value: string }
  | { kind: 'rename-level'; group: boolean; id: string; value: string }
  /** A new collection, or a new group of the collection named, asks for
   * its name first, as a folder does. */
  | { kind: 'new-level'; sectionId: string | null; value: string }
  | { kind: 'delete-file'; id: string; name: string }
  | { kind: 'delete-selection' }
  | { kind: 'delete-level'; group: boolean; id: string }
  | null

/** What asks through the pane's dialog from outside it, such as the sheet of
 * a file. */
export type FilesPaneAsks = {
  deleteFile: (file: Pick<FileAssetRecord, 'fileName' | 'id'>) => void
  renameFile: (file: Pick<FileAssetRecord, 'id' | 'label'>) => void
}

export type FilesPaneProps = {
  asks?: Ref<FilesPaneAsks>
  canRetryUpload: (fileId: string) => boolean
  collections: readonly LevelEntry[]
  /** The line under the path when deletions cannot be followed right now. */
  deletionNotice: string | null
  /** The line under the path that names files a choice left behind for
   * their size, or nothing. */
  uploadRefusal?: ReactNode
  /** The files of the level, as searched and sorted. */
  files: readonly FileAssetRecord[]
  /** The groups of the open collection. */
  groups: readonly LevelEntry[]
  /** What the page offers above its files of its own accord, or nothing. */
  hint?: ReactNode
  knowledge: ReadonlyMap<string, FileKnowledge>
  level: FilesLevel
  moveTargets: readonly MoveTarget[]
  onClearSelection: () => void
  onDeleteCollection: (sectionId: string) => void
  onDeleteFile: (fileId: string) => void
  onDeleteGroup: (groupId: string) => void
  onDeleteSelected: () => void
  /** A file of the list dropped onto a collection or a group. */
  onDropFile: (fileId: string, sectionId: string, groupId: string | null) => void
  onLevel: (level: FilesLevel) => void
  onMoveFile: (fileId: string, sectionId: string, groupId: string | null) => void
  onNewCollection: (title: string) => void
  onNewGroup: (sectionId: string, title: string) => void
  onOpenFile: (fileId: string) => void
  onRenameCollection: (sectionId: string, title: string) => void
  onRenameFile: (fileId: string, label: string) => void
  onRenameGroup: (groupId: string, title: string) => void
  onRetryDeletion: (operationId: string) => void
  onRetryUpload: (fileId: string) => void
  onSelectAll: () => void
  onSort: (sort: SortMode) => void
  onToggleSelect: (fileId: string, options: { additive?: boolean; range?: boolean }) => void
  onUpload: () => void
  /** Files cannot go here now (the collection is being deleted). */
  uploadBlocked: boolean
  /** The file that is open beside or over the list. */
  openFileId: string | null
  placeOf: (asset: FileAssetRecord) => string
  searching: boolean
  selectedIds: ReadonlySet<string>
  sort: SortMode
  storageBytes: number
  /** The dialogs of the selection's bar ask through the pane. */
  selectionAsk: { deleteSelection: boolean; onDone: () => void }
  view: ViewMode
}

/**
 * The files of the resources: where a person is, the collections or groups
 * of that level as cards, and the level's files as a list or as tiles. A
 * card leads into its collection or group and takes files of the list
 * dropped onto it. Renaming and deleting ask in a dialog.
 */
export function FilesPane(props: FilesPaneProps) {
  const {
    canRetryUpload,
    collections,
    deletionNotice,
    files,
    groups,
    knowledge,
    uploadRefusal,
    level,
    moveTargets,
    onLevel,
    openFileId,
    placeOf,
    searching,
    selectedIds,
    sort,
    view,
  } = props
  const { locale, t } = useLocale()
  const r = t.resources
  const quotaRows = useQuotaUsageData().rows
  const [ask, setAsk] = useState<Ask>(null)
  const [dropKey, setDropKey] = useState<string | null>(null)
  const askFieldRef = useRef<HTMLInputElement>(null)
  useImperativeHandle(props.asks, () => ({
    deleteFile: (file) => setAsk({ id: file.id, kind: 'delete-file', name: file.fileName }),
    renameFile: (file) => setAsk({ id: file.id, kind: 'rename-file', value: file.label }),
  }), [])

  const collection = level.kind === 'collection' ? collections.find((entry) => entry.id === level.sectionId) ?? null : null
  const group = level.kind === 'collection' && level.groupId ? groups.find((entry) => entry.id === level.groupId) ?? null : null
  const cards = searching ? [] : level.kind === 'all' ? collections : group ? [] : groups
  // Where a file lies, as far as the level does not say it already: the
  // column goes where it would stand empty in every row.
  const column = placeColumn(level, searching)
  const placeIn = (asset: FileAssetRecord): string => (
    column === 'collection'
      ? placeOf(asset)
      : column === 'group' ? groups.find((entry) => entry.id === asset.groupId)?.title ?? '' : ''
  )
  const showPlace = files.some((asset) => placeIn(asset) !== '')
  const here = group ?? collection
  const hereIsGroup = group !== null
  const settled = (entry: LevelEntry | null) => entry !== null && (entry.lifecycleStatus ?? 'active') === 'active'
  const allSelected = files.length > 0 && selectedIds.size === files.length
  const deleteSelection = props.selectionAsk.deleteSelection

  const dropOnto = (key: string, sectionId: string, groupId: string | null) => ({
    'data-drop': dropKey === key || undefined,
    onDragLeave: () => setDropKey((now) => (now === key ? null : now)),
    onDragOver: (event: DragEvent) => {
      if (!isInternalFileDrag(event)) return
      event.preventDefault()
      event.dataTransfer.dropEffect = 'move'
      setDropKey(key)
    },
    onDrop: (event: DragEvent) => {
      if (!isInternalFileDrag(event)) return
      event.preventDefault()
      event.stopPropagation()
      const fileId = event.dataTransfer.getData(FILE_DRAG_TYPE)
      if (fileId) props.onDropFile(fileId, sectionId, groupId)
      setDropKey(null)
    },
  })

  const sortOptions: { label: string; value: SortMode }[] = [
    { label: t.fileLibrary.sortRecent, value: 'recent' },
    { label: t.fileLibrary.sortName, value: 'name' },
    { label: t.fileLibrary.sortSize, value: 'size' },
    { label: t.fileLibrary.sortPages, value: 'pages' },
  ]
  const sortLabel = sortOptions.find((option) => option.value === sort)?.label ?? sortOptions[0].label

  const levelMenu = (entry: LevelEntry, isGroup: boolean): ReactNode => (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          aria-label={fill((isGroup ? r.groupMore : r.collectionMore), { name: entry.title })}
          data-level-more
          size="icon"
          type="button"
          variant="ghost"
        >
          <MoreHorizontal />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuItem onSelect={() => setAsk({ group: isGroup, id: entry.id, kind: 'rename-level', value: entry.title })}>
          <PencilLine aria-hidden className="text-muted-foreground" />
          {r.rename}
        </DropdownMenuItem>
        <DropdownMenuSeparator />
        <DropdownMenuItem
          className="text-destructive focus:text-destructive"
          onSelect={() => setAsk({ group: isGroup, id: entry.id, kind: 'delete-level' })}
        >
          <Trash2 aria-hidden />
          {isGroup ? r.dissolveGroup : t.fileLibrary.removeCollection}
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )

  const levelState = (entry: LevelEntry, isGroup: boolean): ReactNode => {
    if (entry.lifecycleStatus === 'deleting') {
      return (
        <span className="t-meta text-muted-foreground" data-level-state="leaving" role="status">
          {isGroup ? t.fileLibrary.groupDeletionRunning : t.fileLibrary.collectionDeletionRunning}
        </span>
      )
    }
    if (entry.lifecycleStatus === 'delete_failed') {
      return (
        <span className="flex min-w-0 items-center gap-1 t-meta text-destructive" data-level-state="leave-failed" role="status">
          <span className="truncate">
            {entry.deletionError ?? (isGroup ? t.fileLibrary.groupDeletionFailed : t.fileLibrary.collectionDeletionFailed)}
          </span>
          {entry.deletionOperationId ? (
            <Button
              aria-label={isGroup ? t.fileLibrary.groupDeletionRetry : t.fileLibrary.collectionDeletionRetry}
              onClick={() => props.onRetryDeletion(entry.deletionOperationId as string)}
              size="icon"
              type="button"
              variant="ghost"
            >
              <RotateCcw />
            </Button>
          ) : null}
        </span>
      )
    }
    return null
  }

  const asking = ask ?? (deleteSelection ? { kind: 'delete-selection' as const } : null)
  /** Makes the new collection or group under the name the person gave. */
  const createLevel = (asked: Extract<Ask, { kind: 'new-level' }>) => {
    const name = asked.value.trim()
    if (asked.sectionId === null) props.onNewCollection(name)
    else props.onNewGroup(asked.sectionId, name)
  }
  const closeAsk = () => {
    setAsk(null)
    if (deleteSelection) props.selectionAsk.onDone()
  }

  return (
    <>
      <div className="inqtrix-page-column inqtrix-path-row" data-files-path>
        <nav aria-label={r.path} className="flex min-w-0 items-center gap-1">
          {level.kind === 'all' ? (
            <span aria-current="page" className="truncate t-list text-foreground">{r.allFiles}</span>
          ) : (
            <button className="inqtrix-path-step t-list-regular" onClick={() => onLevel({ kind: 'all' })} type="button">
              {r.allFiles}
            </button>
          )}
          {collection ? (
            <>
              <ChevronRight aria-hidden className="icon-xs shrink-0 text-muted-foreground" />
              {group ? (
                <button
                  className="inqtrix-path-step t-list-regular"
                  onClick={() => onLevel({ kind: 'collection', sectionId: collection.id })}
                  type="button"
                >
                  {collection.title}
                </button>
              ) : (
                <span aria-current="page" className="truncate t-list text-foreground">{collection.title}</span>
              )}
            </>
          ) : null}
          {group ? (
            <>
              <ChevronRight aria-hidden className="icon-xs shrink-0 text-muted-foreground" />
              <span aria-current="page" className="truncate t-list text-foreground">{group.title}</span>
            </>
          ) : null}
        </nav>
        <span className="shrink-0 t-meta text-muted-foreground" data-files-count>
          {countLabel(files.length, r.filesOne, r.files)}
        </span>
        {here ? levelState(here, hereIsGroup) : null}
        <span className="ml-auto flex shrink-0 items-center gap-1">
          <span aria-label={r.storageLabel} className="inqtrix-storage t-meta" data-files-storage role="img">
            <HardDrive aria-hidden className="icon-xs" />
            {storageMeterText(props.storageBytes, quotaRows, r, locale)}
          </span>
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button aria-label={`${r.sort}: ${sortLabel}`} data-files-sort size="sm" type="button" variant="ghost">
                <ArrowUpDown />
                <span className="narrow-place:sr-only">{sortLabel}</span>
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuRadioGroup onValueChange={(value) => props.onSort(value as SortMode)} value={sort}>
                {sortOptions.map((option) => (
                  <DropdownMenuRadioItem key={option.value} value={option.value}>{option.label}</DropdownMenuRadioItem>
                ))}
              </DropdownMenuRadioGroup>
            </DropdownMenuContent>
          </DropdownMenu>
          {here && here.own && settled(here) ? levelMenu(here, hereIsGroup) : null}
        </span>
      </div>

      {deletionNotice ? (
        <p className="inqtrix-page-column mb-2 t-meta text-warning" data-files-deletion-notice role="status">{deletionNotice}</p>
      ) : null}
      {uploadRefusal}

      <div className="inqtrix-page-column min-h-0 flex-1 overflow-y-auto pb-20" data-files-scroll>
        {cards.length > 0 || (!searching && !group && (level.kind === 'all' || settled(collection))) ? (
          <div
            aria-label={level.kind === 'all' ? r.collections : r.groups}
            className="inqtrix-level-cards"
            data-files-levels
            role="group"
          >
            {cards.map((entry) => {
              const isGroup = level.kind !== 'all'
              const key = `${isGroup ? 'group' : 'collection'}:${entry.id}`
              const target = isGroup && collection
                ? { groupId: entry.id, sectionId: collection.id }
                : { groupId: null, sectionId: entry.id }
              const takes = entry.own && settled(entry)
              return (
                <div
                  className="inqtrix-level-card"
                  data-level={entry.id}
                  key={key}
                  {...(takes ? dropOnto(key, target.sectionId, target.groupId) : {})}
                >
                  <IconTile icon={isGroup ? FolderOpen : Folder} />
                  <span className="flex min-w-0 flex-1 flex-col">
                    <button
                      className="inqtrix-level-name truncate t-list text-foreground"
                      onClick={() => onLevel(isGroup && collection
                        ? { groupId: entry.id, kind: 'collection', sectionId: collection.id }
                        : { kind: 'collection', sectionId: entry.id })}
                      type="button"
                    >
                      {entry.title}
                    </button>
                    {levelState(entry, isGroup) ?? (
                      <span className="truncate t-meta text-muted-foreground">
                        {countLabel(entry.count, r.filesOne, r.files)}
                        {isGroup && entry.mention ? <span className="t-mono"> · @filegroups:{entry.mention}</span> : null}
                      </span>
                    )}
                  </span>
                  {takes ? levelMenu(entry, isGroup) : null}
                </div>
              )
            })}
            {level.kind === 'all' ? (
              <button className="inqtrix-level-card" data-level-new onClick={() => setAsk({ kind: 'new-level', sectionId: null, value: r.newCollection })} type="button">
                <IconTile icon={FolderPlus} tone="quiet" />
                <span className="t-list-regular text-muted-foreground">{r.newCollection}</span>
              </button>
            ) : collection && collection.own && settled(collection) ? (
              <button className="inqtrix-level-card" data-level-new onClick={() => setAsk({ kind: 'new-level', sectionId: collection.id, value: r.newGroup })} type="button">
                <IconTile icon={FolderPlus} tone="quiet" />
                <span className="t-list-regular text-muted-foreground">{r.newGroup}</span>
              </button>
            ) : null}
          </div>
        ) : null}

        {props.hint}

        {files.length === 0 ? (
          searching ? (
            <EmptyState body={r.nothingFoundBody} data-files-none icon={Search} title={r.nothingFound} />
          ) : (
            <EmptyState
              // The page's one button to upload while it is empty: the head
              // leaves its own out meanwhile.
              action={(
                <Button data-files-upload disabled={props.uploadBlocked} onClick={props.onUpload} type="button">
                  <Upload />
                  {t.fileLibrary.upload}
                </Button>
              )}
              body={r.emptyBody}
              data-files-empty
              icon={Inbox}
              title={level.kind === 'all' ? r.emptyTitle : r.emptyCollection}
            />
          )
        ) : view === 'list' ? (
          <DataList columns={showPlace ? COLUMNS : COLUMNS_WITHOUT_PLACE} data-files-list label={r.list} selectable selecting={selectedIds.size > 0}>
            <DataListHead>
              <DataListCheck
                checked={allSelected ? true : selectedIds.size > 0 ? 'some' : false}
                label={r.selectAll}
                onChange={allSelected ? props.onClearSelection : props.onSelectAll}
              />
              <DataListColumn>{r.columnName}</DataListColumn>
              {showPlace ? (
                <DataListColumn data-files-place-column={column ?? undefined} from="roomy">
                  {column === 'group' ? r.columnGroup : r.columnPlace}
                </DataListColumn>
              ) : null}
              <DataListColumn from="wide">{r.columnSize}</DataListColumn>
              <DataListColumn from="wide">{r.columnAdded}</DataListColumn>
              <DataListColumn>{r.columnKnowledge}</DataListColumn>
            </DataListHead>
            <DataListBody>
              {files.map((asset) => (
                <FileListRow
                  asset={asset}
                  canRetryUpload={canRetryUpload(asset.id)}
                  current={asset.id === openFileId}
                  key={asset.id}
                  knowledge={knowledge.get(asset.id) ?? NO_KNOWLEDGE}
                  moveTargets={moveTargets}
                  onDelete={(id) => setAsk({ id, kind: 'delete-file', name: asset.fileName })}
                  onMove={props.onMoveFile}
                  onOpen={props.onOpenFile}
                  onRename={(id) => setAsk({ id, kind: 'rename-file', value: asset.label })}
                  onRetryDeletion={props.onRetryDeletion}
                  onRetryUpload={props.onRetryUpload}
                  onToggleSelect={props.onToggleSelect}
                  place={showPlace ? placeIn(asset) : null}
                  selected={selectedIds.has(asset.id)}
                  way={fileWay(asset)}
                />
              ))}
            </DataListBody>
          </DataList>
        ) : (
          <Gallery data-files-tiles>
            {files.map((asset) => (
              <Card data-file={asset.id} key={asset.id} onClick={() => props.onOpenFile(asset.id)} selected={asset.id === openFileId}>
                <CardHead icon={typeMeta(asset).Icon} title={asset.fileName} />
                <CardText>
                  {[placeIn(asset), formatBytes(asset.sizeBytes, locale)].filter(Boolean).join(' · ')}
                </CardText>
                <CardFoot>
                  <FileState asset={asset} knowledge={knowledge.get(asset.id) ?? NO_KNOWLEDGE} way={fileWay(asset)} />
                  <span className="ml-auto shrink-0 t-meta text-muted-foreground">{formatAddedDay(asset.createdAt, locale)}</span>
                </CardFoot>
              </Card>
            ))}
          </Gallery>
        )}
      </div>

      <Dialog
        closeLabel={t.common.close}
        footer={(
          <>
            <Button onClick={closeAsk} type="button" variant="ghost">{t.common.cancel}</Button>
            <Button
              data-ask-confirm
              disabled={asking?.kind === 'rename-file' || asking?.kind === 'rename-level' || asking?.kind === 'new-level' ? asking.value.trim() === '' : false}
              onClick={() => {
                if (!asking) return
                if (asking.kind === 'rename-file') props.onRenameFile(asking.id, asking.value.trim())
                else if (asking.kind === 'rename-level' && asking.group) props.onRenameGroup(asking.id, asking.value.trim())
                else if (asking.kind === 'rename-level') props.onRenameCollection(asking.id, asking.value.trim())
                else if (asking.kind === 'new-level') createLevel(asking)
                else if (asking.kind === 'delete-file') props.onDeleteFile(asking.id)
                else if (asking.kind === 'delete-selection') props.onDeleteSelected()
                else if (asking.group) props.onDeleteGroup(asking.id)
                else {
                  props.onDeleteCollection(asking.id)
                  if (level.kind === 'collection' && level.sectionId === asking.id) onLevel({ kind: 'all' })
                }
                if (asking.kind === 'delete-level' && asking.group && level.kind === 'collection' && level.groupId === asking.id) {
                  onLevel({ kind: 'collection', sectionId: level.sectionId })
                }
                closeAsk()
              }}
              type="button"
              variant={asking?.kind === 'rename-file' || asking?.kind === 'rename-level' || asking?.kind === 'new-level' ? 'default' : 'destructive'}
            >
              {asking?.kind === 'new-level'
                ? r.createLevel
                : asking?.kind === 'rename-file' || asking?.kind === 'rename-level'
                ? t.common.save
                : asking?.kind === 'delete-level' && asking.group
                  ? r.dissolveGroup
                  : t.common.delete}
            </Button>
          </>
        )}
        initialFocusRef={askFieldRef}
        onClose={closeAsk}
        open={asking !== null}
        title={
          asking?.kind === 'rename-file'
            ? r.renameHandle
            : asking?.kind === 'rename-level'
              ? (asking.group ? r.renameGroupTitle : r.renameCollectionTitle)
              : asking?.kind === 'new-level'
                ? (asking.sectionId === null ? r.newCollection : r.newGroup)
              : asking?.kind === 'delete-file'
                ? r.deleteTitle
                : asking?.kind === 'delete-selection'
                  ? countLabel(selectedIds.size, r.deleteSelectedTitleOne, r.deleteSelectedTitle)
                  : asking?.kind === 'delete-level'
                    ? (asking.group ? r.deleteGroupTitle : r.deleteCollectionTitle)
                    : ''
        }
      >
        {asking?.kind === 'rename-file' ? (
          <form
            className="flex flex-col gap-2"
            onSubmit={(event) => {
              event.preventDefault()
              if (asking.value.trim() === '') return
              props.onRenameFile(asking.id, asking.value.trim())
              closeAsk()
            }}
          >
            <p className="t-body text-foreground">{fill(r.renameHandleBody, { label: asking.value.trim() || '…' })}</p>
            <Input
              aria-label={r.handleField}
              data-ask-field
              ref={askFieldRef}
              onChange={(event) => setAsk({ ...asking, value: event.target.value })}
              value={asking.value}
            />
          </form>
        ) : asking?.kind === 'rename-level' ? (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              if (asking.value.trim() === '') return
              if (asking.group) props.onRenameGroup(asking.id, asking.value.trim())
              else props.onRenameCollection(asking.id, asking.value.trim())
              closeAsk()
            }}
          >
            <Input
              aria-label={r.nameField}
              data-ask-field
              ref={askFieldRef}
              onChange={(event) => setAsk({ ...asking, value: event.target.value })}
              value={asking.value}
            />
          </form>
        ) : asking?.kind === 'new-level' ? (
          <form
            onSubmit={(event) => {
              event.preventDefault()
              if (asking.value.trim() === '') return
              createLevel(asking)
              closeAsk()
            }}
          >
            <Input
              aria-label={r.nameField}
              data-ask-field
              ref={askFieldRef}
              onChange={(event) => setAsk({ ...asking, value: event.target.value })}
              // The proposed name is chosen, so typing replaces it.
              onFocus={(event) => event.currentTarget.select()}
              value={asking.value}
            />
          </form>
        ) : asking?.kind === 'delete-file' ? (
          <p className="t-body text-foreground">
            {fill(t.fileLibrary.removeFileHint, { label: asking.name })}
          </p>
        ) : asking?.kind === 'delete-selection' ? (
          <p className="t-body text-foreground">
            {countLabel(selectedIds.size, t.fileLibrary.removeSelectedHintOne, t.fileLibrary.removeSelectedHint)}
          </p>
        ) : asking?.kind === 'delete-level' ? (
          <p className="t-body text-foreground">
            {asking.group ? t.fileLibrary.removeGroupHint : t.fileLibrary.removeCollectionHint}
          </p>
        ) : null}
      </Dialog>
    </>
  )
}
