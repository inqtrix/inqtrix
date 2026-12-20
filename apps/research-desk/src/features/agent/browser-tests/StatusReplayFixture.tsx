import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { Button } from '@/components/ui/button'
import type { AgentToolManifestEntry, AlgorithmManifestEntry, RunEventCatalogEntry } from '@/features/researchRuns'
import { LocaleProvider, useLocale } from '@/i18n/LocaleProvider'
import { applyRunEnvelope } from '../events'
import { agentRunFromSummary, draftRevisionToRead, withAnswerDraftText, type AgentRunRecord } from '../model'
import { registerEventCatalog } from '../presentation/eventRenderers'
import { registerOperationDescriptors } from '../presentation/operationDescriptors'
import { registerWorkflowPhases } from '../presentation/phaseChecklist'
import { AgentRunTurn, type AgentTimelineActions } from '../timeline/AgentTimeline'
import published from '../../../../../../tests/fixtures/registry_manifest.json?raw'
import { replaySteps, type ReplayStep, type RunRecording } from './statusReplay'
import '@/styles/globals.css'

/**
 * The status replay: a recorded run, played through the desk's one reducer
 * (`applyRunEnvelope`) into its real transcript, without a model or a server.
 *
 * The recordings are synthetic copies of real runs
 * (`browser-tests/fixtures/status-replay/`, made by `statusReplayCorpus.ts`):
 * the stream as the browser got it, the live text and the progress among it,
 * and the events the run stored. The page hands the reducer each step at the
 * server time the browser got it (`statusReplay.ts`), at the speed the address
 * asks for (`?case=<name>&speed=10`). The page's clock is the server's clock
 * of the recording at that speed, so the run's clock and the age of its newest
 * update read as they read live. `&stall=<seconds>` lets the stream stand still
 * from that second of the recording on, as after a crashed worker: no later
 * step comes, the replay never ends, and the page's clock goes on.
 *
 * What the desk would read once the events ask for it, the page reads from the
 * recording: the text the model wrote is the draft the run names and, once
 * published, the answer. The rows of approvals and questions and the documents
 * are not recorded and stay unread.
 *
 * The probe (`window.__statusReplay`) proves the replay itself: every frame and
 * event it handed to the reducer, in order, with the server time it handed it
 * at, and the same counted by type (`browser-tests/statusReplay.spec.ts`).
 */

/** What the replay handed to the reducer. */
type ReplayProbe = {
  state: 'loading' | 'playing' | 'done'
  /** Each frame and event in order: its type, the server time it was handed
   * at, and for a stored event its sequence and creation time. */
  applied: { type: string; at: number; sequence?: number; createdAt?: number }[]
  /** The same, counted by type. */
  counts: Record<string, number>
  /** The record at the end: the events it counted as unknown, and its rows. */
  unknownEvents?: number
  rows?: [kind: string, labelKey: string][]
}

declare global {
  interface Window {
    __statusReplay?: ReplayProbe
  }
}

// The run shows as the desk shows it: through what the server publishes with
// its capabilities, here its snapshot.
const manifest = JSON.parse(published) as {
  algorithms: AlgorithmManifestEntry[]
  events: RunEventCatalogEntry[]
  tools: AgentToolManifestEntry[]
}
registerOperationDescriptors(manifest.tools)
registerEventCatalog(manifest.events)
registerWorkflowPhases(manifest.algorithms)

const RECORDINGS = Object.fromEntries(Object.entries(
  import.meta.glob<string>('../../../../browser-tests/fixtures/status-replay/*.json', { import: 'default', query: '?raw' }),
).map(([path, load]) => [path.slice(path.lastIndexOf('/') + 1, -'.json'.length), load]))
const NAMES = Object.keys(RECORDINGS).sort()
const ADDRESS = new URLSearchParams(window.location.search)
const NAME = NAMES.includes(ADDRESS.get('case') ?? '') ? ADDRESS.get('case') ?? '' : NAMES[0]
const SPEED = Number(ADDRESS.get('speed')) > 0 ? Number(ADDRESS.get('speed')) : 1
const STALL = Number(ADDRESS.get('stall')) > 0 ? Number(ADDRESS.get('stall')) : Infinity

const probe: ReplayProbe = { applied: [], counts: {}, state: 'loading' }
window.__statusReplay = probe

/** The run as the desk holds it before its stream brings anything. */
function queuedRun(recording: RunRecording): AgentRunRecord {
  const createdAt = recording.events[recording.run]?.[0]?.created_at ?? 0
  return agentRunFromSummary({
    run_id: recording.run, question: `Aufgezeichneter Lauf „${recording.fall}“`,
    access: { mode: 'owner' }, mode: 'agent_kernel', kind: 'agent', stack: 'default',
    status: 'queued', agent_overrides: { autonomy: 'balanced' },
    created_at: createdAt, started_at: null, finished_at: null, elapsed_seconds: null,
    queue_position: null, snapshot: {}, error: null, events_url: '',
  })
}

/** What the desk's reads bring back once the run's events ask for them: the
 * text the model wrote, as the draft the run names and as its published answer. */
function withServerReads(run: AgentRunRecord): AgentRunRecord {
  const message = run.liveAnswer?.message
  const written = (message?.outcome === 'tool_call' ? undefined : message?.text) ?? run.answerDraft?.markdown
  if (!written) return run
  const draft = draftRevisionToRead(run)
  const read = draft ? withAnswerDraftText(run, draft.revision, written) : run
  const answerId = read.artifactOrder.find((id) => read.artifacts[id]?.kind === 'answer')
  const answer = answerId ? read.artifacts[answerId] : undefined
  if (!answerId || answer?.status !== 'ready' || answer.publicationNeedsReconcile !== true) return read
  return {
    ...read,
    artifacts: { ...read.artifacts, [answerId]: { ...answer, contentMarkdown: written, publicationNeedsReconcile: undefined } },
  }
}

function timelineActions(recording: RunRecording): AgentTimelineActions {
  const nothing = async () => undefined
  return {
    answerClarification: nothing, answerChildClarification: nothing, cancelChildRun: () => undefined,
    decideApproval: nothing, decideChildApproval: nothing, loadArtifactRevision: async () => ({ content_markdown: '' }),
    onCancelRun: () => undefined, onConfirmRestart: () => undefined, onDismissRestart: () => undefined,
    onOpenCanvas: () => undefined, onRestartRun: () => undefined, readRun: async () => ({}), restartNotice: null,
    // A run's stored events, as the server pages them after a sequence.
    readRunEvents: async (runId, after) => ({
      data: (recording.events[runId] ?? []).filter((event) => event.sequence > after),
    }),
  }
}

function Replay({ onDone, recording }: { onDone: () => void; recording: RunRecording }) {
  const [run, setRun] = useState(() => queuedRun(recording))
  const [actions] = useState(() => timelineActions(recording))
  // A review shows the draft as one under review: the run's workflow says so
  // where it reported a review phase.
  const reviewOwed = (recording.events[recording.run] ?? []).some((event) => event.data.phase_id === 'review')

  useEffect(() => {
    const steps = replaySteps(recording)
    const start = steps[0]?.at ?? 0
    // The page's clock from here on: the recording's server clock at the replay's speed.
    const pageNow = Date.now
    const begun = pageNow.call(Date)
    Date.now = () => start * 1000 + (pageNow.call(Date) - begun) * SPEED
    let record = queuedRun(recording)
    const play = (step: ReplayStep) => {
      if (step.at - start > STALL) return
      for (const event of step.events) {
        record = applyRunEnvelope(record, event, step.history
          ? { arrivedLive: false }
          : { arrivedLive: true, receivedAt: Date.now() / 1000 })
        probe.applied.push({
          type: event.type,
          at: Date.now() / 1000,
          ...(typeof event.sequence === 'number' ? { createdAt: event.created_at, sequence: event.sequence } : {}),
        })
        probe.counts[event.type] = (probe.counts[event.type] ?? 0) + 1
      }
      record = withServerReads(record)
      setRun(record)
    }
    const delay = (at: number) => Math.round(((at - start) * 1000) / SPEED)
    const timers = steps.map((step) => window.setTimeout(() => play(step), delay(step.at)))
    timers.push(window.setTimeout(() => {
      if ((steps.at(-1)?.at ?? start) - start > STALL) return
      probe.unknownEvents = record.unknownEvents ?? 0
      probe.rows = record.stepLog.map((entry) => [entry.kind, entry.labelKey ?? ''])
      probe.state = 'done'
      onDone()
    }, delay(steps.at(-1)?.at ?? start)))
    probe.state = 'playing'
    return () => {
      for (const timer of timers) window.clearTimeout(timer)
      Date.now = pageNow
    }
  }, [onDone, recording])

  return <AgentRunTurn actions={actions} reviewOwed={reviewOwed} run={run} />
}

function Fixture() {
  const { locale, setLocale } = useLocale()
  const [recording, setRecording] = useState<RunRecording | null>(null)
  const [state, setState] = useState(probe.state)
  const [onDone] = useState(() => () => setState('done'))
  useEffect(() => {
    void RECORDINGS[NAME]().then((text) => {
      setRecording(JSON.parse(text) as RunRecording)
      setState('playing')
    })
  }, [])
  const open = (name: string, speed: number) => {
    window.location.search = `?case=${name}&speed=${speed}`
  }
  return (
    <main className="min-h-screen bg-background text-foreground">
      <nav aria-label="Aufzeichnungen" className="flex flex-wrap gap-2 border-b border-border bg-surface p-3">
        {NAMES.map((name) => (
          <Button key={name} onClick={() => open(name, SPEED)} variant={name === NAME ? 'default' : 'outline'}>{name}</Button>
        ))}
        {[1, 10].map((speed) => (
          <Button key={speed} onClick={() => open(NAME, speed)} variant={speed === SPEED ? 'default' : 'outline'}>{`×${speed}`}</Button>
        ))}
        <Button onClick={() => setLocale(locale === 'de' ? 'en' : 'de')} variant="outline">{locale === 'de' ? 'EN' : 'DE'}</Button>
      </nav>
      <div className="mx-auto max-w-4xl px-4 py-6" data-replay-state={state} data-testid="status-replay">
        <p className="mb-5 t-hint text-muted-foreground">
          {`Aufzeichnung ${NAME} · Serverzeit ×${SPEED}${Number.isFinite(STALL) ? ` · steht ab ${STALL} s` : ''} · echte Komponenten · Platzhaltertext`}
        </p>
        {recording && <Replay onDone={onDone} recording={recording} />}
      </div>
    </main>
  )
}

const root = createRoot(document.getElementById('root')!)
root.render(<LocaleProvider><Fixture /></LocaleProvider>)
if (import.meta.hot) import.meta.hot.dispose(() => root.unmount())
