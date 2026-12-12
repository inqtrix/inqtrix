import { useId, useRef, useState } from 'react'

import type { ServerDeletionOperation } from '@/api/inqtrixClient'
import { carriedErrorText } from '@/api/requestErrorText'
import { Database, FileText, MoreHorizontal, Plus, Trash2, Users } from '@/components/icons'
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
import { SearchField } from '@/components/ui/search-field'
import { SheetBand, SheetBody, SheetFoot, SheetHead, SheetTitle } from '@/components/ui/sheet'
import { Skeleton } from '@/components/ui/skeleton'
import type { KnowledgeCollectionInfo, KnowledgeDocumentInfo } from '@/features/researchRuns/types'
import { State } from '@/components/ui/state'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { contextOmittedChunks } from './contextOmitted'
import type { FileChoiceProps } from './FileChoice'
import { BuildLine, buildNote, collectionAccessWords, indexConditionWords } from './indexParts'
import { AddFiles, LIST_FIRST, Part } from './IndexSheet'
import { PausedBand } from './PausedBand'
import { collectionCondition, footAtRest } from './resourcesModel'
import { useServerCollection, type ServerCollectionOptions, type ServerCollectionView } from './useServerCollection'
import { intlLocale } from '@/lib/time'
import { fill } from '@/i18n/fill'

export type CollectionSheetProps = {
  /** Why deletions cannot be followed right now, where that is so. */
  actionError: string | null
  /** The library the files to add are chosen from. */
  choice: Pick<FileChoiceProps, 'files' | 'groups' | 'sections'>
  collection: KnowledgeCollectionInfo
  /** How the model is called where a person chooses one; the server's own
   * name of it stands where the app knows none. */
  modelLabel?: string
  onClose: () => void
  /** Shares the collection; absent where it is not the person's own. */
  onShare?: () => void
  /** A request to continue waits for the server's answer. */
  recoveryPending: 'raw' | 'resume' | null
  /** The id the sheet is named by. */
  titleId: string
  /** What the collection holds and what can be done with it. */
  view: ServerCollectionView
}

/** The name takes what the state leaves, as in the sheet of an index. */
const DOCUMENT_COLUMNS = {
  narrow: 'minmax(0, 1fr) fit-content(13rem)',
  roomy: 'minmax(0, 1fr) fit-content(13rem)',
  wide: 'minmax(0, 1fr) fit-content(13rem)',
}

/** A deletion that runs: the document or the collection is on its way out. */
const runs = (deletion: ServerDeletionOperation | undefined) => deletion?.status === 'queued' || deletion?.status === 'running'

/**
 * A document of the collection as a row: its name, and how it stands in the
 * collection. The row opens in place and shows how many sections it comes
 * to, what its state means, and, for a person who may change the collection,
 * the way to take it out.
 */
export function CollectionDocumentRow({
  deletion,
  detailId,
  document,
  editable,
  locked,
  onRemove,
  onRetryRemoval,
  onToggle,
  open,
}: {
  /** The deletion of the document that runs or has failed, if any. */
  deletion: ServerDeletionOperation | undefined
  detailId: string
  document: KnowledgeDocumentInfo
  editable: boolean
  /** Nothing can be taken out right now: a change is on its way. */
  locked: boolean
  onRemove: () => void
  onRetryRemoval: () => void
  onToggle: () => void
  open: boolean
}) {
  const { locale, t } = useLocale()
  const r = t.resources
  const c = r.collectionSheet
  const s = r.indexSheet
  const leaving = runs(deletion)
  const stuck = deletion?.status === 'delete_failed'
  const withoutContext = leaving || stuck ? 0 : contextOmittedChunks(document.metadata)
  const said = leaving
    ? { kind: 'detaching', tone: 'running' as const, words: r.memberState.detaching }
    : stuck
      ? { kind: 'remove-failed', tone: 'attention' as const, words: r.memberState.removeFailed }
      : { kind: 'in', tone: 'done' as const, words: r.memberState.in }
  // What the state means, in a sentence; nothing where the word says it all.
  const meaning = leaving
    ? (deletion?.completed_items ?? 0) > 0 ? c.leavingDetached : null
    : stuck
      ? carriedErrorText(deletion?.error, t.common.deleteFailed) ?? t.common.deleteFailed
      : withoutContext > 0
        ? countLabel(withoutContext, r.memberMeaning.withoutContextOne, r.memberMeaning.withoutContext)
        : null
  return (
    <>
      <DataListRow data-collection-document={document.id} muted={leaving} open={open}>
        <DataListName
          aria-controls={open ? detailId : undefined}
          aria-expanded={open}
          leading={<IconTile icon={FileText} size="sm" tone="quiet" />}
          onClick={onToggle}
          title={document.title}
        />
        <DataListCell className="justify-between">
          <State className="min-w-0" data-member-state={said.kind} tone={said.tone}>
            <span className="truncate">
              {said.words}
              {withoutContext > 0 ? (
                <span data-member-without-context>
                  {' · '}
                  {fill(t.vectorIndex.contextOmitted, { count: withoutContext.toLocaleString(intlLocale(locale)) })}
                </span>
              ) : null}
            </span>
          </State>
          <DataListChevron />
        </DataListCell>
      </DataListRow>
      {open ? (
        <DataListDetail data-collection-document-detail={document.id} id={detailId}>
          <div className="flex flex-wrap gap-x-6 gap-y-1.5">
            <DataListFact label={s.sections}>{document.chunk_count.toLocaleString(intlLocale(locale))}</DataListFact>
          </div>
          {meaning ? (
            <p className="mt-2 t-meta text-muted-foreground [overflow-wrap:anywhere]" data-member-meaning>{meaning}</p>
          ) : null}
          {editable && !leaving ? (
            <div className="mt-2 flex flex-wrap items-center gap-2">
              {stuck ? (
                <Button data-member-retry onClick={onRetryRemoval} size="sm" type="button" variant="outline">
                  {s.retryRemove}
                </Button>
              ) : (
                <Button data-member-remove disabled={locked} onClick={onRemove} size="sm" type="button" variant="outline">
                  {c.removeDocument}
                </Button>
              )}
            </div>
          ) : null}
        </DataListDetail>
      ) : null}
    </>
  )
}

/**
 * What the sheet of a collection on the server shows, in the form of the
 * sheet of an index: how the collection stands and what there is to do about
 * it, the documents it holds with how each of them stands, and how it is
 * built and whose it is. The foot carries its state and the one thing to do
 * next; the menu at the head's end shares and deletes a collection of one's
 * own. While a person chooses files to add, the choice stands in the place
 * of all that, below the same head.
 */
export function CollectionSheet({
  actionError,
  choice,
  collection,
  modelLabel,
  onClose,
  onShare,
  recoveryPending,
  titleId,
  view,
}: CollectionSheetProps) {
  const { locale, t } = useLocale()
  const r = t.resources
  const s = r.indexSheet
  const c = r.collectionSheet
  const v = t.vectorIndex
  const detailId = useId()
  const moreRef = useRef<HTMLButtonElement>(null)
  const [openId, setOpenId] = useState<string | null>(null)
  const [query, setQuery] = useState('')
  const [all, setAll] = useState(false)
  const [asking, setAsking] = useState<{ kind: 'delete' } | { document: KnowledgeDocumentInfo; kind: 'remove' } | null>(null)

  const { activeJob, documents } = view
  const condition = collectionCondition({
    failed: view.jobError !== null,
    job: activeJob,
    leaveFailed: view.collectionDeleteFailed,
    leaving: view.collectionDeleting,
  })
  const building = condition.kind === 'building' ? condition : null
  const paused = condition.kind === 'paused'
  // Where nothing is to be done, a press builds the collection anew: the
  // button says so and stays quiet.
  const atRest = footAtRest(condition.kind)
  const cancelling = activeJob?.status === 'cancelling'
  const recovering = recoveryPending !== null
  const loading = view.loadPhase === 'pending'
  const unread = view.loadPhase === 'error'
  // Whose the collection is: what its foot says while it rests.
  const access = collectionAccessWords(collection.access, r)
  const said = condition.kind === 'rest' ? { tone: undefined, words: access } : indexConditionWords(condition, r)
  // What the state means, in a sentence that stands by itself.
  const says = condition.kind === 'leaving'
    ? (view.collectionDeletion?.completed_items ?? 0) > 0 ? c.saysLeavingDetached : c.saysLeaving
    : cancelling
      ? c.saysCancelling
      : condition.kind === 'rest' && !loading && !unread && documents.length === 0 ? c.saysEmpty : null
  const failedDeletion = condition.kind === 'leave-failed' ? view.collectionDeletion : undefined
  const hasStatus = says !== null || building !== null || paused || condition.kind === 'leave-failed'
    || view.jobError !== null || view.error !== null || actionError !== null

  // The list begins with the documents a person may have to look at: those
  // on their way out and those whose removal failed. A long list shows its
  // beginning until a person asks for all of it; a search looks through all.
  const ordered = [
    ...documents.filter((document) => view.documentDeletions.has(document.id)),
    ...documents.filter((document) => !view.documentDeletions.has(document.id)),
  ]
  const wanted = query.trim().toLocaleLowerCase(locale)
  const shown = wanted !== ''
    ? ordered.filter((document) => document.title.toLocaleLowerCase(locale).includes(wanted))
    : all ? ordered : ordered.slice(0, LIST_FIRST)
  const locked = view.mutating || view.collectionDeleting

  return (
    <>
      <SheetHead backLabel={t.common.back} closeLabel={t.common.close} onClose={onClose}>
        <IconTile icon={Database} size="sm" tone="quiet" />
        <SheetTitle className="ml-1" id={titleId}>{collection.name}</SheetTitle>
        {view.owner ? (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button
                aria-label={fill(c.more, { name: collection.name })}
                data-collection-more
                ref={moreRef}
                size="icon"
                type="button"
                variant="ghost"
              >
                <MoreHorizontal />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              {onShare ? (
                <>
                  <DropdownMenuItem disabled={view.collectionDeleting} onSelect={onShare}>
                    <Users aria-hidden className="text-muted-foreground" />
                    {t.sharing.share}
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                </>
              ) : null}
              <DropdownMenuItem
                className="text-destructive focus:text-destructive"
                disabled={locked || view.collectionDeleteFailed}
                onSelect={() => setAsking({ kind: 'delete' })}
              >
                <Trash2 aria-hidden />
                {c.deleteCollection}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        ) : null}
      </SheetHead>

      {view.adding ? (
        <AddFiles
          allInText={c.addAllIn}
          choice={choice}
          indexId={collection.id}
          notice={view.owner ? undefined : <SheetBand data-collection-notice="adding"><p>{c.addNotice}</p></SheetBand>}
          onAdd={(fileIds) => void view.addAssets(fileIds)}
          onCancel={() => view.setAdding(false)}
          pending={view.mutating}
          taken={view.memberIds}
          takenText={(count) => countLabel(count, c.addTakenOne, c.addTaken)}
        />
      ) : (
        <>
          <SheetBody className="flex flex-col gap-5" data-collection-sheet={collection.id}>
            {hasStatus ? (
              <section className="flex min-w-0 flex-col gap-2" data-index-part="status">
                {says ? <p className="t-list-regular text-foreground" data-index-says>{says}</p> : null}

                {building && !cancelling ? (
                  <>
                    <BuildLine condition={building} r={r} />
                    <div className="flex min-w-0 items-baseline gap-3 t-meta text-muted-foreground">
                      <p className="min-w-0 flex-1 truncate" data-index-current>{activeJob?.currentDocumentTitle ?? ''}</p>
                      <span className="shrink-0 tabular-nums" data-index-progress>{buildNote(building, r)}</span>
                    </div>
                  </>
                ) : null}

                {paused && activeJob ? (
                  <PausedBand
                    job={activeJob}
                    onCancel={() => void view.cancelReindex()}
                    onResumeRaw={() => void view.resumeRawReindex()}
                    recoveryPending={recoveryPending}
                  />
                ) : null}

                {condition.kind === 'leave-failed' ? (
                  <SheetBand
                    actions={view.owner && failedDeletion ? (
                      <Button
                        data-collection-retry-delete
                        onClick={() => void view.retryDeletion(failedDeletion.operation_id)}
                        size="sm"
                        type="button"
                        variant="outline"
                      >
                        {t.common.retry}
                      </Button>
                    ) : undefined}
                    data-index-notice="leave-failed"
                  >
                    <p>{carriedErrorText(failedDeletion?.error, c.leaveFailed) ?? c.leaveFailed}</p>
                  </SheetBand>
                ) : null}
                {view.jobError ? (
                  <SheetBand data-index-notice="failed"><p>{view.jobError}</p></SheetBand>
                ) : null}
                {view.error ? (
                  <SheetBand data-index-notice={unread ? 'unread' : 'action'} title={unread ? c.notRead : undefined}>
                    <p>{view.error}</p>
                  </SheetBand>
                ) : null}
                {actionError ? (
                  <SheetBand data-index-notice="deletions"><p>{actionError}</p></SheetBand>
                ) : null}
              </section>
            ) : null}

            <Part
              action={view.editable ? (
                <Button
                  data-index-add
                  disabled={locked || activeJob !== null}
                  onClick={() => view.setAdding(true)}
                  size="sm"
                  type="button"
                  variant="outline"
                >
                  <Plus />
                  {s.addFiles}
                </Button>
              ) : undefined}
              name="files"
              title={loading || unread ? s.contains : `${s.contains} · ${documents.length.toLocaleString(intlLocale(locale))}`}
            >
              {loading ? (
                // The documents come from the server: until they are there,
                // their place shows that they are being read.
                <div aria-busy className="flex flex-col gap-2" data-collection-loading>
                  {[0, 1, 2].map((row) => <Skeleton className="h-control w-full" key={row} />)}
                </div>
              ) : null}
              {documents.length > LIST_FIRST ? (
                <SearchField
                  bordered
                  clearLabel={t.common.clearSearch}
                  label={c.searchDocuments}
                  onChange={setQuery}
                  placeholder={c.searchDocuments}
                  value={query}
                />
              ) : null}
              {documents.length === 0 ? null : shown.length === 0 ? (
                <p className="t-meta text-muted-foreground" data-index-files-none>{r.fileChoice.none}</p>
              ) : (
                <DataList columns={DOCUMENT_COLUMNS} data-collection-documents label={c.documents}>
                  <DataListHead>
                    <DataListColumn>{c.columnDocument}</DataListColumn>
                    <DataListColumn>{c.columnState}</DataListColumn>
                  </DataListHead>
                  <DataListBody>
                    {shown.map((document) => {
                      const deletion = view.documentDeletions.get(document.id)
                      return (
                        <CollectionDocumentRow
                          deletion={deletion}
                          detailId={`${detailId}-${document.id}`}
                          document={document}
                          editable={view.editable}
                          key={document.id}
                          locked={locked}
                          onRemove={() => setAsking({ document, kind: 'remove' })}
                          onRetryRemoval={() => {
                            if (deletion) void view.retryDeletion(deletion.operation_id)
                          }}
                          onToggle={() => setOpenId(openId === document.id ? null : document.id)}
                          open={openId === document.id}
                        />
                      )
                    })}
                  </DataListBody>
                </DataList>
              )}
              {wanted === '' && documents.length > LIST_FIRST ? (
                <Button
                  aria-expanded={all}
                  className="self-start"
                  data-index-all
                  onClick={() => setAll(!all)}
                  size="sm"
                  type="button"
                  variant="ghost"
                >
                  {all ? s.showFewer : fill(s.showAll, { amount: documents.length.toLocaleString(intlLocale(locale)) })}
                </Button>
              ) : null}
            </Part>

            <Part name="method" title={s.method}>
              <dl className="inqtrix-facts">
                <dt className="t-meta">{s.model}</dt>
                <dd className="t-list-regular [overflow-wrap:anywhere]" data-fact="model">{modelLabel ?? collection.embedding_model}</dd>
                <dt className="t-meta">{v.dimensions}</dt>
                <dd className="t-list-regular tabular-nums" data-fact="dimensions">{collection.embedding_dim.toLocaleString(intlLocale(locale))}</dd>
                <dt className="t-meta">{s.built}</dt>
                <dd className="t-list-regular" data-fact="built">{s.builtServer}</dd>
              </dl>
            </Part>
          </SheetBody>

          <SheetFoot>
            <State className="min-w-0" data-index-status={condition.kind} tone={said.tone}>
              <span className="truncate">{said.words}</span>
            </State>
            {/* A build can be given up by whoever sees it run; bringing the
                collection up to date takes the right to change it. */}
            {building ? (
              <Button
                className="ml-auto shrink-0"
                data-index-cancel
                disabled={cancelling || recovering}
                onClick={() => void view.cancelReindex()}
                type="button"
                variant="outline"
              >
                {s.cancelBuild}
              </Button>
            ) : view.editable ? (
              <Button
                className="ml-auto shrink-0"
                data-index-main={atRest ? 'quiet' : 'next'}
                disabled={locked || view.collectionDeleteFailed || recovering}
                onClick={() => void (paused ? view.resumeReindex() : view.startReindex())}
                type="button"
                variant={atRest ? 'outline' : 'default'}
              >
                {recoveryPending === 'resume' ? v.resumeRequesting : paused ? v.resumeIndexing : atRest ? s.rebuild : v.reindex}
              </Button>
            ) : null}
          </SheetFoot>
        </>
      )}

      {asking?.kind === 'delete' ? (
        <Dialog
          closeLabel={t.common.close}
          description={c.deleteHint}
          footer={(
            <>
              <Button onClick={() => setAsking(null)} type="button" variant="ghost">{t.common.cancel}</Button>
              <Button
                data-collection-delete-confirm
                onClick={() => {
                  void view.removeCollection()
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
          title={fill(c.deleteTitle, { name: collection.name })}
        />
      ) : null}
      {asking?.kind === 'remove' ? (
        <Dialog
          closeLabel={t.common.close}
          description={c.removeHint}
          footer={(
            <>
              <Button onClick={() => setAsking(null)} type="button" variant="ghost">{t.common.cancel}</Button>
              <Button
                data-collection-remove-confirm
                onClick={() => {
                  void view.removeDocument(asking.document.id)
                  setAsking(null)
                }}
                type="button"
                variant="destructive"
              >
                {t.common.remove}
              </Button>
            </>
          )}
          onClose={() => setAsking(null)}
          open
          title={fill(c.removeTitle, { name: asking.document.title })}
        />
      ) : null}
    </>
  )
}

/**
 * The sheet of a collection on the server with its state: it reads the
 * documents, follows deletions and jobs, and hands what it knows to the
 * sheet that shows it.
 */
export function ServerCollectionSheet({
  actionError,
  choice,
  modelLabel,
  onClose,
  onShare,
  recoveryPending,
  titleId,
  ...options
}: ServerCollectionOptions & Omit<CollectionSheetProps, 'collection' | 'view'>) {
  const view = useServerCollection(options)
  return (
    <CollectionSheet
      actionError={actionError}
      choice={choice}
      collection={options.collection}
      modelLabel={modelLabel}
      onClose={onClose}
      onShare={onShare}
      recoveryPending={recoveryPending}
      titleId={titleId}
      view={view}
    />
  )
}
