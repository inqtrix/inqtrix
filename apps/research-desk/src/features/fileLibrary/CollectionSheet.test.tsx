import type { ComponentProps } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { ServerDeletionOperation } from '@/api/inqtrixClient'
import { DataList, DataListBody } from '@/components/ui/data-list'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { FileAssetRecord } from '@/features/project/types'
import type { KnowledgeCollectionInfo, KnowledgeDocumentInfo } from '@/features/researchRuns/types'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { CollectionDocumentRow, CollectionSheet, type CollectionSheetProps } from './CollectionSheet'
import type { ServerCollectionJobState, ServerCollectionView } from './useServerCollection'

// The question: does the sheet of a collection on the server say how the
// collection stands in the words an index uses, name what stands against it
// with the way out, and offer only what the person may do with it: nothing
// to a person who may only look, the documents and the build to one who may
// change it, sharing and deleting to its owner? Does a document say how it
// stands, and does its open row offer to take it out only where that can be?

const doc = (id: string, over: Partial<KnowledgeDocumentInfo> = {}): KnowledgeDocumentInfo => ({
  chunk_count: 12,
  collection_id: 'kc1',
  created_at: 1_760_000_000,
  id,
  metadata: { fileId: `file-${id}` },
  title: `${id}.pdf`,
  ...over,
})

const deletion = (over: Partial<ServerDeletionOperation> = {}): ServerDeletionOperation => ({
  completed_items: 0,
  error: null,
  operation_id: 'op-1',
  status: 'running',
  target_id: 'a',
  target_kind: 'knowledge_document',
  ...over,
} as ServerDeletionOperation)

const job = (over: Partial<ServerCollectionJobState> = {}): ServerCollectionJobState => ({
  completedDocuments: 2,
  jobId: 'job-1',
  status: 'running',
  totalDocuments: 5,
  ...over,
})

// One hour ahead: the planned automatic resume reads as a clock time.
const PLAN_AT_SECONDS = Math.floor(Date.now() / 1000) + 3600

const nothing = async () => undefined
const view = (over: Partial<ServerCollectionView> = {}): ServerCollectionView => ({
  activeJob: null,
  addAssets: nothing,
  adding: false,
  cancelReindex: nothing,
  collectionDeleteFailed: false,
  collectionDeleting: false,
  collectionDeletion: undefined,
  documentDeletions: new Map(),
  documents: [doc('a'), doc('b')],
  editable: true,
  error: null,
  jobError: null,
  loadPhase: 'ready',
  memberIds: new Set(),
  mutating: false,
  owner: true,
  paused: false,
  removeCollection: nothing,
  removeDocument: nothing,
  resumeRawReindex: nothing,
  resumeReindex: nothing,
  retryDeletion: nothing,
  setAdding: () => undefined,
  startReindex: nothing,
  ...over,
})

const collection = (access: KnowledgeCollectionInfo['access'] = { mode: 'owner' }): KnowledgeCollectionInfo => ({
  access,
  created_at: 1_760_000_000,
  document_count: 2,
  embedding_dim: 3072,
  embedding_model: 'text-embedding-3-large',
  id: 'kc1',
  name: 'Verträge',
})

/** A person the collection is shared with: they see it, or may change it. */
const shared = (permission: 'edit' | 'view', over: Partial<ServerCollectionView> = {}) => ({
  collection: collection({ mode: 'shared', permission }),
  view: view({ editable: permission === 'edit', owner: false, ...over }),
})

function sheet(over: Partial<CollectionSheetProps> = {}): string {
  return renderToStaticMarkup(
    <LocaleProvider initialLocale="de">
      <TooltipProvider>
        <CollectionSheet
          actionError={null}
          choice={{ files: [], groups: [], sections: [] }}
          collection={collection()}
          onClose={() => undefined}
          recoveryPending={null}
          titleId="title"
          view={view()}
          {...over}
        />
      </TooltipProvider>
    </LocaleProvider>,
  )
}

/** The opening tag of the first element that carries the attribute. */
const tag = (markup: string, attribute: string): string => (
  markup.match(new RegExp(`<[a-z0-9]+[^>]*\\s${attribute}(=|\\s|>)[^>]*>`))?.[0] ?? ''
)
/** The text of the first element that carries the attribute. */
const textOf = (markup: string, attribute: string): string => {
  const start = markup.search(new RegExp(`<[a-z0-9]+[^>]*\\s${attribute}(=|\\s|>)`))
  if (start < 0) return ''
  const rest = markup.slice(start)
  const name = rest.match(/^<([a-z0-9]+)/)?.[1] ?? ''
  return rest.slice(0, rest.indexOf(`</${name}>`)).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
}
const disabled = (markup: string, attribute: string) => /\sdisabled=""/.test(tag(markup, attribute))
/** The state in the foot: its kind, its tone and its words. */
const foot = (markup: string) => {
  const state = tag(markup, 'data-index-status')
  return {
    kind: /data-index-status="([\w-]+)"/.exec(state)?.[1],
    tone: /data-state-tone="(\w+)"/.exec(state)?.[1] ?? 'rest',
    words: textOf(markup, 'data-index-status'),
  }
}
const titles = (markup: string) => [...markup.matchAll(/data-collection-document="([^"]+)"/g)].map((match) => match[1])

describe('the sheet of a collection on the server', () => {
  it('names the collection, counts its documents and says how it is built', () => {
    const markup = sheet()
    expect(markup).toContain('>Verträge</h2>')
    expect(textOf(markup, 'data-index-part="files"')).toContain('Enthält · 2')
    expect(titles(markup)).toEqual(['a', 'b'])
    expect(textOf(markup, 'data-fact="model"')).toBe('text-embedding-3-large')
    // Where the app knows the model by a name, the sheet uses that name, as
    // the sheet of an index does.
    expect(textOf(sheet({ modelLabel: 'OpenAI Text Embedding 3 Large' }), 'data-fact="model"')).toBe('OpenAI Text Embedding 3 Large')
    expect(textOf(markup, 'data-fact="dimensions"')).toBe('3.072')
    expect(textOf(markup, 'data-fact="built"')).toBe('Auf dem Server')
    // A collection at rest says nothing above its documents.
    expect(markup).not.toContain('data-index-part="status"')
  })

  it('says in the foot whose the collection is while it rests, quietly', () => {
    expect(foot(sheet())).toEqual({ kind: 'rest', tone: 'rest', words: 'Eigene Sammlung' })
    expect(foot(sheet(shared('view')))).toEqual({ kind: 'rest', tone: 'rest', words: 'Mit mir geteilt, nur ansehen' })
    expect(foot(sheet(shared('edit')))).toEqual({ kind: 'rest', tone: 'rest', words: 'Mit mir geteilt, darf bearbeiten' })
    // Whose it is stands in the foot only, not a second time among its facts.
    expect(sheet(shared('view'))).not.toContain('data-fact="access"')
    expect(sheet()).not.toContain('data-fact="access"')
  })

  it('offers a person who may only look nothing to change', () => {
    const markup = sheet(shared('view'))
    expect(markup).not.toContain('data-index-add')
    expect(markup).not.toContain('data-index-main')
    expect(markup).not.toContain('data-collection-more')
  })

  it('offers a person who may change it the documents and the build, not its menu', () => {
    const markup = sheet(shared('edit'))
    expect(textOf(markup, 'data-index-add')).toBe('Dateien hinzufügen')
    expect(disabled(markup, 'data-index-add')).toBe(false)
    // At rest a press builds the collection anew: the button says so and
    // is not the filled one.
    expect(textOf(markup, 'data-index-main')).toBe('Neu aufbauen')
    expect(tag(markup, 'data-index-main')).toContain('data-index-main="quiet"')
    expect(tag(markup, 'data-index-main')).not.toContain('bg-brand')
    expect(disabled(markup, 'data-index-main')).toBe(false)
    expect(markup).not.toContain('data-collection-more')
  })

  it('gives its owner a menu at the head', () => {
    expect(tag(sheet(), 'data-collection-more')).toContain('aria-label="Mehr zur Sammlung „Verträge“"')
  })

  it('shows a build with its share and its numbers, and offers only to give it up', () => {
    const markup = sheet({ view: view({ activeJob: job({ currentDocumentTitle: 'b.pdf' }) }) })
    expect(foot(markup)).toEqual({ kind: 'building', tone: 'running', words: 'Wird aufgebaut' })
    expect(markup).toContain('data-build-share')
    expect(textOf(markup, 'data-index-progress')).toBe('2 von 5')
    expect(textOf(markup, 'data-index-current')).toBe('b.pdf')
    expect(markup).not.toContain('data-index-main')
    expect(textOf(markup, 'data-index-cancel')).toBe('Aufbau abbrechen')
    expect(disabled(markup, 'data-index-cancel')).toBe(false)
    // While a build runs nothing is added.
    expect(disabled(markup, 'data-index-add')).toBe(true)
  })

  it('names the stage of a build where the server names one', () => {
    const markup = sheet({ view: view({ activeJob: job({ phase: 'embedding' }) }) })
    expect(/data-build-stages="(\w+)"/.exec(markup)?.[1]).toBe('embed')
    expect(textOf(markup, 'data-index-progress')).toBe('Einbetten · 2 von 5')
  })

  it('lets a person who may only look give a build up, as the server decides whether they may', () => {
    const markup = sheet(shared('view', { activeJob: job() }))
    expect(textOf(markup, 'data-index-cancel')).toBe('Aufbau abbrechen')
    expect(markup).not.toContain('data-index-main')
  })

  it('says that a build is being given up, and offers it no second time', () => {
    const markup = sheet({ view: view({ activeJob: job({ status: 'cancelling' }) }) })
    expect(textOf(markup, 'data-index-says')).toBe('Der Server bestätigt den Abbruch noch.')
    expect(markup).not.toContain('data-build-share')
    expect(disabled(markup, 'data-index-cancel')).toBe(true)
  })

  it('says why a build has paused, when the server tries again, and offers to continue', () => {
    const paused = job({
      autoResume: { attempts: 1, max: 5, next_at: PLAN_AT_SECONDS, stopped: null },
      currentBatch: 7,
      pauseErrorType: 'contextualization_provider_timeout',
      phase: 'contextualization',
      status: 'paused_dependency',
      totalBatches: 18,
    })
    const markup = sheet({ view: view({ activeJob: paused, paused: true }) })
    expect(foot(markup)).toEqual({ kind: 'paused', tone: 'attention', words: 'Angehalten' })
    expect(tag(markup, 'data-index-notice="paused"')).not.toBe('')
    expect(textOf(markup, 'data-index-next-try')).not.toBe('')
    expect(textOf(markup, 'data-index-pause-place')).toContain('Der Stand davor gilt weiter')
    expect(textOf(markup, 'data-index-main')).toBe('Fortsetzen')
    expect(disabled(markup, 'data-index-main')).toBe(false)
    // Context is what failed: the build can go on without it.
    expect(textOf(markup, 'data-index-resume-raw')).not.toBe('')
    // A person who may only look can give it up or go on without context; to
    // continue takes the right to change the collection.
    const looking = sheet(shared('view', { activeJob: paused, paused: true }))
    expect(looking).not.toContain('data-index-main')
    expect(tag(looking, 'data-index-notice="paused"')).not.toBe('')
  })

  it('waits for the answer of the server once a person asked to continue', () => {
    const paused = job({ status: 'paused_validation' })
    const markup = sheet({ recoveryPending: 'resume', view: view({ activeJob: paused, paused: true }) })
    expect(textOf(markup, 'data-index-main')).toBe('Fortsetzen wird bestätigt…')
    expect(disabled(markup, 'data-index-main')).toBe(true)
    expect(disabled(markup, 'data-index-resume-raw')).toBe(true)
  })

  it('says that the last build failed, with what the server said, and offers to try again', () => {
    const markup = sheet({ view: view({ jobError: 'Der Anbieter antwortet nicht.' }) })
    expect(foot(markup)).toEqual({ kind: 'failed', tone: 'attention', words: 'Gescheitert' })
    expect(textOf(markup, 'data-index-notice="failed"')).toBe('Der Anbieter antwortet nicht.')
    expect(textOf(markup, 'data-index-main')).toBe('Aktualisieren')
    expect(tag(markup, 'data-index-main')).toContain('data-index-main="next"')
    expect(tag(markup, 'data-index-main')).toContain('bg-brand')
  })

  it('says that the collection is being deleted, and offers nothing meanwhile', () => {
    const running = deletion({ target_id: 'kc1', target_kind: 'knowledge_collection' })
    const markup = sheet({ view: view({ collectionDeleting: true, collectionDeletion: running }) })
    expect(foot(markup)).toEqual({ kind: 'leaving', tone: 'rest', words: 'Wird gelöscht' })
    expect(textOf(markup, 'data-index-says')).toBe('Die Sammlung wird gelöscht.')
    expect(disabled(markup, 'data-index-add')).toBe(true)
    expect(disabled(markup, 'data-index-main')).toBe(true)
    // Once it is out of the search, the sentence says so.
    const detached = sheet({ view: view({ collectionDeleting: true, collectionDeletion: { ...running, completed_items: 1 } }) })
    expect(textOf(detached, 'data-index-says')).toBe('Die Sammlung ist aus der Suche genommen und wird gelöscht.')
  })

  it('says that deleting the collection failed, with the reason, and lets its owner try again', () => {
    const failed = deletion({ error: null, status: 'delete_failed', target_id: 'kc1', target_kind: 'knowledge_collection' })
    const markup = sheet({ view: view({ collectionDeleteFailed: true, collectionDeletion: failed }) })
    expect(foot(markup)).toEqual({ kind: 'leave-failed', tone: 'attention', words: 'Löschen gescheitert' })
    expect(textOf(markup, 'data-index-notice="leave-failed"')).toContain('Die Sammlung konnte nicht ganz gelöscht werden.')
    expect(textOf(markup, 'data-collection-retry-delete')).toBe('Erneut versuchen')
    expect(disabled(markup, 'data-index-main')).toBe(true)
    // A person the collection is shared with reads it and cannot try again.
    const other = sheet({ ...shared('edit', { collectionDeleteFailed: true, collectionDeletion: failed }) })
    expect(other).not.toContain('data-collection-retry-delete')
  })

  it('shows that the documents are being read, and says when they could not be', () => {
    const loading = sheet({ view: view({ documents: [], loadPhase: 'pending' }) })
    expect(tag(loading, 'data-collection-loading')).toContain('aria-busy="true"')
    expect(textOf(loading, 'data-index-part="files"')).not.toContain('·')
    expect(loading).not.toContain('data-index-says')
    const unread = sheet({ view: view({ documents: [], error: 'Zeitüberschreitung', loadPhase: 'error' }) })
    expect(textOf(unread, 'data-index-notice="unread"')).toBe('Die Dokumente der Sammlung ließen sich nicht lesen. Zeitüberschreitung')
    expect(unread).not.toContain('data-collection-loading')
    expect(unread).not.toContain('data-index-says')
  })

  it('says that a collection holds no document yet', () => {
    const markup = sheet({ view: view({ documents: [], loadPhase: 'empty' }) })
    expect(textOf(markup, 'data-index-says')).toBe('Die Sammlung hält noch kein Dokument.')
    expect(textOf(markup, 'data-index-part="files"')).toContain('Enthält · 0')
    expect(markup).not.toContain('data-collection-documents')
  })

  it('says what went wrong with the last thing a person did, and that deletions cannot be followed', () => {
    const markup = sheet({ actionError: 'Der Stand der Löschungen ist nicht abrufbar.', view: view({ error: 'Ohne lesbaren Text übersprungen: c.pdf' }) })
    expect(textOf(markup, 'data-index-notice="action"')).toBe('Ohne lesbaren Text übersprungen: c.pdf')
    expect(textOf(markup, 'data-index-notice="deletions"')).toBe('Der Stand der Löschungen ist nicht abrufbar.')
  })

  it('lists first the documents on their way out, shows the beginning of a long list, and has a search for it', () => {
    const documents = Array.from({ length: 11 }, (_, at) => doc(`d${at}`))
    const markup = sheet({ view: view({ documentDeletions: new Map([['d9', deletion({ target_id: 'd9' })]]), documents }) })
    expect(titles(markup)).toEqual(['d9', 'd0', 'd1', 'd2', 'd3', 'd4', 'd5', 'd6'])
    expect(textOf(markup, 'data-index-all')).toBe('Alle 11 zeigen')
    expect(markup).toContain('In dieser Sammlung suchen')
    // A short list needs neither.
    const short = sheet()
    expect(short).not.toContain('data-index-all')
    expect(short).not.toContain('In dieser Sammlung suchen')
  })

  it('shows the choice of files in the place of all that while a person adds', () => {
    const file = (id: string): FileAssetRecord => ({ fileName: `${id}.pdf`, groupId: null, id, label: id, sectionId: 's1' } as FileAssetRecord)
    const choice = { files: [file('x'), file('y')], groups: [], sections: [{ id: 's1', title: 'Recht' }] }
    const markup = sheet({ choice, view: view({ adding: true, memberIds: new Set(['y']) }) })
    expect(markup).toContain('>Verträge</h2>')
    expect(markup).not.toContain('data-collection-sheet')
    // What adding to the collection of another person means is said to the
    // one who adds there, not to its owner.
    expect(markup).not.toContain('data-collection-notice')
    const guest = sheet({ choice, view: view({ adding: true, memberIds: new Set(['y']), owner: false }) })
    expect(textOf(guest, 'data-collection-notice="adding"')).toContain('wird Teil dieser Sammlung')
    // A file the collection holds is not on offer.
    expect([...markup.matchAll(/data-choice-file="([a-z]+)"/g)].map((match) => match[1])).toEqual(['x'])
    expect(disabled(markup, 'data-index-add-confirm')).toBe(true)
    // Where every file is in already, the choice says so of the collection.
    const all = sheet({ choice, view: view({ adding: true, memberIds: new Set(['x', 'y']) }) })
    expect(all).toContain('Alle deine Dateien sind schon in dieser Sammlung.')
  })
})

describe('a document of a collection', () => {
  type Row = Partial<ComponentProps<typeof CollectionDocumentRow>>
  const row = (over: Row = {}) => renderToStaticMarkup(
    <LocaleProvider initialLocale="de">
      <TooltipProvider>
        <DataList columns={{ narrow: '1fr auto', roomy: '1fr auto', wide: '1fr auto' }} label="Dokumente">
          <DataListBody>
            <CollectionDocumentRow
              deletion={undefined}
              detailId="detail"
              document={doc('a')}
              editable
              locked={false}
              onRemove={() => undefined}
              onRetryRemoval={() => undefined}
              onToggle={() => undefined}
              open
              {...over}
            />
          </DataListBody>
        </DataList>
      </TooltipProvider>
    </LocaleProvider>,
  )
  const state = (markup: string) => {
    const said = tag(markup, 'data-member-state')
    return {
      kind: /data-member-state="([\w-]+)"/.exec(said)?.[1],
      tone: /data-state-tone="(\w+)"/.exec(said)?.[1] ?? 'rest',
      words: textOf(markup, 'data-member-state'),
    }
  }

  it('says that it is taken in, in green, and how many sections it comes to', () => {
    const markup = row()
    expect(state(markup)).toEqual({ kind: 'in', tone: 'done', words: 'Aufgenommen' })
    expect(textOf(markup, 'data-collection-document-detail')).toContain('Abschnitte 12')
    expect(markup).not.toContain('data-member-meaning')
    expect(textOf(markup, 'data-member-remove')).toBe('Aus der Sammlung entfernen')
    expect(disabled(markup, 'data-member-remove')).toBe(false)
  })

  it('counts the sections without context on the row, and says in the open row what that means', () => {
    const omitted = doc('a', { metadata: { _chunk_context_omitted: { chunks: 3, reason: 'content_filter' } } })
    const markup = row({ document: omitted })
    expect(state(markup).words).toBe('Aufgenommen · 3 ohne Kontext')
    expect(textOf(markup, 'data-member-meaning')).toContain('Für 3 Abschnitte hat der Inhaltsfilter des Anbieters keinen Kontext zugelassen.')
  })

  it('says that it is being removed, and offers nothing meanwhile', () => {
    const markup = row({ deletion: deletion() })
    expect(state(markup)).toEqual({ kind: 'detaching', tone: 'running', words: 'Wird entfernt' })
    expect(markup).not.toContain('data-member-remove')
    expect(markup).not.toContain('data-member-retry')
    expect(markup).not.toContain('data-member-meaning')
    // Once it is out of the search, the open row says so.
    expect(textOf(row({ deletion: deletion({ completed_items: 1 }) }), 'data-member-meaning')).toBe('Aus der Suche genommen; das Löschen läuft.')
    expect(textOf(row({ deletion: deletion({ status: 'queued' }) }), 'data-member-state')).toBe('Wird entfernt')
    // What it held without context is no matter of a document that leaves.
    const omitted = doc('a', { metadata: { _chunk_context_omitted: { chunks: 3, reason: 'content_filter' } } })
    expect(state(row({ deletion: deletion(), document: omitted })).words).toBe('Wird entfernt')
  })

  it('says that removing it failed, with the reason, and offers to try again', () => {
    const markup = row({ deletion: deletion({ status: 'delete_failed' }) })
    expect(state(markup)).toEqual({ kind: 'remove-failed', tone: 'attention', words: 'Entfernen gescheitert' })
    expect(textOf(markup, 'data-member-meaning')).toBe('Löschen fehlgeschlagen')
    expect(textOf(markup, 'data-member-retry')).toBe('Erneut entfernen')
    expect(markup).not.toContain('data-member-remove')
  })

  it('offers a person who may only look no way to take it out', () => {
    const markup = row({ editable: false })
    expect(markup).not.toContain('data-member-remove')
    expect(textOf(markup, 'data-collection-document-detail')).toContain('Abschnitte 12')
    expect(row({ deletion: deletion({ status: 'delete_failed' }), editable: false })).not.toContain('data-member-retry')
  })

  it('offers no way out while a change of the collection is on its way', () => {
    expect(disabled(row({ locked: true }), 'data-member-remove')).toBe(true)
  })

  it('shows nothing below its row while it is closed', () => {
    const markup = row({ open: false })
    expect(markup).not.toContain('data-collection-document-detail')
    expect(tag(markup, 'data-list-name')).toContain('aria-expanded="false"')
  })
})
