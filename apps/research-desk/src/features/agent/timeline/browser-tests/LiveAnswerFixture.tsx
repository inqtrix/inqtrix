import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { ANSWER_DELTA_TYPE } from '@/features/researchRuns/liveFrames'
import type { ResearchRunEvent } from '@/features/researchRuns/types'
import { createRunEventCoalescer } from '../../deltaCoalescer'
import { applyRunEnvelope } from '../../events'
import { agentRunFromSummary, type AgentRunRecord } from '../../model'
import { AgentRunTurn, type AgentTimelineActions } from '../AgentTimeline'
import '@/styles/globals.css'

/**
 * A run whose model writes its answer, through the desk's own coalescer,
 * reducer and transcript, without a model or a server. The page plays the
 * server: it sends the answer's frames one after another, and after a reload
 * it does what the server does for a stream that connects while the run
 * writes: the stored events as history, then the newest attempt from its
 * first frame on, then the frames still to come. Once the text is written the
 * draft stands while its review runs, then the published answer replaces it.
 */

const RUN_ID = 'fixture-live-answer'
const ANSWER = [
  'Die Kennzeichnungspflicht gilt ab August 2026. ',
  'Sie trifft Anbieter, deren Systeme Inhalte erzeugen, ',
  'und Betreiber, die solche Inhalte veröffentlichen. ',
  'Für Hochrisiko-Systeme kommen eine Konformitätsbewertung ',
  'und eine technische Dokumentation hinzu. ',
  'Kleine Anbieter bekommen Erleichterungen bei den Gebühren, ',
  'nicht aber bei den Pflichten selbst. ',
  'Die Aufsicht liegt bei den nationalen Behörden.',
]
/** The parts the server has sent; it survives a reload of the page, as the
 * run on the server would. */
const SENT_KEY = 'inqtrix.liveAnswerFixture.sent'
const PART_MS = 500

function answerFrame(ordinal: number): ResearchRunEvent {
  const offset = new TextEncoder().encode(ANSWER.slice(0, ordinal).join('')).byteLength
  return {
    type: ANSWER_DELTA_TYPE,
    run_id: RUN_ID,
    segment_id: 'seg_1',
    attempt: 1,
    data: {
      message: { message_id: 'msg_live_answer_1_3', attempt: 1 },
      ordinal,
      offset,
      delta: ANSWER[ordinal],
      after_sequence: 1,
      ...(ordinal === ANSWER.length - 1 ? { turn_outcome: 'answer' } : {}),
      received_at: Date.now() / 1000,
    },
  } as unknown as ResearchRunEvent
}

function row(sequence: number, type: string, data: Record<string, unknown> = {}, schemaVersion?: number): ResearchRunEvent {
  return {
    type,
    run_id: RUN_ID,
    sequence,
    created_at: Date.now() / 1000,
    ...(schemaVersion === undefined ? {} : { schema_version: schemaVersion }),
    data,
  }
}

function initialRun(): AgentRunRecord {
  const start = Date.now() / 1000 - 40
  return agentRunFromSummary({
    run_id: RUN_ID, question: 'Welche Pflichten bringt der EU AI Act für den Mittelstand?',
    access: { mode: 'owner' }, mode: 'agent_kernel', kind: 'agent', stack: 'default',
    status: 'running', agent_overrides: { autonomy: 'balanced', tier: 'gruendlich' },
    created_at: start, started_at: start, finished_at: null, elapsed_seconds: null,
    queue_position: null, snapshot: {}, error: null, events_url: '',
  })
}

const DRAFT_ROW = row(2, 'inqtrix.answer.draft', {
  artifact_id: 'answer', draft_id: 'drf_live_answer', markdown: ANSWER.join(''), reference_labels: [],
}, 1)

function Fixture() {
  const [run, setRun] = useState<AgentRunRecord>(initialRun)

  useEffect(() => {
    const apply = (event: ResearchRunEvent, arrivedLive: boolean) => setRun(
      (current) => applyRunEnvelope(current, event, { arrivedLive, receivedAt: Date.now() / 1000 }),
    )
    const coalescer = createRunEventCoalescer(ANSWER_DELTA_TYPE, (event) => apply(event, true))
    const sent = Number(window.sessionStorage.getItem(SENT_KEY) ?? '0')
    // The stored events as history, then the newest attempt from its first
    // frame on, as a stream that connects while the run writes gets them.
    apply(row(1, 'inqtrix.run.started'), false)
    for (let ordinal = 0; ordinal < Math.min(sent, ANSWER.length); ordinal += 1) coalescer.push(answerFrame(ordinal))
    let next = sent
    const timers: number[] = []
    const send = () => {
      if (next < ANSWER.length) {
        coalescer.push(answerFrame(next))
        next += 1
        window.sessionStorage.setItem(SENT_KEY, String(next))
        timers.push(window.setTimeout(send, PART_MS))
        return
      }
      // The text is written: the draft stands while the review runs, then
      // the published answer replaces it.
      coalescer.flush()
      apply(DRAFT_ROW, true)
      timers.push(window.setTimeout(() => {
        apply(row(3, 'inqtrix.answer.started', { artifact_id: 'answer', publication_id: 'pub_1', status: 'writing' }), true)
        apply(row(4, 'inqtrix.answer.ready', { artifact_id: 'answer', publication_id: 'pub_1' }), true)
        setRun((current) => ({
          ...current,
          artifacts: {
            ...current.artifacts,
            answer: {
              ...current.artifacts.answer,
              contentMarkdown: ANSWER.join(''),
              publicationNeedsReconcile: undefined,
              refs: [],
              status: 'ready',
            },
          },
        }))
        apply(row(5, 'inqtrix.run.completed'), true)
      }, 1_500))
    }
    timers.push(window.setTimeout(send, PART_MS))
    return () => {
      for (const timer of timers) window.clearTimeout(timer)
    }
  }, [])

  const actions: AgentTimelineActions = {
    onCancelRun: () => undefined, onRestartRun: () => undefined, restartNotice: null,
    onConfirmRestart: () => undefined, onDismissRestart: () => undefined, onOpenCanvas: () => undefined,
    answerClarification: async () => undefined, decideApproval: async () => undefined,
    answerChildClarification: async () => undefined, decideChildApproval: async () => undefined,
    cancelChildRun: () => undefined, readRun: async () => ({}), readRunEvents: async () => ({ data: [] }),
    loadArtifactRevision: async () => ({ content_markdown: '' }),
  }
  return (
    <main className="min-h-screen bg-background p-6 text-foreground">
      <AgentRunTurn actions={actions} reviewOwed run={run} />
    </main>
  )
}

const root = createRoot(document.getElementById('root')!)
root.render(<LocaleProvider><Fixture /></LocaleProvider>)
