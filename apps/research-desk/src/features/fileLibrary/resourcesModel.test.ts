import { describe, expect, it } from 'vitest'

import type { FileAssetRecord, IndexingJobLive, VectorIndexRecord } from '@/features/project/types'
import {
  buildStage,
  collectionCondition,
  fileAtWork,
  fileWay,
  footAtRest,
  indexCondition,
  indexSources,
  knowledgeByFile,
  knowledgeTargets,
  memberCondition,
  moveTargetsFor,
  placeColumn,
  resourceActivity,
  takesInAtOnce,
  unsettledFirst,
  uploadOffer,
  type MemberCondition,
} from './resourcesModel'

// The question: does a file's row say truthfully whether the agent can find
// the file, and where the file is on its way in or out?

function index(
  title: string,
  status: VectorIndexRecord['status'],
  members: Array<[string, VectorIndexRecord['members'][number]['state']]>,
): VectorIndexRecord {
  return {
    members: members.map(([fileId, state]) => ({ fileId, state })),
    status,
    title,
  } as VectorIndexRecord
}

describe('knowledgeByFile', () => {
  it('finds a file in the knowledge once an index has taken it in, and counts further indexes', () => {
    const knowledge = knowledgeByFile([
      index('EU law', 'ready', [['a', 'embedded'], ['b', 'embedded']]),
      index('Vendors', 'ready', [['a', 'embedded']]),
    ])
    expect(knowledge.get('a')).toEqual({ kind: 'in', more: 1, title: 'EU law' })
    expect(knowledge.get('b')).toEqual({ kind: 'in', more: 0, title: 'EU law' })
    expect(knowledge.get('c')).toBeUndefined()
  })

  it('prefers the index that holds the file over one that only names it', () => {
    const knowledge = knowledgeByFile([
      index('Being built', 'indexing', [['a', 'pending']]),
      index('EU law', 'ready', [['a', 'embedded']]),
    ])
    expect(knowledge.get('a')).toEqual({ kind: 'in', more: 0, title: 'EU law' })
  })

  it('says that a file is being taken in while its index is built, and that it waits otherwise', () => {
    const knowledge = knowledgeByFile([
      index('Being built', 'indexing', [['a', 'pending']]),
      index('Stale', 'stale', [['b', 'pending']]),
    ])
    expect(knowledge.get('a')).toEqual({ kind: 'joining', title: 'Being built' })
    expect(knowledge.get('b')).toEqual({ kind: 'waiting', title: 'Stale' })
  })

  it('says that a file without text is in no knowledge, although an index names it', () => {
    const knowledge = knowledgeByFile([index('EU law', 'ready', [['a', 'skipped']])])
    expect(knowledge.get('a')).toEqual({ kind: 'no-text', title: 'EU law' })
  })
})

describe('fileWay', () => {
  it('is at rest for a file that is stored and read', () => {
    expect(fileWay({ uploadStatus: 'ready' })).toEqual({ kind: 'rest' })
    expect(fileWay({})).toEqual({ kind: 'rest' })
  })

  it('names the step of an upload the server reports', () => {
    expect(fileWay({ uploadStatus: 'awaiting_upload' })).toEqual({ kind: 'coming', step: 'waiting' })
    expect(fileWay({ uploadStatus: 'uploading' })).toEqual({ kind: 'coming', step: 'uploading' })
    expect(fileWay({ uploadStatus: 'retrying' })).toEqual({ kind: 'coming', step: 'retrying' })
    expect(fileWay({ uploadStatus: 'parsing' })).toEqual({ kind: 'coming', step: 'reading' })
    expect(fileWay({ uploadStatus: 'finalizing' })).toEqual({ kind: 'coming', step: 'finishing' })
  })

  it('says that an upload failed or was cancelled', () => {
    expect(fileWay({ uploadStatus: 'failed' })).toEqual({ kind: 'upload-failed' })
    expect(fileWay({ uploadStatus: 'cancelled' })).toEqual({ kind: 'upload-failed' })
    expect(fileWay({ uploadError: 'The server refused the file.' })).toEqual({ kind: 'upload-failed' })
  })

  it('reads the marks of a file that has no server', () => {
    expect(fileWay({ uploadPending: true })).toEqual({ kind: 'coming', step: 'uploading' })
    expect(fileWay({ parsePending: true })).toEqual({ kind: 'coming', step: 'reading' })
  })

  it('puts a deletion before everything else', () => {
    expect(fileWay({ lifecycleStatus: 'deleting', uploadStatus: 'uploading' })).toEqual({ kind: 'leaving' })
    expect(fileWay({ lifecycleStatus: 'delete_failed', uploadPending: true })).toEqual({ kind: 'leave-failed' })
  })
})

// The question: does the app know, wherever a person is, what goes on among
// the resources, and does it tell what runs from what has stopped?

type Activity = Parameters<typeof resourceActivity>[0]

function project(
  files: Array<[string, Partial<FileAssetRecord>]>,
  jobs: Record<string, Partial<IndexingJobLive>> = {},
): Activity {
  return {
    fileAssetOrder: files.map(([id]) => id),
    fileAssets: Object.fromEntries(files.map(([id, marks]) => [id, { fileName: `${id}.pdf`, id, ...marks }])),
    indexingJobs: jobs,
    vectorIndexes: { law: { title: 'EU law' }, vendors: { title: 'Vendors' } },
  } as unknown as Activity
}

describe('resourceActivity', () => {
  it('says nothing while every file is at rest and no index is built', () => {
    expect(resourceActivity(project([['a', {}], ['b', { uploadStatus: 'ready' }]]))).toEqual({ running: [], stopped: [] })
  })

  it('names the files on their way in and out, in the order of the list, each with where it stands', () => {
    const activity = resourceActivity(project([
      ['a', { uploadStatus: 'uploading' }],
      ['b', {}],
      ['c', { parsePending: true }],
      ['d', { lifecycleStatus: 'deleting' }],
    ]))
    expect(activity.running).toEqual([
      { id: 'a', kind: 'file', state: 'uploading', title: 'a.pdf' },
      { id: 'c', kind: 'file', state: 'reading', title: 'c.pdf' },
      { id: 'd', kind: 'file', state: 'leaving', title: 'd.pdf' },
    ])
    expect(activity.stopped).toEqual([])
  })

  it('keeps apart what has stopped: an upload or a deletion that failed', () => {
    const activity = resourceActivity(project([
      ['a', { uploadStatus: 'failed' }],
      ['b', { lifecycleStatus: 'delete_failed' }],
      ['c', { uploadPending: true }],
    ]))
    expect(activity.stopped).toEqual([
      { id: 'a', kind: 'file', state: 'upload-failed', title: 'a.pdf' },
      { id: 'b', kind: 'file', state: 'leave-failed', title: 'b.pdf' },
    ])
    expect(activity.running.map((entry) => entry.id)).toEqual(['c'])
  })

  it('names an index that is being built, and counts a paused build as stopped', () => {
    const activity = resourceActivity(project([], {
      law: { status: 'running' },
      vendors: { status: 'paused_dependency' },
    }))
    expect(activity.running).toEqual([{ id: 'law', kind: 'index', state: 'building', title: 'EU law' }])
    expect(activity.stopped).toEqual([{ id: 'vendors', kind: 'index', state: 'paused', title: 'Vendors' }])
    // A job that names no state is one that runs: the demo's and older ones.
    expect(resourceActivity(project([], { law: {} })).running).toHaveLength(1)
    expect(resourceActivity(project([], { law: { status: 'paused_validation' } })).stopped).toHaveLength(1)
  })

  it('passes over a file the list names but the project no longer holds', () => {
    const state = project([['a', { uploadPending: true }]])
    expect(resourceActivity({ ...state, fileAssetOrder: ['gone', 'a'] }).running.map((entry) => entry.id)).toEqual(['a'])
  })
})

// The question for the knowledge: does the card of an index say truthfully
// how the index stands, with what goes on before what is so, and name where
// its files come from?

describe('indexCondition', () => {
  const job = (over: Partial<IndexingJobLive> = {}) => ({
    completedDocuments: 2,
    totalDocuments: 5,
    ...over,
  }) as IndexingJobLive

  it('is current once every file is taken in', () => {
    expect(indexCondition(index('EU law', 'ready', [['a', 'embedded'], ['b', 'embedded']]), null)).toEqual({ kind: 'current' })
    // A file without text can never be taken in and holds nothing up.
    expect(indexCondition(index('EU law', 'ready', [['a', 'embedded'], ['b', 'skipped']]), null)).toEqual({ kind: 'current' })
  })

  it('counts the files that wait beside those it holds', () => {
    expect(indexCondition(index('EU law', 'stale', [['a', 'embedded'], ['b', 'pending'], ['c', 'pending']]), null))
      .toEqual({ count: 2, kind: 'missing' })
  })

  it('says that it was never built while none of its files is taken in', () => {
    expect(indexCondition(index('New', 'stale', [['a', 'pending'], ['b', 'pending']]), null)).toEqual({ kind: 'unbuilt' })
  })

  it('says that it is empty without files, whatever its status reads', () => {
    expect(indexCondition(index('New', 'ready', []), null)).toEqual({ kind: 'empty' })
  })

  it('says that it is out of date where its status says so and no file waits', () => {
    expect(indexCondition(index('EU law', 'stale', [['a', 'embedded']]), null)).toEqual({ kind: 'stale' })
  })

  it('says how far a build has come, with its stage where the server names one and its place in the queue', () => {
    const building = index('EU law', 'indexing', [['a', 'pending']])
    expect(indexCondition(building, job({ phase: 'embedding' })))
      .toEqual({ done: 2, kind: 'building', stage: 'embed', total: 5, waiting: null })
    expect(indexCondition(building, job({ queuePosition: 3 })))
      .toEqual({ done: 2, kind: 'building', stage: null, total: 5, waiting: 3 })
    // A status restored without its job still reads as a build.
    expect(indexCondition(building, null)).toEqual({ done: 0, kind: 'building', stage: null, total: 0, waiting: null })
  })

  it('puts a paused build before the build, a failure before the files, and a deletion before everything', () => {
    const building = index('EU law', 'indexing', [['a', 'pending']])
    expect(indexCondition(building, job({ status: 'paused_dependency' }))).toEqual({ kind: 'paused' })
    expect(indexCondition(building, job({ status: 'paused_validation' }))).toEqual({ kind: 'paused' })
    expect(indexCondition(index('EU law', 'error', [['a', 'pending']]), null)).toEqual({ kind: 'failed' })
    expect(indexCondition(index('EU law', 'deleting', [['a', 'pending']]), job({ status: 'paused_dependency' }))).toEqual({ kind: 'leaving' })
    expect(indexCondition(index('EU law', 'delete_failed', []), null)).toEqual({ kind: 'leave-failed' })
  })
})

describe('buildStage', () => {
  it('names the stage of every phase the server names, and none for the rest', () => {
    expect(['queued', 'starting', 'contextualization', 'embedding', 'embedding_wait', 'validation', 'publication'].map(buildStage))
      .toEqual(['prepare', 'prepare', 'context', 'embed', 'embed', 'check', 'publish'])
    expect([undefined, 'delta', 'something new'].map(buildStage)).toEqual([null, null, null])
  })
})

describe('indexSources', () => {
  it('names each collection once, in the order of the files', () => {
    const files = [{ sectionId: 'law' }, { sectionId: 'market' }, { sectionId: 'law' }]
    expect(indexSources(files, (id) => id.toUpperCase())).toEqual(['LAW', 'MARKET'])
    expect(indexSources([], (id) => id)).toEqual([])
  })
})

// The question for a file in an index: does its row say truthfully how the
// file stands, with what goes on about it before what is stored, and never
// that it runs when it does not?

describe('memberCondition', () => {
  const text = { extractedText: 'Some text', parsePending: false, serverFileId: null, uploadPending: false }
  const stand = (over: Partial<Parameters<typeof memberCondition>[0]> = {}) => memberCondition({
    asset: text,
    inRun: false,
    state: 'embedded',
    ...over,
  })

  it('says what is stored while nothing goes on: taken in, waiting, or without text', () => {
    expect(stand()).toEqual({ kind: 'in', withoutContext: 0 })
    expect(stand({ state: 'pending' })).toEqual({ kind: 'waiting' })
    expect(stand({ state: 'skipped' })).toEqual({ kind: 'no-text' })
    // A file that can never be taken in as it stands does not read as waiting.
    expect(stand({ asset: { ...text, extractedText: '  ' }, state: 'pending' })).toEqual({ kind: 'no-text' })
    // One whose text is still on its way does.
    expect(stand({ asset: { ...text, extractedText: '', parsePending: true }, state: 'pending' })).toEqual({ kind: 'waiting' })
  })

  it('names the sections a taken-in file holds without context', () => {
    expect(stand({ contextOmitted: 3 })).toEqual({ kind: 'in', withoutContext: 3 })
    expect(stand({ contextOmitted: 3, state: 'pending' })).toEqual({ kind: 'waiting' })
  })

  it('reads as running only for a file the build works on, and takes a confirmed outcome at once', () => {
    expect(stand({ inRun: true, state: 'pending' })).toEqual({ kind: 'running' })
    // A file outside the run keeps what is stored.
    expect(stand({ inRun: false, state: 'embedded' })).toEqual({ kind: 'in', withoutContext: 0 })
    expect(stand({ inRun: true, live: 'embedded', state: 'pending' })).toEqual({ kind: 'in', withoutContext: 0 })
    expect(stand({ inRun: true, live: 'skipped', state: 'pending' })).toEqual({ kind: 'no-text' })
  })

  it('says what the file\'s own job says: a place in the queue, a pause, the phase with its batch', () => {
    expect(stand({ job: { queuePosition: 3, status: 'queued' }, state: 'pending' })).toEqual({ kind: 'queued', position: 3 })
    expect(stand({ job: { status: 'queued' }, state: 'pending' })).toEqual({ kind: 'queued', position: null })
    expect(stand({ job: { status: 'paused_dependency' }, state: 'pending' })).toEqual({ kind: 'paused', validation: false })
    expect(stand({ job: { status: 'paused_validation' }, state: 'pending' })).toEqual({ kind: 'paused', validation: true })
    expect(stand({ job: { currentBatch: 7, phase: 'contextualization', status: 'running', totalBatches: 18 }, state: 'pending' }))
      .toEqual({ batch: 7, batches: 18, kind: 'working', phase: 'context' })
    expect(stand({ job: { phase: 'contextualization', status: 'running' }, state: 'pending' }))
      .toEqual({ batch: 0, batches: 0, kind: 'working', phase: 'context' })
    expect(stand({ job: { currentBatch: 2, phase: 'embedding', status: 'running', totalBatches: 4 }, state: 'pending' }))
      .toEqual({ batch: 2, batches: 4, kind: 'working', phase: 'embedding' })
    // A step whose number of steps is not known is not counted.
    expect(stand({ job: { currentBatch: 3, phase: 'embedding', status: 'running' }, state: 'pending' }))
      .toEqual({ batch: 0, batches: 0, kind: 'working', phase: 'embedding' })
    const phase = (name: string | undefined) => {
      const found = stand({ job: { phase: name, status: 'running' }, state: 'pending' })
      return found.kind === 'working' ? found.phase : found.kind
    }
    expect(['embedding_wait', 'validation', 'publication', 'starting', undefined].map(phase))
      .toEqual(['embedding-wait', 'checking', 'publishing', 'preparing', 'preparing'])
    expect(stand({ job: { phase: 'embedding', status: 'cancelling' }, state: 'pending' }))
      .toEqual({ batch: 0, batches: 0, kind: 'working', phase: 'cancelling' })
    // A confirmed outcome wins over the job that led to it.
    expect(stand({ job: { status: 'running' }, live: 'embedded', state: 'pending' })).toEqual({ kind: 'in', withoutContext: 0 })
  })

  it('puts what goes on about a removal before everything else, with the reason where one is known', () => {
    const job = { status: 'running' as const }
    expect(stand({ job, removal: { status: 'reconciling' } })).toEqual({ kind: 'reconciling' })
    expect(stand({ job, removal: { status: 'deleting' } })).toEqual({ kind: 'detaching' })
    expect(stand({ job, removal: { error: 'Server said no', status: 'delete_failed' } })).toEqual({ error: 'Server said no', kind: 'remove-failed' })
    expect(stand({ removal: { status: 'delete_failed' } })).toEqual({ error: null, kind: 'remove-failed' })
    expect(stand({ removal: { error: 'Index refresh required', status: 'blocked' } })).toEqual({ error: 'Index refresh required', kind: 'remove-blocked' })
  })
})

describe('unsettledFirst', () => {
  it('lists the files that are not taken in before those that are, each in the order of the index', () => {
    const file = (id: string, condition: MemberCondition) => ({ condition, id })
    const taken: MemberCondition = { kind: 'in', withoutContext: 0 }
    const members = [
      file('a', taken),
      file('b', { kind: 'waiting' }),
      file('c', { kind: 'in', withoutContext: 2 }),
      file('d', { kind: 'no-text' }),
      file('e', { kind: 'running' }),
    ]
    expect(unsettledFirst(members).map((member) => member.id)).toEqual(['b', 'd', 'e', 'a', 'c'])
    // The list given stays as it was.
    expect(members.map((member) => member.id)).toEqual(['a', 'b', 'c', 'd', 'e'])
    expect(unsettledFirst([])).toEqual([])
  })
})

// The question: does the way from a file to the knowledge name the indexes
// it can go to, and say for each how many of the files it does not hold yet?

describe('knowledgeTargets', () => {
  const law = { ...index('EU law', 'ready', [['a', 'embedded'], ['b', 'pending']]), id: 'law' }
  const vendors = { ...index('Vendors', 'stale', [['c', 'embedded']]), id: 'vendors' }
  const empty = { ...index('Empty', 'ready', []), id: 'empty' }

  it('names the indexes in their order, each with how many of the files it lacks', () => {
    expect(knowledgeTargets([law, vendors, empty], ['a', 'c', 'd'])).toEqual([
      { id: 'law', missing: 2, title: 'EU law' },
      { id: 'vendors', missing: 2, title: 'Vendors' },
      { id: 'empty', missing: 3, title: 'Empty' },
    ])
  })

  it('keeps an index that holds all of the files, with nothing missing, whatever their state in it', () => {
    expect(knowledgeTargets([law, vendors], ['a', 'b'])).toEqual([
      { id: 'law', missing: 0, title: 'EU law' },
      { id: 'vendors', missing: 2, title: 'Vendors' },
    ])
  })

  it('leaves out an index that is being deleted, or whose deletion failed', () => {
    const leaving = { ...index('Leaving', 'deleting', []), id: 'leaving' }
    const stuck = { ...index('Stuck', 'delete_failed', []), id: 'stuck' }
    expect(knowledgeTargets([leaving, law, stuck], ['z']).map((target) => target.id)).toEqual(['law'])
    expect(knowledgeTargets([], ['z'])).toEqual([])
  })
})

// The question: are files put into an index taken in at once where that is
// what a person expects, and do they wait where taking them in would run
// into a build, repeat one that failed, or build the whole index anew?

describe('takesInAtOnce', () => {
  const built = (over: Partial<VectorIndexRecord> = {}) => ({
    model: 'text-embedding-3-large',
    serverCollectionId: null,
    serverCollectionModel: null,
    status: 'ready',
    ...over,
  }) as VectorIndexRecord
  const job = (status: IndexingJobLive['status']) => ({ status }) as IndexingJobLive

  it('takes files in at once into an index at rest, built or not', () => {
    expect(takesInAtOnce(built(), null)).toBe(true)
    expect(takesInAtOnce(built({ status: 'stale' }), undefined)).toBe(true)
    expect(takesInAtOnce(
      built({ serverCollectionId: 'c1', serverCollectionModel: 'text-embedding-3-large' }),
      null,
    )).toBe(true)
  })

  it('lets them wait while the index is at work, has failed or is on its way out', () => {
    for (const status of ['indexing', 'error', 'deleting', 'delete_failed'] as const) {
      expect(takesInAtOnce(built({ status }), null), status).toBe(false)
    }
  })

  it('lets them wait while a build has paused', () => {
    expect(takesInAtOnce(built({ status: 'stale' }), job('paused_dependency'))).toBe(false)
    expect(takesInAtOnce(built({ status: 'stale' }), job('paused_validation'))).toBe(false)
    expect(takesInAtOnce(built({ status: 'stale' }), job('running'))).toBe(true)
  })

  it('lets them wait where the model is another than the one built with on the server', () => {
    expect(takesInAtOnce(
      built({ model: 'text-embedding-3-small', serverCollectionId: 'c1', serverCollectionModel: 'text-embedding-3-large' }),
      null,
    )).toBe(false)
    // A collection that does not say its model is not known to match.
    expect(takesInAtOnce(built({ serverCollectionId: 'c1' }), null)).toBe(false)
    // Without a collection on the server nothing is built yet: the first build takes all.
    expect(takesInAtOnce(built({ model: 'text-embedding-3-small' }), null)).toBe(true)
  })
})

// The question: does the page offer uploaded files to the knowledge only
// once the whole upload has come to rest, and only those an index could take
// and none holds? And does a row draw its line while a job runs on its file?

describe('uploadOffer', () => {
  const file = (over: Partial<FileAssetRecord> = {}) => ({ parseStatus: 'parsed', ...over }) as FileAssetRecord
  const none = new Map<string, never>()

  it('names the uploaded files at rest, in the order they came', () => {
    const assets = { a: file(), b: file(), other: file() }
    expect(uploadOffer(['b', 'a'], assets, none)).toEqual({ fileIds: ['b', 'a'], waiting: false })
    expect(uploadOffer([], assets, none)).toEqual({ fileIds: [], waiting: false })
  })

  it('names none while a file of the upload is still on its way', () => {
    const waiting = { fileIds: [], waiting: true }
    expect(uploadOffer(['a', 'b'], { a: file(), b: file({ parsePending: true }) }, none)).toEqual(waiting)
    expect(uploadOffer(['a', 'b'], { a: file({ uploadStatus: 'uploading' }), b: file() }, none)).toEqual(waiting)
  })

  it('leaves out what an index holds or names, whatever the state there', () => {
    const knowledge = knowledgeByFile([index('EU law', 'ready', [['a', 'embedded'], ['b', 'pending'], ['c', 'skipped']])])
    expect(uploadOffer(['a', 'b', 'c', 'd'], { a: file(), b: file(), c: file(), d: file() }, knowledge).fileIds).toEqual(['d'])
    // Nothing left to offer is not the same as still waiting.
    expect(uploadOffer(['a', 'b'], { a: file(), b: file() }, knowledge)).toEqual({ fileIds: [], waiting: false })
  })

  it('leaves out what no index could take: no text, a failed upload, a file on its way out, a file that is gone', () => {
    const assets = {
      gone: undefined,
      leaving: file({ lifecycleStatus: 'deleting' }),
      notRead: file({ parseStatus: 'error' }),
      ok: file(),
      refused: file({ uploadError: 'The server refused the file.' }),
    }
    expect(uploadOffer(['gone', 'leaving', 'notRead', 'refused', 'ok'], assets, none)).toEqual({ fileIds: ['ok'], waiting: false })
    // A text that was cut short is text an index can take.
    expect(uploadOffer(['cut'], { cut: file({ parseStatus: 'partial', textTruncated: true }) }, none).fileIds).toEqual(['cut'])
  })
})

describe('fileAtWork', () => {
  const file = (over: Partial<FileAssetRecord> = {}) => ({ parseStatus: 'parsed', ...over }) as FileAssetRecord
  const joining = { kind: 'joining', title: 'EU law' } as const

  it('says that a job runs while a file is on its way in', () => {
    expect(fileAtWork(file(), { kind: 'none' }, { kind: 'coming', step: 'reading' })).toBe(true)
  })

  it('says that a job runs while an index takes the file in', () => {
    expect(fileAtWork(file(), joining, { kind: 'rest' })).toBe(true)
  })

  it('says that none runs on a file at rest, in the knowledge or waiting for it', () => {
    expect(fileAtWork(file(), { kind: 'none' }, { kind: 'rest' })).toBe(false)
    expect(fileAtWork(file(), { kind: 'in', more: 0, title: 'EU law' }, { kind: 'rest' })).toBe(false)
    expect(fileAtWork(file(), { kind: 'waiting', title: 'EU law' }, { kind: 'rest' })).toBe(false)
  })

  it('draws no line where the row says something else first', () => {
    expect(fileAtWork(file(), joining, { kind: 'leaving' })).toBe(false)
    expect(fileAtWork(file(), joining, { kind: 'upload-failed' })).toBe(false)
    expect(fileAtWork(file({ parseStatus: 'error' }), joining, { kind: 'rest' })).toBe(false)
  })
})

// The question: does a collection on the server say its state in the states
// an index has, with its deletion before its job, and rest where nothing is
// being done about it?

describe('collectionCondition', () => {
  const at = (over: Partial<Parameters<typeof collectionCondition>[0]> = {}) => collectionCondition({
    failed: false,
    job: null,
    leaveFailed: false,
    leaving: false,
    ...over,
  })
  const job = (status: string, phase?: string) => ({ completedDocuments: 2, phase, status, totalDocuments: 5 })

  it('rests while nothing is being done about the collection', () => {
    expect(at()).toEqual({ kind: 'rest' })
  })

  it('is being built while a job runs or waits for its turn, with how far it has come', () => {
    expect(at({ job: job('running', 'embedding') })).toEqual({ done: 2, kind: 'building', stage: 'embed', total: 5, waiting: null })
    expect(at({ job: job('queued') })).toEqual({ done: 2, kind: 'building', stage: null, total: 5, waiting: null })
    expect(at({ job: job('cancelling') })).toMatchObject({ kind: 'building' })
  })

  it('has paused where its job waits for a dependency or a check', () => {
    expect(at({ job: job('paused_dependency') })).toEqual({ kind: 'paused' })
    expect(at({ job: job('paused_validation') })).toEqual({ kind: 'paused' })
  })

  it('has failed where the last job ended with an error and none runs', () => {
    expect(at({ failed: true })).toEqual({ kind: 'failed' })
    // A job that runs again says what it does; the old error stands beside it.
    expect(at({ failed: true, job: job('running') })).toMatchObject({ kind: 'building' })
  })

  it('puts a deletion before everything else', () => {
    expect(at({ job: job('running'), leaving: true })).toEqual({ kind: 'leaving' })
    expect(at({ failed: true, leaveFailed: true })).toEqual({ kind: 'leave-failed' })
    expect(at({ leaveFailed: true, leaving: true })).toEqual({ kind: 'leaving' })
  })
})

// The question: is the filled button of a sheet the one thing to do next,
// and never a rebuild nobody needs?
describe('footAtRest', () => {
  it('rests where everything is taken in, where nothing is to take in, and for a collection without a job', () => {
    expect(footAtRest('current')).toBe(true)
    expect(footAtRest('empty')).toBe(true)
    expect(footAtRest('rest')).toBe(true)
  })

  it('does not rest where something is to be done or goes on', () => {
    for (const kind of ['stale', 'missing', 'unbuilt', 'failed', 'paused', 'building', 'leaving', 'leave-failed'] as const) {
      expect(footAtRest(kind), kind).toBe(false)
    }
  })
})

// The question: does the list say where a file lies only where the level
// does not say it already?
describe('placeColumn', () => {
  it('names the collection among all files and in a search, which looks through all of them', () => {
    expect(placeColumn({ kind: 'all' }, false)).toBe('collection')
    expect(placeColumn({ kind: 'all' }, true)).toBe('collection')
    expect(placeColumn({ kind: 'collection' }, true)).toBe('collection')
    expect(placeColumn({ groupId: 'g1', kind: 'collection' }, true)).toBe('collection')
  })

  it('names the group inside a collection, and nothing inside a group', () => {
    expect(placeColumn({ kind: 'collection' }, false)).toBe('group')
    expect(placeColumn({ groupId: null, kind: 'collection' }, false)).toBe('group')
    expect(placeColumn({ groupId: 'g1', kind: 'collection' }, false)).toBeNull()
  })
})

// The question: does a place to move a file to say only what tells it apart?
describe('moveTargetsFor', () => {
  const collections = [{ id: 's1', title: 'Recht' }, { id: 's2', title: 'Markt' }]
  const groups = [{ id: 'g1', sectionId: 's1', title: 'EU AI Act' }, { id: 'g2', sectionId: 's1', title: 'Datenschutz' }]

  it('names a collection without groups by its name alone', () => {
    expect(moveTargetsFor(collections, groups, 'Ohne Gruppe').filter((target) => target.sectionId === 's2')).toEqual([
      { groupId: null, key: 's2:root', label: 'Markt', sectionId: 's2' },
    ])
  })

  it('tells the collection itself from its groups where it has some', () => {
    expect(moveTargetsFor(collections, groups, 'Ohne Gruppe').filter((target) => target.sectionId === 's1')).toEqual([
      { groupId: null, key: 's1:root', label: 'Recht · Ohne Gruppe', sectionId: 's1' },
      { groupId: 'g1', key: 's1:g1', label: 'Recht · EU AI Act', sectionId: 's1' },
      { groupId: 'g2', key: 's1:g2', label: 'Recht · Datenschutz', sectionId: 's1' },
    ])
  })

  it('offers nothing without a collection of one\'s own', () => {
    expect(moveTargetsFor([], groups, 'Ohne Gruppe')).toEqual([])
  })
})
