import { useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import type { ResearchRunEvent } from '@/features/researchRuns'
import { Button } from '@/components/ui/button'
import { LocaleProvider, useLocale } from '@/i18n/LocaleProvider'
import { agentRunFromSummary, type AgentRunRecord, type AgentStepEntry } from '../../model'
import { applyRunEnvelope } from '../../events'
import { demoDocumentAnalysis, demoResearchSteps } from '../../demo'
import { demoBudget } from '../../budget/demo'
import { AgentRunTurn, type AgentTimelineActions } from '../AgentTimeline'
import { DEMO_OPERATION_DESCRIPTORS } from '../../demoOperationDescriptors'
import { registerOperationDescriptors } from '../../presentation/operationDescriptors'
import '@/styles/globals.css'

// The page shows its rows as the desk does: through the published descriptors.
registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS)

/** Controlled event states around the real transcript, without model or web calls. */
function initialRun(): AgentRunRecord {
  const start = Date.now() / 1000 - 92
  const run = agentRunFromSummary({
    run_id: 'fixture-agent', question: 'Vergleiche die vorhandenen Quellen und erstelle ein kurzes Memo mit offenen Punkten.',
    access: { mode: 'owner' }, mode: 'agent_kernel', kind: 'agent', stack: 'default',
    status: 'running', agent_overrides: { autonomy: 'balanced' },
    created_at: start, started_at: start, finished_at: null, elapsed_seconds: null,
    queue_position: null, snapshot: { current_node: 'agent_kernel' }, error: null,
    events_url: '',
  })
  run.phase = 'execution'
  run.todos = [
    { content: 'Auftrag und Ausgabeformat festlegen', status: 'completed' },
    { content: 'Quellen recherchieren', status: 'in_progress' },
    { content: 'Belege nachlesen und Memo formulieren', status: 'pending' },
  ]
  run.stepLog = [
    { kind: 'narration', seq: 1, at: start + 1, text: 'Ich vergleiche die Quellen und halte offene Punkte im Memo fest.' },
    { kind: 'activity', seq: 2, at: start + 2, activityOperationCode: 'run_web_research', detail: 'Quellen vergleichen und Aussagen belegen', activityKey: 'tool:research', status: 'completed' },
  ]
  run.children = {
    research: {
      childRunId: 'research', taskId: 'research', runStatus: 'completed', startedAt: start + 2, updatedAt: start + 80,
      snapshot: { current_node: 'answer', total_queries: 4 },
    },
  }
  return run
}

function readEntries(status: 'running' | 'completed'): AgentStepEntry[] {
  return ['Originaldefinition im Standard', 'Bedingungen und Ausnahmen in der Dokumentation', 'Anwendungsbeispiel des Herausgebers', 'Eine längere Quellenüberschrift, deren gesamter Inhalt auch auf schmalen Oberflächen lesbar und ohne horizontales Scrollen erreichbar bleiben muss', '{"query_id":"query_legacy"}'].map((detail, index) => ({
    kind: 'activity', seq: index + 3, at: Date.now() / 1000, activityOperationCode: 'read_evidence',
    activityKey: `tool:read-${index}`, invocationId: `read-${index}`, detail, status, arrivedLive: true,
  }))
}

function withAnswer(run: AgentRunRecord, writing: boolean, withSources = true): AgentRunRecord {
  return {
    ...run,
    artifactOrder: ['answer'],
    artifacts: {
      answer: {
        artifactId: 'answer', kind: 'answer', title: 'Antwort',
        status: writing ? 'writing' : 'ready', revision: 1, updatedBy: 'agent',
        createdAt: Date.now() / 1000, updatedAt: Date.now() / 1000,
        refsCount: withSources ? 1 : 0,
        contentMarkdown: 'Die vorhandenen Quellen sind verglichen. Die Aussagegrenzen bleiben im Ergebnis erkennbar.',
        refs: withSources ? [{ label: 'W1', url: 'https://example.org/source', title: 'Einordnung und Aussagegrenzen' }] : [],
      },
    },
  }
}

const MARKED_SENTENCE = 'Der Klimabonus sinkt 2026 auf 16 Prozent der förderfähigen Kosten.'
const MARK_NOTE = 'Nicht ausreichend belegt: W1 nennt den Klimabonus, aber keinen Prozentsatz.'
const FURTHER_SENTENCES = [
  'Die Grundförderung bleibt bei 30 Prozent der förderfähigen Kosten.',
  'Der Antrag läuft weiter über das Portal des Förderinstituts.',
  'Für Haushalte mit niedrigem Einkommen kann ein zusätzlicher Bonus greifen.',
  'Die förderfähigen Kosten sind je Wohneinheit gedeckelt.',
  'Ein Ergänzungskredit kann die Finanzierung abrunden.',
  'Die technischen Mindestanforderungen gelten unverändert.',
  'Anträge müssen vor Beginn der Maßnahme gestellt werden.',
  'Die Bewilligung folgt der Reihenfolge des Eingangs.',
]

/** A reviewed answer whose second sentence the review marked, long enough
 * that the end of the answer lies far below the mark. */
function withMarkedAnswer(run: AgentRunRecord, runId = run.runId): AgentRunRecord {
  const answered = withAnswer({
    ...run, runId, status: 'completed', phase: 'done', finishedAt: new Date().toISOString(), elapsedSeconds: 98,
    todos: run.todos?.map((todo) => ({ ...todo, status: 'completed' })),
  }, false)
  const answer = answered.artifacts.answer
  return {
    ...answered,
    artifacts: {
      ...answered.artifacts,
      answer: {
        ...answer,
        contentMarkdown: [
          `Die vorhandenen Quellen sind verglichen. ${MARKED_SENTENCE} [W1]`,
          ...FURTHER_SENTENCES.map((sentence) => `${sentence} [W1]`),
        ].join('\n\n'),
      },
    },
    outcome: {
      outcomeId: `${runId}:outcome`, final: 'completed', review: 'completed',
      summary: 'Geprüft · 9 Aussagen: 8 vom Anbieter zugeschrieben, 1 nicht ausreichend belegt',
      applied: 0, lines: [],
      marks: [{ outputId: 'chat', quote: `${MARKED_SENTENCE} [W1]`, state: 'insufficient', note: MARK_NOTE }],
    },
  }
}

function Fixture() {
  const { locale, setLocale } = useLocale()
  const [run, setRun] = useState(initialRun)
  const [second, setSecond] = useState<AgentRunRecord | null>(null)
  const [dark, setDark] = useState(true)
  const [notice, setNotice] = useState('')
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined)
  useEffect(() => { document.documentElement.classList.toggle('dark', dark) }, [dark])
  useEffect(() => () => clearTimeout(timer.current), [])
  function showSynthesis(loaded: boolean) {
    const record = withAnswer(initialRun(), false, false)
    record.status = 'completed'
    record.children = {}
    record.todos = []
    record.stepLog = [{ kind: 'narration', seq: 1, at: 1, text: 'Ich fasse das Gespräch zusammen.' }]
    record.snapshot = { execution: { source_policy: { web: 'disabled', knowledge: 'disabled' } } }
    record.artifacts.answer.contentMarkdown = loaded ? 'Das Budget beträgt jetzt **12.500 Euro**.' : undefined
    setRun(record)
  }
  function showReading(partial: boolean) {
    setNotice('')
    const record = initialRun()
    let seq = 2
    const steps = demoDocumentAnalysis(record.runId, () => ++seq)
    for (const step of partial ? steps : steps.slice(0, 2)) {
      for (const action of step.actions) {
        if (action.type !== 'appendApiRunEvent') continue
        const event = action.event
        if (partial && event.data.event_type === 'inqtrix.run.completed') {
          event.data.snapshot = { stop_reason: 'model_calls' }
        }
        Object.assign(record, applyRunEnvelope(record, event))
      }
    }
    setRun(record)
  }
  function reads() {
    clearTimeout(timer.current)
    setRun((current) => ({ ...current, status: 'running', stepLog: [...current.stepLog.slice(0, 2), ...readEntries('running')], activity: { kind: 'searching', detail: '', at: 1, operationCode: 'read_evidence', status: 'running' } }))
  }
  function settle(status: AgentRunRecord['status']) {
    setRun((current) => ({ ...current, status, finishedAt: new Date().toISOString(), elapsedSeconds: 98 }))
  }
  const stored = useRef<ResearchRunEvent[]>([])
  function showHistory(view: 'approval' | 'split' | 'displaced' | 'declined') {
    const record = initialRun()
    const events: Pick<ResearchRunEvent, 'type' | 'data' | 'schema_version'>[] = [
      { type: 'inqtrix.agent.tool.started', data: { tool: 'web_instant', tool_call_id: 'long', args_preview: 'Fachliteratur' } },
      { type: 'inqtrix.agent.approval.requested', data: { approval_id: 'request', kind: 'tool' } },
      { type: 'inqtrix.agent.approval.decided', data: { approval_id: 'request', status: 'approved' } },
    ]
    if (view === 'declined') {
      events.push(
        { type: 'inqtrix.agent.tool.finished', schema_version: 2, data: { tool: 'web_instant', invocation_id: 'long', outcome: 'declined' } },
        { type: 'inqtrix.agent.narration', data: { text: 'Ich nutze die vorliegenden Quellen.' } },
        { type: 'inqtrix.agent.narration', data: { text: 'Weitere Angaben fehlen.' } },
        { type: 'inqtrix.run.completed', data: {} },
      )
    } else if (view !== 'approval') {
      events.push({ type: 'inqtrix.agent.tool.finished', data: { tool: 'web_instant', tool_call_id: 'long', status: 'success' } })
      if (view === 'displaced') {
        events.push(
          { type: 'inqtrix.agent.tool.started', data: { tool: 'web_instant', tool_call_id: 'other', args_preview: 'Zweite Suche' } },
          { type: 'inqtrix.agent.tool.finished', data: { tool: 'web_instant', tool_call_id: 'other', status: 'success' } },
        )
      }
      events.push({ type: 'inqtrix.run.completed', data: {} })
    }
    stored.current = events.map((event, index) => ({
      ...event, run_id: record.runId, sequence: index + 1, created_at: Date.parse(record.createdAt) / 1000 + index + 1,
    }))
    // The smaller window evicts the request before the result, the larger one evicts both together.
    const options = { arrivedLive: false, stepLogLimit: view === 'displaced' ? 3 : 2 }
    setRun(stored.current.reduce<AgentRunRecord>((run, event) =>
      applyRunEnvelope(run, event, options), { ...record, stepLog: [] }))
  }
  const actions: AgentTimelineActions = {
    onCancelRun: () => settle('cancelled'), onRestartRun: () => undefined, restartNotice: null, onConfirmRestart: () => undefined, onDismissRestart: () => undefined, onOpenCanvas: () => setNotice('Detailansicht angefordert'),
    answerClarification: async () => undefined, decideApproval: async () => undefined,
    answerChildClarification: async () => undefined, decideChildApproval: async () => undefined,
    cancelChildRun: (_parent, id) => setNotice(`Gestoppt ${id}`), readRun: async () => ({}), readRunEvents: async (_, after) => ({ data: stored.current.filter((item) => item.sequence > after) }),
    loadArtifactRevision: async () => ({ content_markdown: '' }),
  }
  return (
    <main className="min-h-screen bg-background text-foreground">
      <nav aria-label="Prüfszenarien" className="flex flex-wrap gap-2 border-b border-border bg-surface p-3">
        <Button onClick={() => {
          const record = initialRun()
          record.stepLog = []
          record.children = {}
          let seq = 0
          for (const { actions } of demoResearchSteps(record.runId, () => ++seq)) {
            for (const action of actions) {
              if (action.type === 'appendApiRunEvent') Object.assign(record, applyRunEnvelope(record, action.event))
            }
          }
          setRun(record)
        }} variant="outline">Rechercheauftrag</Button>
        <Button onClick={() => showSynthesis(false)} variant="outline">Gespeicherte Antwort</Button>
        <Button onClick={() => showSynthesis(true)} variant="outline">Antworttext geladen</Button>
        <Button onClick={() => showReading(false)} variant="outline">Dokumentanalyse</Button>
        <Button onClick={() => showReading(true)} variant="outline">Teilbefund</Button>
        <Button onClick={() => { clearTimeout(timer.current); setRun(initialRun()); setSecond(null) }} variant="outline">Zurücksetzen</Button>
        <Button onClick={() => {
          const record = initialRun()
          const root = applyRunEnvelope(record, {
            type: 'inqtrix.budget.updated', run_id: record.runId, sequence: 3, created_at: Date.now() / 1000, data: demoBudget(),
          })
          setRun(applyRunEnvelope(root, {
            type: 'inqtrix.agent.child.progress', run_id: root.runId, sequence: 4, created_at: Date.now() / 1000,
            data: { child_run_id: 'research', task_id: 'research', event_type: 'inqtrix.budget.updated', ...demoBudget(true) },
          }))
        }} variant="outline">Verbrauch zeigen</Button>
        <Button onClick={() => setRun((current) => applyRunEnvelope(current, {
          type: 'inqtrix.operation.progress', run_id: current.runId, segment_id: 'seg_1', attempt: 1,
          data: { scope: 'run', scope_id: 'model_turn', seq: 1,
            liveness: { provider_calls: 1, retries: 0, budget: demoBudget(false, 3360) } },
        } as unknown as ResearchRunEvent))} variant="outline">Nächster Messwert</Button>
        <Button onClick={() => showHistory('declined')} variant="outline">Ablehnung im älteren Verlauf</Button>
        <Button onClick={() => showHistory('split')} variant="outline">Langer Verlauf</Button>
        <Button onClick={() => showHistory('displaced')} variant="outline">Ältere Ergebnisse</Button>
        <Button onClick={() => showHistory('approval')} variant="outline">Verlauf bis zur Freigabe</Button>
        <Button onClick={() => setRun({
          ...initialRun(),
          approvals: [{
            approvalId: 'approved', kind: 'tool', subjectId: 'search', subjectType: 'tool', payload: {},
            status: 'approved', decision: 'approve', decisionPayload: { approval_scope: 'run' },
            note: '', createdAt: 1, decidedAt: 2,
          }],
          stepLog: [
            { seq: 1, at: 1, kind: 'gate_requested', approvalId: 'approved', detail: 'tool' },
            { seq: 2, at: 2, kind: 'approval_decided', approvalId: 'approved', detail: 'approved' },
            { seq: 3, at: 3, kind: 'narration', text: 'Ich vergleiche die Quellen.' },
            { seq: 4, at: 4, kind: 'task_finished', taskId: 'research', title: 'Quellenvergleich',
              result: 'Die Hinweise gelten für Anträge nach dem Stichtag. Für bereits gestellte Anträge gelten weiterhin die früheren Bedingungen. Eine Ausnahme gilt bei einer erneuten Prüfung.' },
            { seq: 5, at: 5, kind: 'activity', revisionState: 'partially_discarded',
              unapplied: [{ finding: 'Quelle ergänzen.', reason: 'write_conflict' }] },
          ],
        })} variant="outline">Offene Änderungen</Button>
        <Button onClick={reads} variant="outline">5 Belegabrufe starten</Button>
        <Button onClick={() => setRun((current) => ({ ...current, stepLog: current.stepLog.map((entry) => entry.seq === 4 ? { ...entry, status: 'completed' } : entry), activity: { kind: 'searching', detail: '', at: 1, operationCode: 'read_evidence', status: 'completed' } }))} variant="outline">1 Abruf fertig</Button>
        <Button onClick={() => setRun((current) => ({ ...current, stepLog: current.stepLog.map((entry) => entry.kind === 'activity' ? { ...entry, status: 'completed' } : entry) }))} variant="outline">Alle Abrufe fertig</Button>
        <Button onClick={() => setRun((current) => ({ ...current, stepLog: current.stepLog.map((entry) => entry.seq === 4 ? { ...entry, status: 'failed', error: 'Die gespeicherte Herkunft ist nicht mehr verfügbar.' } : entry) }))} variant="outline">Abruffehler</Button>
        <Button onClick={() => setRun((current) => ({ ...current, status: 'waiting_for_approval' }))} variant="outline">Freigabe erforderlich</Button>
        <Button onClick={() => setRun((current) => ({ ...current, status: 'waiting_for_input' }))} variant="outline">Rückfrage</Button>
        <Button onClick={() => { clearTimeout(timer.current); timer.current = setTimeout(() => settle('cancelled'), 1200) }} variant="outline">Abbruch nach 1 s</Button>
        <Button onClick={() => {
          clearTimeout(timer.current)
          timer.current = setTimeout(() => setRun((current) => {
            const calls = current.stepLog.filter((step) => step.status === 'running').reverse()
            let sequence = Math.max(current.lastSequence, ...current.stepLog.map((step) => step.seq))
            const finished = calls.reduce((record, call) => applyRunEnvelope(record, {
              type: 'inqtrix.agent.tool.finished', run_id: record.runId, sequence: ++sequence,
              created_at: Date.now() / 1000, schema_version: 2,
              data: { tool: call.activityOperationCode, invocation_id: call.invocationId, outcome: 'ok' },
            }), current)
            return withAnswer({ ...finished, status: 'completed', phase: 'done' }, false)
          }), 1000)
        }} variant="outline">Abrufe in umgekehrter Folge beenden</Button>
        <Button onClick={() => setRun((current) => applyRunEnvelope(current, {
          type: 'inqtrix.run.failed', run_id: current.runId, sequence: current.lastSequence + 1,
          created_at: Date.now() / 1000, schema_version: 1,
          data: { error: { type: 'checkpoint_order_unsafe', message: 'Cannot verify checkpoint order.' } },
        }))} variant="outline">Fortsetzung unsicher</Button>
        <Button onClick={() => settle('completed')} variant="outline">Lauf beenden</Button>
        <Button onClick={() => setRun((current) => withAnswer({ ...current, status: 'running', phase: 'answer', finishedAt: undefined, elapsedSeconds: undefined }, true))} variant="outline">Antwort schreiben</Button>
        <Button onClick={() => setRun((current) => withAnswer({ ...current, status: 'completed', phase: 'done', finishedAt: new Date().toISOString(), elapsedSeconds: 98, todos: current.todos?.map((todo) => ({ ...todo, status: 'completed' })) }, false))} variant="outline">Antwort fertig</Button>
        <Button onClick={() => setRun((current) => withAnswer(current, false, false))} variant="outline">Antwort ohne Quellen</Button>
        <Button onClick={() => setRun((current) => withMarkedAnswer(current))} variant="outline">Antwort mit Marke</Button>
        <Button onClick={() => setSecond(withMarkedAnswer(initialRun(), 'fixture-agent-second'))} variant="outline">Zweite Antwort mit Marke</Button>
        <Button onClick={() => setRun((current) => {
          const sequence = Math.max(current.lastSequence, ...current.stepLog.map((entry) => entry.seq)) + 1
          // The review's own line, as the server sends it when no verdict came.
          const decided = applyRunEnvelope({ ...current, status: 'completed', phase: 'critic' }, {
            type: 'inqtrix.agent.narration', run_id: 'fixture-agent', sequence, created_at: Date.now() / 1000, schema_version: 2,
            data: { narration_id: 'kernel_deep_review', kind: 'finding', text: null, template_key: 'kernel_review_unavailable', params: {}, language: 'de', phase_id: 'review', related: [{ kind: 'phase', key: 'review' }], final: true },
          })
          // The recap reads how the review ended from the record alone.
          return applyRunEnvelope(decided, {
            type: 'inqtrix.agent.outcome', run_id: 'fixture-agent', sequence: sequence + 1, created_at: Date.now() / 1000,
            data: { outcome_id: 'fixture-agent:outcome', final: 'completed', review: 'unavailable', round: 1, revision: 'none', accounting: 'incomplete', applied: 0, codes: [], limits: [], open: { by_code: {}, by_kind: {} }, lines: [], summary: 'Prüfung nicht auswertbar, Ergebnis ungeprüft' },
          })
        })} variant="outline">Prüfurteil nicht auswertbar</Button>
        <Button onClick={() => setDark((value) => !value)} variant="outline">{dark ? 'Hell' : 'Dunkel'}</Button>
        <Button onClick={() => setLocale(locale === 'de' ? 'en' : 'de')} variant="outline">{locale === 'de' ? 'EN' : 'DE'}</Button>
      </nav>
      <div className="mx-auto max-w-4xl px-4 py-6">
        <p className="mb-5 t-hint text-muted-foreground">Kontrollierte UI-Zustände · echte Komponenten · keine Recherche</p>
        <AgentRunTurn run={run} actions={actions} historical />
        {second && <AgentRunTurn run={second} actions={actions} historical />}
        {notice && <p role="status">{notice}</p>}
      </div>
    </main>
  )
}

const root = createRoot(document.getElementById('root')!)
root.render(<LocaleProvider><Fixture /></LocaleProvider>)
if (import.meta.hot) import.meta.hot.dispose(() => root.unmount())
