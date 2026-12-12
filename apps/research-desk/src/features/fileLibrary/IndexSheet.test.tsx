import type { ComponentProps } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { DataList, DataListBody } from '@/components/ui/data-list'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { FileAssetRecord, IndexingJobLive, VectorIndexRecord } from '@/features/project/types'
import type { EmbeddingQuota } from '@/features/quota/useEmbeddingQuota'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { IndexMemberRow, IndexSheet, type IndexMemberEntry, type IndexSheetProps } from './IndexSheet'
import { indexCondition, type MemberCondition } from './resourcesModel'

// The question: does the sheet of an index say how the index stands in the
// words of its card, name what stands against it with the way out, and offer
// one thing to do next that fits its state, also for the states the demo
// never shows (paused, failed, queued, switched off, quota used up)? Does a
// file say how it stands in the index, and does its open row offer only
// what can be done with it then?

const asset = (over: Partial<FileAssetRecord> = {}): FileAssetRecord => ({
  extractedText: 'Text',
  fileName: 'vertrag.pdf',
  id: 'file-1',
  label: 'vertrag',
  pageCount: null,
  sectionId: 'section-1',
  sizeBytes: 26_000,
  ...over,
} as FileAssetRecord)

const member = (id: string, condition: MemberCondition = { kind: 'in', withoutContext: 0 }): IndexMemberEntry => ({
  asset: asset({ fileName: `${id}.pdf`, id, label: id }),
  condition,
  place: 'Recht',
})

const index = (over: Partial<VectorIndexRecord> = {}): VectorIndexRecord => ({
  createdAt: '2026-07-22T08:00:00.000Z',
  dims: 1536,
  handle: 'contracts',
  id: 'index-1',
  members: [{ fileId: 'a', state: 'embedded' }],
  model: 'text-embedding-3-small',
  status: 'ready',
  title: 'Verträge',
  updatedAt: '2026-07-22T08:00:00.000Z',
  ...over,
} as VectorIndexRecord)

// One hour ahead: the planned automatic resume reads as a clock time.
const PLAN_AT_SECONDS = Math.floor(Date.now() / 1000) + 3600
const planTime = new Date(PLAN_AT_SECONDS * 1000).toLocaleTimeString('de', { hour: '2-digit', minute: '2-digit' })

const job = (over: Partial<IndexingJobLive> = {}): IndexingJobLive => ({
  completedDocuments: 2,
  jobId: 'job-1',
  percent: 40,
  runningFileIds: [],
  source: 'server',
  startedAt: '2026-07-22T08:00:00.000Z',
  status: 'running',
  totalDocuments: 5,
  ...over,
} as IndexingJobLive)

const pausedJob = (over: Partial<IndexingJobLive> = {}): IndexingJobLive => job({
  autoResume: { attempts: 1, max: 5, next_at: PLAN_AT_SECONDS, stopped: null },
  currentBatch: 7,
  pauseErrorType: 'contextualization_provider_timeout',
  phase: 'contextualization',
  status: 'paused_dependency',
  totalBatches: 18,
  ...over,
})

type Over = Partial<IndexSheetProps>

function sheet(over: Over = {}): string {
  const record = over.index ?? index()
  const live = over.live ?? null
  const none = () => undefined
  return renderToStaticMarkup(
    <LocaleProvider initialLocale="de">
      <TooltipProvider>
        <IndexSheet
          actionError={null}
          condition={indexCondition(record, live)}
          contextualRetrievalEnabled={null}
          deleting={false}
          embedModels={[{ dims: 1536, id: 'text-embedding-3-small', label: 'Embedding 3 small', provider: 'OpenAI' }]}
          embeddingQuota={null}
          adding={false}
          choice={{ files: [], groups: [], sections: [] }}
          members={[member('a')]}
          onAdd={none}
          onAddFiles={none}
          onCancel={none}
          onCancelAdd={none}
          onClose={none}
          onDelete={none}
          onIndexMember={none}
          onModel={none}
          onReindex={none}
          onRemoveMember={none}
          onRename={none}
          onResume={none}
          onResumeRaw={none}
          onRetryMemberRemoval={none}
          recoveryPending={null}
          sections={10}
          serverBacked
          serverFeatureLabels={null}
          titleId="title"
          unavailableReason={null}
          {...over}
          index={record}
          live={live}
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
  const end = rest.indexOf(`</${name}>`)
  return rest.slice(0, end).replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
}
const text = (markup: string) => markup.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
const disabled = (markup: string, attribute: string) => /\sdisabled=""/.test(tag(markup, attribute))

describe('the state of an index in its sheet', () => {
  it('says an index that is up to date in green, once, and keeps its button quiet', () => {
    const markup = sheet()
    expect(tag(markup, 'data-index-status')).toContain('data-state-tone="done"')
    expect(textOf(markup, 'data-index-status')).toBe('Aktuell')
    // The state stands in the foot only; where nothing is to be said about
    // it, the sheet begins with its files.
    expect(markup.match(/data-index-status=/g)).toHaveLength(1)
    expect(markup.indexOf('data-index-status=')).toBeGreaterThan(markup.indexOf('</div><footer'))
    expect(markup).not.toContain('data-index-part="status"')
    // Nothing is to be done: a press builds everything anew, and the button
    // says so without being the filled one.
    expect(textOf(markup, 'data-index-main')).toBe('Neu aufbauen')
    expect(tag(markup, 'data-index-main')).toContain('data-index-main="quiet"')
    expect(tag(markup, 'data-index-main')).not.toContain('bg-brand')
    expect(disabled(markup, 'data-index-main')).toBe(false)
  })

  it.each([
    [1, '1 neue Datei fehlt', '1 Datei aufnehmen', '1 neue Datei ist noch nicht aufgenommen. Der Agent findet sie erst danach.'],
    [3, '3 neue Dateien fehlen', '3 Dateien aufnehmen', '3 neue Dateien sind noch nicht aufgenommen. Der Agent findet sie erst danach.'],
  ])('names %i waiting files and takes them in as the next thing to do', (count, words, action, says) => {
    const waiting = Array.from({ length: count }, (_, position) => member(`w${position}`, { kind: 'waiting' }))
    const markup = sheet({
      index: index({
        members: [
          { fileId: 'a', state: 'embedded' },
          ...waiting.map((entry) => ({ fileId: entry.asset.id, state: 'pending' as const })),
        ],
        status: 'stale',
      }),
      members: [member('a'), ...waiting],
    })
    expect(textOf(markup, 'data-index-status')).toBe(words)
    expect(tag(markup, 'data-index-status')).toContain('data-state-tone="attention"')
    // The sentence stands by itself, where a person begins to read.
    expect(textOf(markup, 'data-index-says')).toBe(says)
    expect(markup.indexOf('data-index-says')).toBeLessThan(markup.indexOf('data-index-part="files"'))
    expect(textOf(markup, 'data-index-main')).toBe(action)
    expect(tag(markup, 'data-index-main')).toContain('data-index-main="next"')
    expect(tag(markup, 'data-index-main')).toContain('bg-brand')
  })

  it('says what an index means that was never built, is out of date or empty', () => {
    const unbuilt = sheet({
      index: index({ members: [{ fileId: 'a', state: 'pending' }] as VectorIndexRecord['members'], status: 'stale' }),
      members: [member('a', { kind: 'waiting' })],
    })
    expect(textOf(unbuilt, 'data-index-status')).toBe('Noch nicht aufgebaut')
    expect(textOf(unbuilt, 'data-index-says')).toBe('Der Index ist noch nicht aufgebaut. Der Agent findet darin noch nichts.')

    const stale = sheet({ index: index({ status: 'stale' }) })
    expect(textOf(stale, 'data-index-status')).toBe('Nicht aktuell')
    expect(textOf(stale, 'data-index-says')).toContain('Aktualisiere den Index, damit der Agent den neuen Stand findet.')
    expect(textOf(stale, 'data-index-main')).toBe('Aktualisieren')
    expect(tag(stale, 'data-index-main')).toContain('data-index-main="next"')

    const empty = sheet({ index: index({ members: [] }), members: [] })
    expect(textOf(empty, 'data-index-status')).toBe('Leer')
    expect(textOf(empty, 'data-index-says'))
      .toBe('Der Index enthält noch keine Datei. Füge Dateien hinzu, damit der Agent hier etwas findet.')
    // The sentence says it; no list and no second "nothing here" follow.
    expect(empty).not.toContain('data-index-files=')
    expect(textOf(empty, 'data-index-part="files"')).toBe('Enthält · 0 Dateien hinzufügen')
    // What is to be done there is to add files; the foot's button is not it.
    expect(tag(empty, 'data-index-main')).toContain('data-index-main="quiet"')
  })

  it('shows a failed build with what the server said and offers to try again', () => {
    const markup = sheet({ index: index({ lastError: 'embedding provider said 500', status: 'error' }) })
    expect(textOf(markup, 'data-index-status')).toBe('Gescheitert')
    expect(textOf(markup, 'data-index-notice="failed"')).toBe('embedding provider said 500')
    // The foot names the state; the band has no line for a name of its own.
    const band = markup.slice(markup.indexOf('data-index-notice="failed"'))
    expect(band.slice(0, band.indexOf('embedding provider said 500'))).not.toContain('t-label')
    expect(textOf(markup, 'data-index-main')).toBe('Erneut versuchen')
    expect(tag(markup, 'data-index-main')).toContain('data-index-main="next"')

    const silent = sheet({ index: index({ lastError: null, status: 'error' }) })
    expect(textOf(silent, 'data-index-notice="failed"')).toBe('Der Aufbau ist gescheitert.')
  })

  it('shows what a person did that failed, with the way to try the deletion again', () => {
    const plain = sheet({ actionError: 'Server sagt nein' })
    expect(textOf(plain, 'data-index-notice="action"')).toBe('Server sagt nein')
    expect(plain).not.toContain('data-index-retry-delete')

    const retry = sheet({ actionError: 'Server sagt nein', onRetryDelete: () => undefined })
    expect(textOf(retry, 'data-index-retry-delete')).toBe('Erneut versuchen')
  })
})

describe('a build in the sheet of its index', () => {
  const building = (live: IndexingJobLive, over: Over = {}) => sheet({ index: index({ status: 'indexing' }), live, ...over })

  it('shows how far it has come, the file it works on and the way to cancel, and no other thing to do', () => {
    const markup = building(job({ currentDocumentTitle: 'Ein sehr langer Titel.pdf' }))
    expect(textOf(markup, 'data-index-status')).toBe('Wird aufgebaut')
    expect(tag(markup, 'data-index-status')).toContain('data-state-tone="running"')
    expect(textOf(markup, 'data-index-progress')).toBe('2 von 5')
    expect(tag(markup, 'data-build-share')).toContain('--meter-share:0.4')
    expect(textOf(markup, 'data-index-current')).toBe('Ein sehr langer Titel.pdf')
    // The name of the file gives way; the numbers beside it keep their width.
    expect(tag(markup, 'data-index-current')).toContain('truncate')
    expect(tag(markup, 'data-index-progress')).toContain('shrink-0')
    // The foot's one action cancels the build; nothing else is on offer.
    expect(textOf(markup, 'data-index-cancel')).toBe('Aufbau abbrechen')
    expect(markup.indexOf('data-index-cancel')).toBeGreaterThan(markup.indexOf('</div><footer'))
    expect(markup).not.toContain('data-index-main')
  })

  it('shows the stage where the server names one', () => {
    const markup = building(job({ phase: 'embedding' }))
    expect(tag(markup, 'data-build-stages')).toContain('data-build-stages="embed"')
    expect(textOf(markup, 'data-index-progress')).toBe('Einbetten · 2 von 5')
    expect(markup).not.toContain('data-build-share')
  })

  it('says its place while it waits in the queue, without a line', () => {
    const markup = building(job({ queuePosition: 2, status: 'queued' }))
    expect(textOf(markup, 'data-index-status')).toBe('In der Warteschlange')
    expect(textOf(markup, 'data-index-progress')).toBe('Platz 2')
    expect(markup).not.toContain('data-build-share')
    expect(markup).not.toContain('data-build-stages')
  })

  it.each([
    [true, 'schreibt zu jedem den Kontext', 'schreibt dieser Server nicht'],
    [false, 'Kontext zu den Abschnitten schreibt dieser Server nicht', 'schreibt zu jedem den Kontext'],
    [null, 'bereitet jede Datei vor', 'Kontext'],
  ])('says how long a first build takes, by what the server does (context: %s)', (enabled, expected, rejected) => {
    const markup = building(job({ source: 'build' }), { contextualRetrievalEnabled: enabled })
    expect(textOf(markup, 'data-index-duration')).toContain(expected)
    expect(textOf(markup, 'data-index-duration')).not.toContain(rejected)
    // A job the server runs by itself needs no such hint.
    expect(building(job(), { contextualRetrievalEnabled: enabled })).not.toContain('data-index-duration')
  })
})

describe('a paused build in the sheet of its index', () => {
  const pausedSheet = (live: IndexingJobLive, over: Over = {}) => sheet({ index: index({ status: 'indexing' }), live, ...over })

  it('names what it waits for, the next try, where it stands, and both ways on', () => {
    const markup = pausedSheet(pausedJob())
    const band = textOf(markup, 'data-index-notice="paused"')
    expect(textOf(markup, 'data-index-status')).toBe('Angehalten')
    expect(tag(markup, 'data-index-status')).toContain('data-state-tone="attention"')
    expect(band).toContain('Aufbau angehalten')
    expect(band).toContain('Der Anbieter, der den Kontext zu den Abschnitten schreibt, ist gestört.')
    expect(textOf(markup, 'data-index-next-try')).toBe(`Der Server versucht es um ${planTime} wieder (Versuch 2 von 5).`)
    // The pause names its phase in words, never by the server's name.
    expect(textOf(markup, 'data-index-pause-place')).toBe('Kontext · Teil 7 von 18 · Der Stand davor gilt weiter')
    expect(text(markup)).not.toContain('contextualization')
    expect(textOf(markup, 'data-index-main')).toBe('Fortsetzen')
    expect(disabled(markup, 'data-index-main')).toBe(false)
    expect(textOf(markup, 'data-index-resume-raw')).toBe('Ohne Kontext neu aufbauen')
    expect(textOf(markup, 'data-index-cancel')).toBe('Aufbau abbrechen')
    // Nothing moves while it is paused.
    expect(markup).not.toContain('data-build-share')
    expect(markup).not.toContain('data-state-tone="running"')
  })

  it('offers no build without context where context is not what failed', () => {
    const markup = pausedSheet(pausedJob({ pauseErrorType: 'vector_store_unavailable' }))
    expect(textOf(markup, 'data-index-notice="paused"')).toContain('Der Speicher des Wissens ist gerade nicht erreichbar.')
    expect(textOf(markup, 'data-index-main')).toBe('Fortsetzen')
    expect(markup).not.toContain('data-index-resume-raw')
    expect(text(markup)).not.toContain('Ohne Kontext neu aufbauen')
  })

  it('offers it for a pause that waits for a check', () => {
    const markup = pausedSheet(pausedJob({ pauseErrorType: 'validation_failed', status: 'paused_validation' }))
    expect(textOf(markup, 'data-index-notice="paused"')).toContain('Aufbau bei der Prüfung angehalten')
    expect(markup).toContain('data-index-resume-raw')
    // Only a pause for a dependency plans a try of its own.
    expect(markup).not.toContain('data-index-next-try')
  })

  it('names an ended streak and leaves the decision to a person', () => {
    const markup = pausedSheet(pausedJob({ autoResume: { attempts: 5, max: 5, next_at: null, stopped: 'exhausted' } }))
    expect(textOf(markup, 'data-index-next-try'))
      .toBe('Nach Versuch 5 von 5 ging es nicht weiter; der Server versucht es nicht mehr von selbst. Setze den Aufbau selbst fort oder brich ihn ab.')
  })

  it('leaves the decision to a person as well where the one who started the build has lost access', () => {
    const markup = pausedSheet(pausedJob({ autoResume: { attempts: 2, max: 5, next_at: null, stopped: 'access' } }))
    expect(textOf(markup, 'data-index-next-try'))
      .toBe('Der Server versucht es nicht mehr von selbst: Wer den Aufbau gestartet hat, hat keinen Zugriff mehr. Setze den Aufbau selbst fort oder brich ihn ab.')
  })

  it('advises no continuing where the server cannot take the build up again', () => {
    const markup = pausedSheet(pausedJob({ autoResume: { attempts: 2, max: 5, next_at: null, stopped: 'unavailable' } }))
    expect(textOf(markup, 'data-index-next-try'))
      .toBe('Der Server kann diesen Aufbau nicht wieder aufnehmen. Brich ihn ab und baue den Index neu auf.')
  })

  it('never shows a planned time that has passed', () => {
    const markup = pausedSheet(pausedJob({ autoResume: { attempts: 1, max: 5, next_at: PLAN_AT_SECONDS - 7200, stopped: null } }))
    expect(textOf(markup, 'data-index-next-try')).toBe('Der Server versucht es gleich wieder (Versuch 2 von 5).')
  })

  it('continues all paused files of a first build with one word', () => {
    const markup = pausedSheet(pausedJob({
      memberProgress: {
        a: { jobId: 'j-a', status: 'paused_dependency' },
        b: { jobId: 'j-b', status: 'paused_validation' },
        c: { jobId: 'j-c', status: 'running' },
      } as IndexingJobLive['memberProgress'],
      source: 'build',
    }))
    expect(textOf(markup, 'data-index-main')).toBe('Alle fortsetzen (2)')
    expect(textOf(markup, 'data-index-notice="paused"')).toContain('(2 Dateien angehalten)')
  })

  it('says that a request to continue waits for its answer, and takes no second one', () => {
    const resume = pausedSheet(pausedJob(), { recoveryPending: 'resume' })
    expect(textOf(resume, 'data-index-main')).toBe('Fortsetzen wird bestätigt…')
    expect(disabled(resume, 'data-index-main')).toBe(true)
    expect(disabled(resume, 'data-index-resume-raw')).toBe(true)
    expect(disabled(resume, 'data-index-cancel')).toBe(true)

    const raw = pausedSheet(pausedJob(), { recoveryPending: 'raw' })
    expect(textOf(raw, 'data-index-resume-raw')).toBe('Neuaufbau wird bestätigt…')
    expect(disabled(raw, 'data-index-main')).toBe(true)
  })
})

describe('what stands against building an index', () => {
  const quota: EmbeddingQuota = { exhausted: true, limit: 1000, periodStart: 0, resetAt: 1_798_761_600, used: 1000 }

  it('names knowledge that is switched off and builds nothing', () => {
    const markup = sheet({
      index: index({ members: [{ fileId: 'a', state: 'pending' }] as VectorIndexRecord['members'], status: 'stale' }),
      members: [member('a', { kind: 'waiting' })],
      serverBacked: false,
      unavailableReason: 'operator_disabled',
    })
    const band = textOf(markup, 'data-index-notice="read-only"')
    expect(band).toContain('Wissen abgeschaltet')
    expect(band).toContain('Das Wissen ist auf diesem Server abgeschaltet.')
    expect(disabled(markup, 'data-index-main')).toBe(true)
    expect(disabled(markup, 'data-index-add')).toBe(true)
    expect(disabled(markup, 'data-index-model')).toBe(true)
    expect(textOf(markup, 'data-fact="built"')).toBe('Wissen abgeschaltet')
    expect(text(markup)).not.toContain('Vorführung')
  })

  it('names a store of the knowledge that does not answer and builds nothing', () => {
    const markup = sheet({ serverBacked: false, unavailableReason: 'store_unreachable' })
    const band = textOf(markup, 'data-index-notice="read-only"')
    expect(band).toContain('Speicher des Wissens nicht erreichbar')
    expect(band).toContain('Der Speicher des Wissens antwortet gerade nicht.')
    expect(disabled(markup, 'data-index-main')).toBe(true)
  })

  it('keeps building as a demonstration where there is no server', () => {
    const markup = sheet({ serverBacked: false })
    expect(markup).not.toContain('data-index-notice')
    expect(textOf(markup, 'data-fact="built"')).toBe('Vorführung ohne Server')
    expect(disabled(markup, 'data-index-main')).toBe(false)
    expect(disabled(markup, 'data-index-add')).toBe(false)
  })

  it('blocks a build on a server whose quota for embeddings is used up, with the day it comes back', () => {
    const markup = sheet({ embeddingQuota: quota })
    expect(textOf(markup, 'data-index-notice="quota"')).toMatch(/^Das Kontingent für Einbettungen ist erschöpft\. Am \d+\. \S+ beginnt es neu\./)
    expect(disabled(markup, 'data-index-main')).toBe(true)
    // A demonstration embeds nothing on a server; a paused build may go on.
    expect(disabled(sheet({ embeddingQuota: quota, serverBacked: false }), 'data-index-main')).toBe(false)
    const paused = sheet({ embeddingQuota: quota, index: index({ status: 'indexing' }), live: pausedJob() })
    expect(disabled(paused, 'data-index-main')).toBe(false)
  })

  it('takes no action while the index is being deleted', () => {
    const markup = sheet({ deleting: true })
    expect(textOf(markup, 'data-index-status')).toBe('Wird gelöscht')
    expect(disabled(markup, 'data-index-main')).toBe(true)
    expect(disabled(markup, 'data-index-model')).toBe(true)
  })
})

describe('how an index is built, in its sheet', () => {
  it('names the model, its dimensions, the sections as an estimate and where it is built', () => {
    const markup = sheet({ sections: 1234, serverFeatureLabels: ['Hybrid-Suche', 'Reranking'] })
    expect(textOf(markup, 'data-index-model')).toContain('Embedding 3 small')
    expect(disabled(markup, 'data-index-model')).toBe(false)
    expect(markup).not.toContain('data-index-model-fixed')
    expect(textOf(markup, 'data-fact="dimensions"')).toBe('1.536')
    expect(textOf(markup, 'data-fact="sections"')).toBe('etwa 1.234 Geschätzt aus Seiten und Größe der Dateien; der Server zählt genau.')
    expect(textOf(markup, 'data-fact="built"')).toBe('Auf dem Server Der Server nutzt dazu: Hybrid-Suche, Reranking')
  })

  it('estimates no sections before the first file is taken in', () => {
    // While an index is built for the first time nothing is taken in yet:
    // "about 0, estimated from pages and size" would say something else.
    expect(textOf(sheet({ sections: 0 }), 'data-fact="sections"')).toBe('noch keine')
    expect(textOf(sheet({ sections: 1 }), 'data-fact="sections"')).toMatch(/^etwa 1 Geschätzt/)
  })

  it('fixes the model once the index lies on the server, and says why', () => {
    const markup = sheet({ index: index({ serverCollectionId: 'collection-1' }) })
    expect(disabled(markup, 'data-index-model')).toBe(true)
    expect(textOf(markup, 'data-index-model-fixed')).toContain('Für ein anderes Modell legst du einen neuen Index an.')
  })

  it('shows a model the list does not know by its id', () => {
    const markup = sheet({ embedModels: [] })
    expect(textOf(markup, 'data-index-model')).toContain('text-embedding-3-small')
  })

  it('lists the last builds with how each ended, and no part where there was none', () => {
    expect(sheet()).not.toContain('data-index-part="history"')
    const markup = sheet({
      index: index({
        history: [
          { durationMs: 65_000, finishedAt: '2026-07-22T08:01:05.000Z', result: 'ok', startedAt: '2026-07-22T08:00:00.000Z' },
          { durationMs: 2_000, finishedAt: '2026-07-21T08:00:02.000Z', result: 'error', startedAt: '2026-07-21T08:00:00.000Z' },
          { durationMs: 2_000, finishedAt: '2026-07-20T08:00:02.000Z', result: 'cancelled', startedAt: '2026-07-20T08:00:00.000Z' },
        ] as VectorIndexRecord['history'],
      }),
    })
    const results = [...markup.matchAll(/data-history-result="([a-z]+)" data-state-tone="([a-z]+)"|data-state-tone="([a-z]+)"[^>]*data-history-result="([a-z]+)"/g)]
      .map((match) => `${match[1] ?? match[4]}:${match[2] ?? match[3]}`)
    // Green where it was built, yellow where it failed; a build a person
    // cancelled rests.
    expect(results).toEqual(['ok:done', 'error:attention'])
    expect(tag(markup, 'data-history-result="cancelled"')).not.toContain('data-state-tone')
    const said = [...markup.matchAll(/data-history-result="[a-z]+"[^>]*>([^<]+)</g)].map((match) => match[1])
    expect(said).toEqual(['Aufgebaut', 'Gescheitert', 'Abgebrochen'])
    expect(textOf(markup, 'data-index-history')).toContain('lief 1:05')
  })
})

describe('the files of an index in its sheet', () => {
  const rowsOf = (markup: string) => [...markup.matchAll(/data-index-file="([a-z0-9-]+)"/g)].map((match) => match[1])

  it('lists first the files that are not taken in, each with its state and without its short name', () => {
    const markup = sheet({
      members: [member('a'), member('b', { kind: 'waiting' }), member('d'), member('c', { kind: 'no-text' })],
    })
    expect(textOf(markup, 'data-index-part="files"')).toMatch(/^Enthält · 4 /)
    expect(rowsOf(markup)).toEqual(['b', 'c', 'a', 'd'])
    // The short name stands in the file's sheet, not in the index's list.
    expect(text(markup)).not.toContain('@files:')
    const states = [...markup.matchAll(/data-member-state="([a-z-]+)"/g)].map((match) => match[1])
    expect(states).toEqual(['waiting', 'no-text', 'in', 'in'])
    // No row is open until a person opens one.
    expect(markup).not.toContain('data-index-file-detail')
  })

  it('shows a short list whole, without a search and without a way to more', () => {
    const markup = sheet({ members: Array.from({ length: 8 }, (_, position) => member(`f${position}`)) })
    expect(rowsOf(markup)).toHaveLength(8)
    expect(markup).not.toContain('In diesem Index suchen')
    expect(markup).not.toContain('data-index-all')
  })

  it('shows the beginning of a long list, with a search of its own and the way to all of it', () => {
    const files = Array.from({ length: 12 }, (_, position) => member(`f${position}`))
    // The file that waits stands last in the index and first in the list.
    files[11] = member('late', { kind: 'waiting' })
    const markup = sheet({ members: files })
    expect(rowsOf(markup)).toEqual(['late', 'f0', 'f1', 'f2', 'f3', 'f4', 'f5', 'f6'])
    expect(markup).toContain('In diesem Index suchen')
    expect(textOf(markup, 'data-index-all')).toBe('Alle 12 zeigen')
    expect(tag(markup, 'data-index-all')).toContain('aria-expanded="false"')
  })

})

describe('adding files to an index in its sheet', () => {
  const library = (...ids: string[]) => ({
    files: ids.map((id) => asset({ fileName: `${id}.pdf`, id, label: id, sectionId: 's1' })),
    groups: [],
    sections: [{ id: 's1', title: 'Recht' }],
  })

  it('shows the choice in the place of what the sheet says about the index, under the same head', () => {
    const markup = sheet({ adding: true, choice: library('a', 'neu') })
    expect(textOf(markup, 'data-index-adding')).toMatch(/^Dateien hinzufügen/)
    expect(markup).toContain('>Verträge</h2>')
    expect(markup).not.toContain('data-index-part')
    expect(markup).not.toContain('data-index-status')
    expect(markup).not.toContain('data-index-main')
    // The file the index holds is not on offer.
    expect([...markup.matchAll(/data-choice-file="([a-z0-9]+)"/g)].map((match) => match[1])).toEqual(['neu'])
    // The foot leads out, and adds only once something is chosen.
    expect(textOf(markup, 'data-index-add-cancel')).toBe('Abbrechen')
    expect(textOf(markup, 'data-index-add-confirm')).toBe('Hinzufügen')
    expect(disabled(markup, 'data-index-add-confirm')).toBe(true)
  })

  it('says why there is nothing to choose: every file is in, or there is none', () => {
    const allIn = sheet({ adding: true, choice: library('a') })
    expect(textOf(allIn, 'data-choice-empty')).toBe('Alle deine Dateien sind schon in diesem Index.')
    expect(allIn).not.toContain('data-choice-list')
    const none = sheet({ adding: true, choice: library() })
    expect(textOf(none, 'data-choice-empty')).toBe('Du hast noch keine Dateien. Lade welche hoch.')
  })

  it('offers to upload a new file only where the place can take one', () => {
    expect(sheet({ adding: true, choice: library('neu') })).not.toContain('data-choice-upload')
    const markup = sheet({ adding: true, choice: library('neu'), onUpload: () => undefined })
    expect(textOf(markup, 'data-choice-upload')).toBe('Neue Datei hochladen')
  })
})

describe('a file of an index as a row', () => {
  type RowOver = Partial<ComponentProps<typeof IndexMemberRow>>
  const none = () => undefined
  function row(condition: MemberCondition, over: RowOver = {}): string {
    return renderToStaticMarkup(
      <LocaleProvider initialLocale="de">
        <TooltipProvider>
          <DataList columns={{ narrow: '1fr auto', roomy: '1fr auto', wide: '1fr auto' }} label="Dateien">
            <DataListBody>
              <IndexMemberRow
                detailId="detail"
                entry={{ asset: asset(), condition, place: 'Recht' }}
                indexing={false}
                onIndex={none}
                onRemove={none}
                onRetryRemoval={none}
                onToggle={none}
                open
                {...over}
              />
            </DataListBody>
          </DataList>
        </TooltipProvider>
      </LocaleProvider>,
    )
  }
  const state = (markup: string) => `${textOf(markup, 'data-member-state')}|${tag(markup, 'data-member-state').match(/data-state-tone="([a-z]+)"/)?.[1] ?? 'rest'}`

  it.each<[MemberCondition, string]>([
    [{ kind: 'in', withoutContext: 0 }, 'Aufgenommen|done'],
    [{ kind: 'waiting' }, 'Vorgemerkt|rest'],
    [{ kind: 'no-text' }, 'Kein Text|attention'],
    [{ kind: 'running' }, 'Wird aufgenommen|running'],
    [{ kind: 'queued', position: 3 }, 'Warteschlange|rest'],
    [{ kind: 'paused', validation: false }, 'Angehalten|attention'],
    [{ kind: 'paused', validation: true }, 'Prüfung nötig|attention'],
    [{ kind: 'reconciling' }, 'Wird abgeglichen|running'],
    [{ kind: 'detaching' }, 'Wird entfernt|running'],
    [{ error: null, kind: 'remove-failed' }, 'Entfernen gescheitert|attention'],
    [{ error: null, kind: 'remove-blocked' }, 'Entfernen gesperrt|attention'],
    [{ batch: 3, batches: 12, kind: 'working', phase: 'context' }, 'Kontext 3/12|running'],
    [{ batch: 0, batches: 0, kind: 'working', phase: 'context' }, 'Kontext|running'],
    [{ batch: 2, batches: 4, kind: 'working', phase: 'embedding' }, 'Einbetten 2/4|running'],
    [{ batch: 0, batches: 0, kind: 'working', phase: 'embedding-wait' }, 'Wartet auf den Anbieter|running'],
    [{ batch: 0, batches: 0, kind: 'working', phase: 'checking' }, 'Prüfen|running'],
    [{ batch: 0, batches: 0, kind: 'working', phase: 'publishing' }, 'Veröffentlichen|running'],
    [{ batch: 0, batches: 0, kind: 'working', phase: 'preparing' }, 'Vorbereiten|running'],
    [{ batch: 0, batches: 0, kind: 'working', phase: 'cancelling' }, 'Wird abgebrochen|running'],
  ])('says %o as a word in its tone', (condition, expected) => {
    expect(state(row(condition, { open: false }))).toBe(expected)
  })

  it('shows nothing below a closed row', () => {
    const markup = row({ kind: 'waiting' }, { open: false })
    expect(markup).not.toContain('data-index-file-detail')
    expect(tag(markup, 'aria-expanded')).toContain('aria-expanded="false"')
  })

  it('shows where a file taken in lies, its size and its sections, and offers to remove it', () => {
    const markup = row({ kind: 'in', withoutContext: 0 })
    const detail = textOf(markup, 'data-index-file-detail')
    expect(detail).toContain('Sammlung Recht')
    expect(detail).toContain('Abschnitte etwa 10')
    expect(markup).not.toContain('data-member-meaning')
    expect(textOf(markup, 'data-member-remove')).toBe('Aus dem Index entfernen')
    expect(markup).not.toContain('data-member-index')
    expect(tag(markup, 'aria-expanded')).toContain('aria-controls="detail"')
  })

  it.each([
    [1, 'Für 1 Abschnitt hat der Inhaltsfilter'],
    [4, 'Für 4 Abschnitte hat der Inhaltsfilter'],
  ])('counts %i sections without context on the row and says what they mean in the open row', (count, expected) => {
    const markup = row({ kind: 'in', withoutContext: count })
    expect(textOf(markup, 'data-member-state')).toBe(`Aufgenommen · ${count} ohne Kontext`)
    expect(textOf(markup, 'data-member-meaning')).toContain(expected)
    expect(row({ kind: 'in', withoutContext: 0 })).not.toContain('data-member-without-context')
  })

  it('offers to take a waiting file in by itself, where the index can and no build runs', () => {
    const markup = row({ kind: 'waiting' })
    expect(textOf(markup, 'data-member-meaning')).toBe('Noch nicht aufgenommen. Der Agent findet die Datei erst danach.')
    expect(textOf(markup, 'data-member-index')).toBe('Jetzt aufnehmen')
    expect(textOf(markup, 'data-index-file-detail')).not.toContain('Abschnitte')
    expect(row({ kind: 'waiting' }, { onIndex: undefined })).not.toContain('data-member-index')
    expect(row({ kind: 'waiting' }, { indexing: true })).not.toContain('data-member-index')
  })

  it('keeps a file in the index while a build runs', () => {
    const markup = row({ kind: 'running' }, { indexing: true })
    expect(disabled(markup, 'data-member-remove')).toBe(true)
    expect(disabled(row({ kind: 'in', withoutContext: 0 }), 'data-member-remove')).toBe(false)
  })

  it('offers nothing while a file is on its way out', () => {
    for (const condition of [{ kind: 'detaching' }, { kind: 'reconciling' }] as MemberCondition[]) {
      const markup = row(condition)
      expect(markup).not.toContain('data-member-remove')
      expect(markup).not.toContain('data-member-retry')
    }
    expect(textOf(row({ kind: 'detaching' }), 'data-member-meaning')).toBe('Aus der Suche genommen; das Löschen läuft.')
  })

  it('says why a removal is stuck and offers to try it again', () => {
    const failed = row({ error: 'Server 503', kind: 'remove-failed' })
    expect(textOf(failed, 'data-member-meaning')).toBe('Server 503')
    expect(textOf(failed, 'data-member-retry')).toBe('Erneut entfernen')
    expect(failed).not.toContain('data-member-remove')
    expect(textOf(row({ error: null, kind: 'remove-failed' }), 'data-member-meaning')).toBe('Löschen fehlgeschlagen')
    expect(textOf(row({ error: null, kind: 'remove-blocked' }), 'data-member-meaning'))
      .toContain('Aktualisiere den Index und entferne sie danach.')
  })

  it('says where a file waits in the queue', () => {
    expect(textOf(row({ kind: 'queued', position: 3 }), 'data-member-meaning'))
      .toBe('Wartet auf einen freien Platz auf dem Server, an Stelle 3.')
    expect(textOf(row({ kind: 'queued', position: null }), 'data-member-meaning'))
      .toBe('Wartet auf einen freien Platz auf dem Server.')
  })

  it('says what a file without text means', () => {
    expect(textOf(row({ kind: 'no-text' }), 'data-member-meaning'))
      .toBe('Aus dieser Datei wurde kein Text gelesen. Über das Wissen findet der Agent sie nicht.')
  })
})
