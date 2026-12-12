import { useId, useRef, useState, type ReactNode } from 'react'

import { Database, Layers, MoreHorizontal, PencilLine, Plus, Trash2, Users } from '@/components/icons'
import { Button } from '@/components/ui/button'
import {
  DataList,
  DataListBody,
  DataListCell,
  DataListChevron,
  DataListColumn,
  DataListDetail,
  DataListFact,
  DataListHead,
  DataListName,
  DataListRow,
} from '@/components/ui/data-list'
import { Dialog } from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { IconTile } from '@/components/ui/icon-tile'
import { Input } from '@/components/ui/input'
import { SearchField } from '@/components/ui/search-field'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { SheetBand, SheetBody, SheetFoot, SheetHead, SheetTitle } from '@/components/ui/sheet'
import type {
  EmbedModelDescriptor,
  EmbedModelId,
  FileAssetRecord,
  IndexingJobLive,
  VectorIndexRecord,
  VectorIndexRunResult,
} from '@/features/project/types'
import type { EmbeddingQuota } from '@/features/quota/useEmbeddingQuota'
import { State } from '@/components/ui/state'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import type { TranslationDictionary } from '@/i18n/translations'
import { formatDurationMsShort, intlLocale } from '@/lib/time'
import { FileChoice, type FileChoiceProps } from './FileChoice'
import { chunkEstimate, formatAddedAt, formatBytes, typeMeta } from './helpers'
import { BuildLine, buildNote, indexConditionWords, knowledgeUnavailableLabel, knowledgeUnavailableSays } from './indexParts'
import { PausedBand } from './PausedBand'
import { footAtRest, unsettledFirst, type IndexCondition, type MemberCondition } from './resourcesModel'
import { fill } from '@/i18n/fill'

/** A file of the index as its row shows it. */
export type IndexMemberEntry = {
  asset: FileAssetRecord
  condition: MemberCondition
  /** The collection the file lies in, by its name. */
  place: string
}

export type IndexSheetProps = {
  /** Why the last thing a person did with the index failed, such as a
   * deletion the server refused. */
  actionError: string | null
  /** A person chooses files to add: the sheet shows the choice in the place
   * of what it says about the index. */
  adding: boolean
  /** The library the files to add are chosen from. */
  choice: Pick<FileChoiceProps, 'files' | 'groups' | 'sections'>
  condition: IndexCondition
  /** What the server says about context for sections; `null` while unknown. */
  contextualRetrievalEnabled: boolean | null
  /** The deletion of the index runs on the server. */
  deleting: boolean
  embedModels: readonly EmbedModelDescriptor[]
  embeddingQuota: EmbeddingQuota | null
  index: VectorIndexRecord
  /** The build that runs on the index, or `null`. */
  live: IndexingJobLive | null
  members: IndexMemberEntry[]
  /** Takes the chosen files into the index. */
  onAdd: (fileIds: string[]) => void
  /** Opens the choice of files to add. */
  onAddFiles: () => void
  onCancel: () => void
  /** Leaves the choice of files without adding any. */
  onCancelAdd: () => void
  onClose: () => void
  onDelete: () => void
  /** Takes one waiting file in by itself; absent where the index cannot. */
  onIndexMember?: (fileId: string) => void
  onModel: (model: EmbedModelId) => void
  /** Shows the documents of the collection the server keeps for the index;
   * absent where the index has none. */
  onOpenServerCollection?: () => void
  onReindex: () => void
  onRemoveMember: (fileId: string) => void
  onRename: (title: string) => void
  onResume: () => void
  onResumeRaw: () => void
  /** Tries the refused deletion of the index again. */
  onRetryDelete?: () => void
  onRetryMemberRemoval: (fileId: string) => void
  /** Shares the index; absent where it is not on a server or not the
   * person's own. */
  onShare?: () => void
  /** Uploads new files into the index, from the choice of files. */
  onUpload?: () => void
  /** A request to continue waits for the server's answer. */
  recoveryPending: 'raw' | 'resume' | null
  /** How many sections the files taken in come to, as an estimate. */
  sections: number
  /** The index is built on a server; otherwise as a demonstration. */
  serverBacked: boolean
  /** What the server does besides embedding, by its names. */
  serverFeatureLabels: string[] | null
  /** The id the sheet is named by. */
  titleId: string
  /** Why this deployment builds no index (`operator_disabled`,
   * `store_unreachable`); `null` where it does. */
  unavailableReason: string | null
}

type Words = TranslationDictionary

/** A list shows this many files until a person asks for all of them; a
 * longer list has a search of its own. */
export const LIST_FIRST = 8

/** The name takes what the state leaves: the state is as wide as its longest
 * word, up to a width that still leaves the name room in a narrow sheet. */
const MEMBER_COLUMNS = {
  narrow: 'minmax(0, 1fr) fit-content(13rem)',
  roomy: 'minmax(0, 1fr) fit-content(13rem)',
  wide: 'minmax(0, 1fr) fit-content(13rem)',
}

/** The word and the tone of how a file stands in the index. */
function memberWords(condition: MemberCondition, t: Words): { tone?: 'attention' | 'done' | 'running'; words: string } {
  const m = t.resources.memberState
  const v = t.vectorIndex
  switch (condition.kind) {
    case 'in':
      return { tone: 'done', words: m.in }
    case 'waiting':
      return { words: m.waiting }
    case 'no-text':
      return { tone: 'attention', words: m.noText }
    case 'running':
      return { tone: 'running', words: m.running }
    case 'queued':
      return { words: m.queued }
    case 'paused':
      return { tone: 'attention', words: condition.validation ? m.pausedCheck : m.paused }
    case 'reconciling':
      return { tone: 'running', words: m.reconciling }
    case 'detaching':
      return { tone: 'running', words: m.detaching }
    case 'remove-failed':
      return { tone: 'attention', words: m.removeFailed }
    case 'remove-blocked':
      return { tone: 'attention', words: m.removeBlocked }
    case 'working': {
      const counted = condition.batch > 0 && condition.batches > 0
      const words = condition.phase === 'cancelling'
        ? v.memberCancelling
        : condition.phase === 'context'
          ? counted ? v.memberContextBatch(condition.batch, condition.batches) : v.memberContext
          : condition.phase === 'embedding'
            ? counted ? v.memberEmbeddingBatch(condition.batch, condition.batches) : v.memberEmbedding
            : condition.phase === 'embedding-wait'
              ? v.memberEmbeddingWait
              : condition.phase === 'checking'
                ? v.memberValidating
                : condition.phase === 'publishing' ? v.memberPublishing : v.memberPreparing
      return { tone: 'running', words }
    }
  }
}

/** What the state of a file in the index means, in a sentence for its open
 * row; `null` where the word says it all. */
function memberMeaning(condition: MemberCondition, t: Words): string | null {
  const m = t.resources.memberMeaning
  const v = t.vectorIndex
  switch (condition.kind) {
    case 'in':
      return condition.withoutContext > 0
        ? countLabel(condition.withoutContext, m.withoutContextOne, m.withoutContext)
        : null
    case 'waiting':
      return m.waiting
    case 'no-text':
      return m.noText
    case 'queued':
      return condition.position === null ? m.queued : fill(m.queuedAt, { position: String(condition.position) })
    case 'detaching':
      return t.fileLibrary.deletionSearchDetached
    case 'remove-failed':
      return condition.error ?? t.common.deleteFailed
    case 'remove-blocked':
      return condition.error ?? v.removalBlockedHint
    case 'working':
      return condition.phase === 'cancelling'
        ? v.memberCancellingTooltip
        : condition.phase === 'embedding-wait' ? v.memberEmbeddingWaitTooltip : null
    case 'paused':
    case 'reconciling':
    case 'running':
      return null
  }
}

/**
 * A file of the index as a row: its name with its handle, and how it stands
 * in the index. The row opens in place and shows where the file lies, how
 * large it is, what its state means, and what there is to do with it.
 */
export function IndexMemberRow({
  detailId,
  entry: { asset, condition, place },
  indexing,
  onIndex,
  onRemove,
  onRetryRemoval,
  onToggle,
  open,
}: {
  detailId: string
  entry: IndexMemberEntry
  /** A build runs on the index. */
  indexing: boolean
  /** Takes the file in by itself; absent where the index cannot. */
  onIndex?: (fileId: string) => void
  onRemove: (fileId: string) => void
  onRetryRemoval: (fileId: string) => void
  onToggle: () => void
  open: boolean
}) {
  const { locale, t } = useLocale()
  const r = t.resources
  const s = r.indexSheet
  const said = memberWords(condition, t)
  const meaning = memberMeaning(condition, t)
  const leaving = condition.kind === 'detaching' || condition.kind === 'reconciling'
  const stuck = condition.kind === 'remove-failed' || condition.kind === 'remove-blocked'
  return (
    <>
      <DataListRow data-index-file={asset.id} open={open}>
        <DataListName
          aria-controls={open ? detailId : undefined}
          aria-expanded={open}
          leading={<IconTile icon={typeMeta(asset).Icon} size="sm" tone="quiet" />}
          onClick={onToggle}
          title={asset.fileName}
        />
        <DataListCell className="justify-between">
          <State className="min-w-0" data-member-state={condition.kind} tone={said.tone}>
            <span className="truncate">
              {said.words}
              {/* Sections the content filter left without context count
                  on the row; the open row says what that means. */}
              {condition.kind === 'in' && condition.withoutContext > 0 ? (
                <span data-member-without-context>
                  {' · '}
                  {fill(t.vectorIndex.contextOmitted, { count: condition.withoutContext.toLocaleString(intlLocale(locale)) })}
                </span>
              ) : null}
            </span>
          </State>
          <DataListChevron />
        </DataListCell>
      </DataListRow>
      {open ? (
        <DataListDetail data-index-file-detail={asset.id} id={detailId}>
          <div className="flex flex-wrap gap-x-6 gap-y-1.5">
            <DataListFact label={r.columnPlace}>{place}</DataListFact>
            <DataListFact label={r.columnSize}>{formatBytes(asset.sizeBytes, locale)}</DataListFact>
            {condition.kind === 'in' ? (
              <DataListFact label={s.sections}>
                {fill(s.about, { amount: chunkEstimate(asset).toLocaleString(intlLocale(locale)) })}
              </DataListFact>
            ) : null}
          </div>
          {meaning ? (
            <p className="mt-2 t-meta text-muted-foreground [overflow-wrap:anywhere]" data-member-meaning>{meaning}</p>
          ) : null}
          {leaving ? null : (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              {condition.kind === 'waiting' && !indexing && onIndex ? (
                <Button data-member-index onClick={() => onIndex(asset.id)} size="sm" type="button" variant="outline">
                  {s.takeIn}
                </Button>
              ) : null}
              {stuck ? (
                <Button data-member-retry onClick={() => onRetryRemoval(asset.id)} size="sm" type="button" variant="outline">
                  {s.retryRemove}
                </Button>
              ) : (
                // While a build runs a file stays: its document on the
                // server is not known yet.
                <Button
                  data-member-remove
                  disabled={indexing}
                  onClick={() => onRemove(asset.id)}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  {s.remove}
                </Button>
              )}
            </div>
          )}
        </DataListDetail>
      ) : null}
    </>
  )
}

/** A part of the sheet under its quiet name. */
export function Part({ action, children, name, title }: { action?: ReactNode; children: ReactNode; name: string; title: string }) {
  return (
    <section className="flex min-w-0 flex-col gap-2" data-index-part={name}>
      <div className="flex min-h-control-sm items-center justify-between gap-3">
        <h3 className="t-label text-muted-foreground">{title}</h3>
        {action}
      </div>
      {children}
    </section>
  )
}

/**
 * The choice of files to add to an index or a collection, in the place of
 * what the sheet says about it: the library without the files it holds, and
 * in the foot the way out and the one thing to do with what is chosen.
 */
export function AddFiles({
  choice,
  indexId,
  notice,
  onAdd,
  onCancel,
  onUpload,
  allInText,
  pending = false,
  taken,
  takenText,
}: {
  /** What the choice says where every file is in already; absent, it
   * speaks of the index. */
  allInText?: string
  choice: IndexSheetProps['choice']
  indexId: string
  /** What a person should know before adding, above the choice. */
  notice?: ReactNode
  onAdd: (fileIds: string[]) => void
  onCancel: () => void
  onUpload?: () => void
  /** What was chosen is on its way: nothing can be added a second time. */
  pending?: boolean
  taken: ReadonlySet<string>
  /** What the choice says where a search finds only files that are in
   * already; absent, it speaks of the index. */
  takenText?: (count: number) => string
}) {
  const { t } = useLocale()
  const r = t.resources
  const s = r.indexSheet
  const [chosen, setChosen] = useState<Set<string>>(() => new Set())
  // A file that got into the index while it was chosen is not added again.
  const picked = choice.files.filter((file) => chosen.has(file.id) && !taken.has(file.id)).map((file) => file.id)
  return (
    <>
      <SheetBody className="flex flex-col gap-2" data-index-adding data-index-sheet={indexId}>
        <h3 className="flex min-h-control-sm items-center t-label text-muted-foreground">{s.addFiles}</h3>
        {notice}
        <FileChoice
          chosen={chosen}
          emptyText={choice.files.length === 0 ? s.addEmpty : allInText ?? s.addAllIn}
          files={choice.files}
          groups={choice.groups}
          onChange={setChosen}
          onUpload={onUpload}
          sections={choice.sections}
          taken={taken}
          takenText={takenText ?? ((count) => countLabel(count, s.addTakenOne, s.addTaken))}
        />
      </SheetBody>
      <SheetFoot>
        <span className="ml-auto flex shrink-0 items-center gap-2">
          <Button data-index-add-cancel onClick={onCancel} type="button" variant="ghost">{t.common.cancel}</Button>
          <Button data-index-add-confirm disabled={picked.length === 0 || pending} onClick={() => onAdd(picked)} type="button">
            {picked.length === 0 ? s.addNone : countLabel(picked.length, s.addOne, s.add)}
          </Button>
        </span>
      </SheetFoot>
    </>
  )
}

/**
 * What the sheet of an index shows: how the index stands and what there is
 * to do about it, the files it holds with how each of them stands, how it is
 * built, and its last builds. The foot carries its state and the one thing
 * to do next; the menu at the head's end renames, shares and deletes it.
 * While a person chooses files to add, the choice stands in the place of
 * all that, below the same head.
 */
export function IndexSheet({
  actionError,
  adding,
  choice,
  condition,
  contextualRetrievalEnabled,
  deleting,
  embedModels,
  embeddingQuota,
  index,
  live,
  members,
  onAdd,
  onAddFiles,
  onCancel,
  onCancelAdd,
  onClose,
  onDelete,
  onIndexMember,
  onModel,
  onOpenServerCollection,
  onReindex,
  onRemoveMember,
  onRename,
  onResume,
  onResumeRaw,
  onRetryDelete,
  onRetryMemberRemoval,
  onShare,
  onUpload,
  recoveryPending,
  sections,
  serverBacked,
  serverFeatureLabels,
  titleId,
  unavailableReason,
}: IndexSheetProps) {
  const { locale, t } = useLocale()
  const r = t.resources
  const s = r.indexSheet
  const v = t.vectorIndex
  const detailId = useId()
  const moreRef = useRef<HTMLButtonElement>(null)
  const nameRef = useRef<HTMLInputElement>(null)
  const [openId, setOpenId] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [all, setAll] = useState(false)
  const [asking, setAsking] = useState<'delete' | 'rename' | null>(null)
  const [name, setName] = useState(index.title)

  const indexing = index.status === 'indexing'
  const paused = condition.kind === 'paused'
  const building = condition.kind === 'building' ? condition : null
  const recovering = recoveryPending !== null
  const readOnly = unavailableReason !== null
  const busy = indexing || deleting || index.status === 'deleting'
  // A build takes embeddings in, so a used-up quota blocks it on a server.
  const quotaBlocked = serverBacked && (embeddingQuota?.exhausted ?? false)
  const waitingCount = members.filter((member) => member.condition.kind === 'waiting').length
  // A paused first build can wait on several files; one word continues all
  // of them.
  const pausedDocuments = live?.source === 'build'
    ? Object.values(live.memberProgress ?? {}).filter((progress) => (
        progress.status === 'paused_dependency' || progress.status === 'paused_validation'
      )).length
    : 0
  const { tone, words } = indexConditionWords(condition, r)
  // What the state means, in a sentence that stands by itself: the state's
  // own word stands in the foot.
  const says = condition.kind === 'missing'
    ? countLabel(condition.count, s.saysMissingOne, s.saysMissing)
    : condition.kind === 'unbuilt'
      ? s.saysUnbuilt
      : condition.kind === 'stale'
        ? s.saysStale
        : condition.kind === 'empty' ? s.saysEmpty : null
  const currentModel = embedModels.find((model) => model.id === index.model)
  const history = index.history ?? []
  const quotaReset = embeddingQuota && embeddingQuota.resetAt > 0
    ? new Date(embeddingQuota.resetAt * 1000).toLocaleDateString(intlLocale(locale), { day: 'numeric', month: 'long', timeZone: 'UTC' })
    : ''

  // The list begins with the files a person may have to look at. A long
  // list shows its beginning until a person asks for all of it; a search
  // looks through all of it.
  const ordered = unsettledFirst(members)
  const wanted = query.trim().toLocaleLowerCase(locale)
  const shown = wanted !== ''
    ? ordered.filter((member) => `${member.asset.fileName} ${member.asset.label}`.toLocaleLowerCase(locale).includes(wanted))
    : all ? ordered : ordered.slice(0, LIST_FIRST)
  const hasStatus = says !== null || building !== null || paused || condition.kind === 'failed'
    || actionError !== null || quotaBlocked || readOnly

  // The one thing to do next: continue a paused build, try a failed one
  // again, or bring the index up to date. A running build can only be
  // cancelled; the foot offers that in its place. Where nothing is to be
  // done, a press builds everything anew: the button says so and stays quiet.
  const atRest = footAtRest(condition.kind)
  const mainLabel = recoveryPending === 'resume'
    ? v.resumeRequesting
    : paused && pausedDocuments > 1
      ? fill(v.resumeAllIndexing, { count: String(pausedDocuments) })
      : paused
        ? v.resumeIndexing
        : condition.kind === 'failed'
          ? t.common.retry
          : waitingCount > 0
            ? countLabel(waitingCount, s.updateFilesOne, s.updateFiles)
            : atRest ? s.rebuild : v.reindex
  const mainDisabled = readOnly || recovering || deleting || index.status === 'deleting' || (quotaBlocked && !paused)

  const resultWords = (result: VectorIndexRunResult) => (
    result === 'error' ? s.historyFailed : result === 'cancelled' ? t.status.cancelled : s.historyDone
  )

  return (
    <>
      <SheetHead backLabel={t.common.back} closeLabel={t.common.close} onClose={onClose}>
        <IconTile icon={Layers} size="sm" tone="quiet" />
        <SheetTitle className="ml-1" id={titleId}>{index.title}</SheetTitle>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button
              aria-label={fill(s.more, { name: index.title })}
              data-index-more
              ref={moreRef}
              size="icon"
              type="button"
              variant="ghost"
            >
              <MoreHorizontal />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            <DropdownMenuItem
              onSelect={() => {
                setName(index.title)
                setAsking('rename')
              }}
            >
              <PencilLine aria-hidden className="text-muted-foreground" />
              {r.rename}
            </DropdownMenuItem>
            {onShare ? (
              <DropdownMenuItem disabled={busy} onSelect={onShare}>
                <Users aria-hidden className="text-muted-foreground" />
                {t.sharing.share}
              </DropdownMenuItem>
            ) : null}
            {onOpenServerCollection ? (
              <DropdownMenuItem onSelect={onOpenServerCollection}>
                <Database aria-hidden className="text-muted-foreground" />
                {s.openCollection}
              </DropdownMenuItem>
            ) : null}
            <DropdownMenuSeparator />
            <DropdownMenuItem
              className="text-destructive focus:text-destructive"
              disabled={busy}
              onSelect={() => setAsking('delete')}
            >
              <Trash2 aria-hidden />
              {s.deleteIndex}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </SheetHead>

      {adding ? (
        <AddFiles
          choice={choice}
          indexId={index.id}
          onAdd={onAdd}
          onCancel={onCancelAdd}
          onUpload={onUpload}
          taken={new Set(members.map((member) => member.asset.id))}
        />
      ) : (
      <>
      <SheetBody className="flex flex-col gap-5" data-index-sheet={index.id}>
        {/* What the state of the index has to say, where a person begins to
            read; an index that is up to date says nothing here. */}
        {hasStatus ? (
        <section className="flex min-w-0 flex-col gap-2" data-index-part="status">
          {says ? <p className="t-list-regular text-foreground" data-index-says>{says}</p> : null}

          {building ? (
            <>
              <BuildLine condition={building} r={r} />
              <div className="flex min-w-0 items-baseline gap-3 t-meta text-muted-foreground">
                {/* The file the build works on says that it is at work, even
                    while its share stands still for minutes. */}
                <p className="min-w-0 flex-1 truncate" data-index-current>{live?.currentDocumentTitle ?? ''}</p>
                <span className="shrink-0 tabular-nums" data-index-progress>{buildNote(building, r)}</span>
              </div>
              {live?.source === 'build' ? (
                <p className="t-meta text-muted-foreground" data-index-duration>
                  {contextualRetrievalEnabled === true
                    ? v.buildDurationHintContextual
                    : contextualRetrievalEnabled === false ? v.buildDurationHintRaw : v.buildDurationHint}
                </p>
              ) : null}
            </>
          ) : null}

          {paused && live ? (
            <PausedBand
              job={live}
              onCancel={onCancel}
              onResumeRaw={onResumeRaw}
              pausedDocuments={pausedDocuments}
              recoveryPending={recoveryPending}
            />
          ) : null}

          {condition.kind === 'failed' ? (
            <SheetBand data-index-notice="failed">
              <p>{index.lastError || s.failed}</p>
            </SheetBand>
          ) : null}
          {actionError ? (
            <SheetBand
              actions={onRetryDelete ? (
                <Button data-index-retry-delete onClick={onRetryDelete} size="sm" type="button" variant="outline">{t.common.retry}</Button>
              ) : undefined}
              data-index-notice="action"
            >
              <p>{actionError}</p>
            </SheetBand>
          ) : null}
          {quotaBlocked ? (
            <SheetBand data-index-notice="quota"><p>{v.embeddingQuotaBanner(quotaReset)}</p></SheetBand>
          ) : null}
          {unavailableReason !== null ? (
            <SheetBand data-index-notice="read-only" title={knowledgeUnavailableLabel(unavailableReason, t)}>
              <p>{knowledgeUnavailableSays(unavailableReason, t)}</p>
            </SheetBand>
          ) : null}
        </section>
        ) : null}

        <Part
          action={(
            <Button data-index-add disabled={readOnly} onClick={onAddFiles} size="sm" type="button" variant="outline">
              <Plus />
              {s.addFiles}
            </Button>
          )}
          name="files"
          title={`${s.contains} · ${members.length.toLocaleString(intlLocale(locale))}`}
        >
          {members.length > LIST_FIRST ? (
            <SearchField
              bordered
              clearLabel={t.common.clearSearch}
              label={s.searchFiles}
              onChange={setQuery}
              placeholder={s.searchFiles}
              value={query}
            />
          ) : null}
          {members.length === 0 ? null : shown.length === 0 ? (
            <p className="t-meta text-muted-foreground" data-index-files-none>{r.fileChoice.none}</p>
          ) : (
            <DataList columns={MEMBER_COLUMNS} data-index-files label={s.files}>
              <DataListHead>
                <DataListColumn>{s.columnFile}</DataListColumn>
                <DataListColumn>{s.columnState}</DataListColumn>
              </DataListHead>
              <DataListBody>
                {shown.map((entry) => (
                  <IndexMemberRow
                    detailId={`${detailId}-${entry.asset.id}`}
                    entry={entry}
                    indexing={indexing}
                    key={entry.asset.id}
                    onIndex={readOnly ? undefined : onIndexMember}
                    onRemove={onRemoveMember}
                    onRetryRemoval={onRetryMemberRemoval}
                    onToggle={() => setOpenId(openId === entry.asset.id ? null : entry.asset.id)}
                    open={openId === entry.asset.id}
                  />
                ))}
              </DataListBody>
            </DataList>
          )}
          {wanted === '' && members.length > LIST_FIRST ? (
            <Button
              aria-expanded={all}
              className="self-start"
              data-index-all
              onClick={() => setAll(!all)}
              size="sm"
              type="button"
              variant="ghost"
            >
              {all ? s.showFewer : fill(s.showAll, { amount: members.length.toLocaleString(intlLocale(locale)) })}
            </Button>
          ) : null}
        </Part>

        <Part name="method" title={s.method}>
          <dl className="inqtrix-facts">
            <dt className="t-meta">{s.model}</dt>
            <dd className="min-w-0">
              <Select onValueChange={(model) => onModel(model as EmbedModelId)} value={index.model}>
                <SelectTrigger
                  aria-label={s.model}
                  className="max-w-full"
                  data-index-model
                  density="table"
                  disabled={busy || readOnly || Boolean(index.serverCollectionId)}
                >
                  <SelectValue>{currentModel?.label ?? index.model}</SelectValue>
                </SelectTrigger>
                <SelectContent>
                  {embedModels.map((model) => (
                    <SelectItem key={model.id} value={model.id}>{model.label}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              {index.serverCollectionId ? (
                <p className="mt-1 t-meta text-muted-foreground" data-index-model-fixed>{s.modelFixed}</p>
              ) : null}
            </dd>
            <dt className="t-meta">{v.dimensions}</dt>
            <dd className="t-list-regular tabular-nums" data-fact="dimensions">{index.dims.toLocaleString(intlLocale(locale))}</dd>
            <dt className="t-meta">{s.sections}</dt>
            {/* The number counts what is taken in; before the first file is,
                there is nothing to estimate. */}
            <dd className="t-list-regular tabular-nums" data-fact="sections">
              {sections > 0 ? (
                <>
                  {fill(s.about, { amount: sections.toLocaleString(intlLocale(locale)) })}
                  <span className="block t-meta text-muted-foreground">{s.sectionsEstimate}</span>
                </>
              ) : s.sectionsNone}
            </dd>
            <dt className="t-meta">{s.built}</dt>
            <dd className="t-list-regular" data-fact="built">
              {serverBacked
                ? s.builtServer
                : unavailableReason !== null ? knowledgeUnavailableLabel(unavailableReason, t) : s.builtDemo}
              {serverBacked && serverFeatureLabels && serverFeatureLabels.length > 0 ? (
                <span className="block t-meta text-muted-foreground" data-index-server-does>
                  {fill(s.serverDoes, { names: serverFeatureLabels.join(', ') })}
                </span>
              ) : null}
            </dd>
          </dl>
        </Part>

        {history.length > 0 ? (
          <Part name="history" title={s.history}>
            {/* When a build began, how long it ran, and how it ended, each in
                a column of its own. */}
            <ul className="grid grid-cols-[auto_auto_minmax(0,1fr)] items-baseline gap-x-4 gap-y-1.5" data-index-history>
              {history.map((entry, position) => (
                <li className="contents" key={`${entry.finishedAt}-${position}`}>
                  <span className="t-list-regular tabular-nums text-foreground">{formatAddedAt(entry.startedAt, locale)}</span>
                  <span className="t-meta tabular-nums text-muted-foreground">
                    {fill(s.historyRan, { duration: formatDurationMsShort(entry.durationMs) })}
                  </span>
                  <State
                    className="justify-self-end"
                    data-history-result={entry.result}
                    tone={entry.result === 'ok' ? 'done' : entry.result === 'error' ? 'attention' : undefined}
                  >
                    {resultWords(entry.result)}
                  </State>
                </li>
              ))}
            </ul>
          </Part>
        ) : null}
      </SheetBody>

      <SheetFoot>
        <State className="min-w-0" data-index-status={condition.kind} tone={tone}>
          <span className="truncate">{deleting ? t.common.deleting : words}</span>
        </State>
        {building ? (
          <Button
            className="ml-auto shrink-0"
            data-index-cancel
            disabled={recovering}
            onClick={onCancel}
            type="button"
            variant="outline"
          >
            {s.cancelBuild}
          </Button>
        ) : (
          <Button
            className="ml-auto shrink-0"
            data-index-main={atRest ? 'quiet' : 'next'}
            disabled={mainDisabled}
            onClick={paused ? onResume : onReindex}
            type="button"
            variant={atRest ? 'outline' : 'default'}
          >
            {mainLabel}
          </Button>
        )}
      </SheetFoot>
      </>
      )}

      {asking === 'rename' ? (
        <Dialog
          closeLabel={t.common.close}
          footer={(
            <>
              <Button onClick={() => setAsking(null)} type="button" variant="ghost">{t.common.cancel}</Button>
              <Button
                data-index-rename-submit
                disabled={name.trim() === ''}
                onClick={() => {
                  onRename(name.trim())
                  setAsking(null)
                }}
                type="button"
              >
                {t.common.save}
              </Button>
            </>
          )}
          initialFocusRef={nameRef}
          onClose={() => setAsking(null)}
          open
          returnFocusTarget={moreRef.current}
          title={s.renameTitle}
        >
          <form
            onSubmit={(event) => {
              event.preventDefault()
              if (name.trim() === '') return
              onRename(name.trim())
              setAsking(null)
            }}
          >
            <Input aria-label={r.nameField} onChange={(event) => setName(event.target.value)} ref={nameRef} value={name} />
          </form>
        </Dialog>
      ) : null}
      {asking === 'delete' ? (
        <Dialog
          closeLabel={t.common.close}
          description={v.removeHint}
          footer={(
            <>
              <Button onClick={() => setAsking(null)} type="button" variant="ghost">{t.common.cancel}</Button>
              <Button
                data-index-delete-confirm
                onClick={() => {
                  onDelete()
                  setAsking(null)
                }}
                type="button"
                variant="destructive"
              >
                {t.common.delete}
              </Button>
            </>
          )}
          onClose={() => setAsking(null)}
          open
          returnFocusTarget={moreRef.current}
          title={fill(s.deleteTitle, { name: index.title })}
        />
      ) : null}
    </>
  )
}
