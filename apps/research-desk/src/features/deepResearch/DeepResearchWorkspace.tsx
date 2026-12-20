import { useEffect, useLayoutEffect, useMemo, useRef, useState, type Dispatch } from 'react'

import { Binoculars, FileText, LayoutGrid, List, Plus, Search, Users } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { Card, CardHead, CardText, Gallery } from '@/components/ui/card'
import { Dialog } from '@/components/ui/dialog'
import { DataList, DataListBody, DataListCell, DataListColumn, DataListHead, DataListName, DataListRow } from '@/components/ui/data-list'
import { EmptyState } from '@/components/ui/empty-state'
import { IconTile } from '@/components/ui/icon-tile'
import { PageHead, PageHeadActions, PageSearch, PageTitle } from '@/components/ui/page-head'
import { Segmented } from '@/components/ui/segmented'
import { SheetBeside, SheetLayout } from '@/components/ui/sheet'
import { fetchResearchRun } from '@/api/inqtrixClient'
import { offersRestart, questionToAskAgain, restartChoice } from '@/features/agent/bindingEnd'
import { pendingGate, type AgentGateActions } from '@/features/agent/ComposerGateTray'
import type { AgentDemoActions } from '@/features/agent/demo'
import {
  canEditAgentRun,
  isActiveAgentRun,
  type AgentRunRecord,
  type AgentSessionArtifactIndex,
  type AgentSessionRecord,
} from '@/features/agent/model'
import { useAgentControlApi } from '@/features/agent/useAgentControlApi'
import type { ResearchRunRecord } from '@/features/project/types'
import type { ResearchDeskAction } from '@/features/researchDesk/state'
import { State } from '@/components/ui/state'
import { changedLabel } from '@/features/promptLibrary/templates'
import { countLabel } from '@/i18n/plural'
import { useLocale } from '@/i18n/LocaleProvider'
import { cn } from '@/lib/utils'
import { openResearch, useOpenResearch } from './openResearch'
import { markResearchSeen } from './researchActivity'
import { setStartMode } from './startMode'
import { ClaimBar } from './ResearchFigures'
import { ResearchMore, type ResearchActions } from './ResearchMore'
import { ResearchPage } from './ResearchPage'
import { ResearchSheet } from './ResearchSheet'
import { SHEET_VIEWS, type SheetView } from './researchSheet'
import {
  agentReportOf,
  sessionRunsOf,
  filterResearch,
  researchAttention,
  researchLibraryEntries,
  researchTimeGroups,
  type ResearchEntry,
  type ResearchFilter,
} from './researchLibrary'
import { cardFigures, researchFacts } from './researchWords'
import { exportReportMarkdown, exportReportWord } from './reportExport'
import { agentReportView } from './agentReport'
import { ResearchGate } from './ResearchGate'
import { fill } from '@/i18n/fill'

const COLUMNS = {
  narrow: 'minmax(0, 1fr) 9rem 2rem',
  roomy: 'minmax(0, 1.4fr) 5rem 16rem 4.5rem 2rem',
  wide: 'minmax(0, 1.6fr) 5rem 16rem 4.5rem 4.5rem 6rem 2rem',
}

type View = 'cards' | 'list'

/**
 * The place "Deep Research": every research one did or was given, apart from
 * the conversations, and the page of the one that is open. The reports of the
 * earlier research surface stand here, read-only.
 */
export function DeepResearchWorkspace({
  agent,
  onAsk,
  onDelete,
  onOffer,
  onRetryResult,
  onShare,
  researchRunOrder,
  researchRuns,
  runsReady,
}: {
  /** The researches of the Agent Desk and what loads a research's runs and
   * documents while its page is open: the same as for the session open in
   * the Agent Desk. */
  agent: {
    apiKey: string | undefined
    saveRegistry?: import('@/features/agent').CanvasSaveRegistry
    demo: boolean
    active: boolean
    canStart: boolean | undefined
    readDraftVersion: () => number
    /** The demo's twin of the server: it answers gates and stops runs. */
    demoActions: AgentDemoActions | null
    dispatch: Dispatch<ResearchDeskAction>
    /** The text in the input of a new session of the Agent Desk. */
    draftQuestion: string
    hasDraft?: boolean
    onCancelRun: (runId: string) => void
    onDeleteSession: (sessionId: string) => void
    onEditorDocumentsChanged: () => void
    onReplayRuns: (runIds: readonly string[]) => void
    /** Puts a question into the input of a new session, nothing else with it. */
    onRestart: (question: string) => void
    runs: Readonly<Record<string, AgentRunRecord>>
    sessionArtifacts: Record<string, AgentSessionArtifactIndex>
    sessionOrder: readonly string[]
    sessions: Record<string, AgentSessionRecord>
    workspaceId: string
  }
  /** Starts a conversation in the Agent Desk with the report as its context. */
  onAsk: (runId: string) => void
  /** Deletes a research and its report, on the server where it is kept;
   * resolves to why it is not gone yet, or to null. */
  onDelete: (runId: string) => Promise<string | null>
  onOffer: (runId: string, offered: boolean) => void
  /** Loads a finished report again after a failed attempt. */
  onRetryResult: (runId: string) => void
  /** Left out where sharing is off. */
  onShare?: (runId: string, title: string) => void
  researchRunOrder: readonly string[]
  researchRuns: Readonly<Record<string, ResearchRunRecord>>
  /** The list of runs has arrived: a research not in it is not here. */
  runsReady: boolean
}) {
  const { locale, t } = useLocale()
  const [deleting, setDeleting] = useState<ResearchEntry | null>(null)
  const [exportFailed, setExportFailed] = useState(false)
  const [pendingQuestion, setPendingQuestion] = useState<string | null>(null)
  const actions: ResearchActions = {
    onAsk: (entry) => {
      if (agent.hasDraft) setPendingQuestion(entry.id)
      else onAsk(entry.id)
    },
    onDelete: setDeleting,
    onExport: (run, kind) => {
      setExportFailed(false)
      if (kind === 'markdown') {
        exportReportMarkdown(run, t.aiTransparency.exportNotice)
        return
      }
      exportReportWord(run, locale, t.aiTransparency.exportNotice).catch((error: unknown) => {
        setExportFailed(true)
        console.error('Inqtrix: the Word export of a research report failed.', error)
      })
    },
    onOffer: (entry, offered) => onOffer(entry.id, offered),
    onShare: onShare ? (entry) => onShare(entry.id, entry.title) : undefined,
  }
  const openId = useOpenResearch()
  // Why the last delete did not go through; it stays until the next delete
  // or until another research is opened.
  const [deleteBlocked, setDeleteBlocked] = useState<string | null>(null)
  const [deleteBlockedFor, setDeleteBlockedFor] = useState(openId)
  if (deleteBlockedFor !== openId) {
    setDeleteBlockedFor(openId)
    setDeleteBlocked(null)
  }
  const entries = useMemo(() => researchLibraryEntries(
    { runs: agent.runs, sessionOrder: agent.sessionOrder, sessions: agent.sessions },
    { order: researchRunOrder, runs: researchRuns },
    Date.now(),
  ), [agent.runs, agent.sessionOrder, agent.sessions, researchRunOrder, researchRuns])
  const open = openId ? entries.find((entry) => entry.id === openId) ?? null : null
  const run = open?.origin === 'earlier' ? researchRuns[open.id] ?? null : null
  // A research of the Agent Desk loads its runs and documents as the session
  // open in the Agent Desk does, with the same loader, while its page is open.
  const openSession = open?.origin === 'agent' && open.sessionId ? agent.sessions[open.sessionId] ?? null : null
  const control = useAgentControlApi({
    apiKey: agent.apiKey,
    dispatch: agent.dispatch,
    enabled: !agent.demo && openSession !== null,
    onEditorDocumentsChanged: agent.onEditorDocumentsChanged,
    runs: agent.runs as Record<string, AgentRunRecord>,
    selectedSessionId: openSession?.id ?? null,
    sessionArtifacts: agent.sessionArtifacts,
    sessions: agent.sessions,
    workspaceId: agent.workspaceId,
  })
  // A finished research whose page opened is no news for the sidebar any more.
  const openDone = open?.origin === 'agent' && open.end === 'done' ? open.id : null
  useEffect(() => {
    if (openDone) markResearchSeen(openDone)
  }, [openDone])
  const openRuns = useMemo(() => (openSession ? sessionRunsOf(openSession, agent.runs) : []), [agent.runs, openSession])
  const openRunIds = openSession?.runIds
  const { onReplayRuns } = agent
  useEffect(() => {
    if (openRunIds?.length) onReplayRuns(openRunIds)
  }, [onReplayRuns, openRunIds])
  // The list loads what the finished researches reported (their figures, the
  // review of their report) once, as their pages would.
  const researchRunIds = useMemo(() => agent.sessionOrder.flatMap((sessionId) => {
    const session = agent.sessions[sessionId]
    return session?.kind === 'deep-research' ? session.runIds : []
  }), [agent.sessionOrder, agent.sessions])
  useEffect(() => {
    if (!openId && researchRunIds.length > 0) onReplayRuns(researchRunIds)
  }, [onReplayRuns, openId, researchRunIds])
  const report = agentReportOf(openRuns)
  const reportArtifact = report?.artifact
  const reportRun = report?.run
  const reportView = useMemo(
    () => agentReportView(reportArtifact && reportRun ? { artifact: reportArtifact, run: reportRun } : null),
    [reportArtifact, reportRun],
  )
  const reportBody = reportArtifact?.contentMarkdown
  const reportRunId = reportRun?.runId
  const reportArtifactId = reportArtifact?.artifactId
  const { loadArtifact } = control
  // The report's text loads when its page opens, as a document of the canvas does.
  useEffect(() => {
    if (!reportRunId || !reportArtifactId || reportBody !== undefined || agent.demo) return
    void loadArtifact(reportRunId, reportArtifactId).catch(() => undefined)
  }, [agent.demo, loadArtifact, reportArtifactId, reportBody, reportRunId])
  const lastRun = openRuns.at(-1) ?? null
  // A gate of the research is answered here, with the Agent Desk's own tray.
  const demoActions = agent.demoActions
  const gateActions = useMemo<AgentGateActions>(() => ({
    answerChildClarification: control.answerChildClarification,
    answerClarification: demoActions ? demoActions.answerClarification : control.answerClarification,
    decideApproval: demoActions ? demoActions.decideApproval : control.decideApproval,
    decideChildApproval: control.decideChildApproval,
  }), [control, demoActions])
  const gateRun = lastRun && isActiveAgentRun(lastRun.status) && pendingGate(lastRun) ? lastRun : null
  const [restart, setRestart] = useState<RestartNotice | null>(null)
  const restartScope = agent.active && agent.canStart ? openId : null
  const [restartFor, setRestartFor] = useState(restartScope)
  if (restartFor !== restartScope) {
    setRestartFor(restartScope)
    setRestart(null)
  }
  const latestAgent = useRef(agent)
  const pendingRead = useRef<AbortController | null>(null)
  useLayoutEffect(() => { latestAgent.current = agent }, [agent])
  // A deferred workspace can remain mounted even after the user has left the report.
  useLayoutEffect(() => () => pendingRead.current?.abort(), [restartScope])
  const startResearch = () => {
    setStartMode('research')
    agent.dispatch({ sessionId: null, type: 'selectAgentSession' })
    agent.dispatch({ type: 'setActiveView', view: 'agent' })
  }
  const startAgain = (question: string, version: number, confirmed = false) => {
    const current = latestAgent.current
    if (!current.active || !current.canStart) return
    const latest = current.readDraftVersion()
    if (version !== latest || (!confirmed && (current.hasDraft || restartChoice(current.draftQuestion, question) === 'ask'))) {
      setRestart({ kind: 'replace', question, version: latest })
      return
    }
    setRestart(null)
    current.onRestart(question)
    startResearch()
  }
  const restartFrom = (from: AgentRunRecord) => {
    pendingRead.current?.abort()
    const controller = new AbortController()
    pendingRead.current = controller
    const { signal } = controller
    const version = agent.readDraftVersion()
    setRestart(null)
    void questionToAskAgain(from, (runId) => fetchResearchRun(runId, {
      apiKey: agent.apiKey, workspaceId: agent.workspaceId, signal,
    })).then(
      question => { if (!signal.aborted) startAgain(question, version) },
      () => { if (!signal.aborted) setRestart({ kind: 'read_failed' }) },
    )
  }
  const firstRun = openRuns[0] ?? null
  // The sheet keeps the view it showed last; it opens closed with every page.
  const [sheet, setSheet] = useState<{ label: string | null; open: boolean; view: SheetView }>(() => ({
    label: null,
    open: false,
    view: readSheetView(),
  }))
  const [sheetFor, setSheetFor] = useState(openId)
  if (sheetFor !== openId) {
    setSheetFor(openId)
    setSheet((now) => ({ ...now, label: null, open: false }))
  }
  const showView = (view: SheetView, label: string | null = null) => {
    storeSheetView(view)
    setSheet({ label, open: true, view })
  }
  return (
    <SheetLayout className="h-[calc(100svh-var(--frame-top))] bg-background" data-deep-research>
      <SheetBeside className="flex flex-col">
        {deleteBlocked ? (
          <p className="inqtrix-page-column pt-2 t-meta text-destructive" data-research-delete-blocked role="alert">
            {deleteBlocked}
          </p>
        ) : null}
        {exportFailed ? (
          <p className="inqtrix-page-column pt-2 t-meta text-destructive" data-research-export-failed role="alert">
            {t.report.exportWordFailed}
          </p>
        ) : null}
        {openId ? (
          <ResearchPage
            actions={actions}
            agent={openSession ? {
              ended: lastRun && offersRestart(lastRun) ? {
                notice: restart,
                onConfirm: () => {
                  if (restart?.kind === 'replace') startAgain(restart.question, restart.version, true)
                },
                onDismiss: () => setRestart(null),
                // A research starts again from the question it began with.
                onRestart: agent.canStart ? () => restartFrom(firstRun ?? lastRun) : agent.canStart,
                run: lastRun,
              } : null,
              gate: gateRun ? <ResearchGate actions={gateActions} run={gateRun} /> : null,
              onCancel: lastRun && isActiveAgentRun(lastRun.status) && canEditAgentRun(lastRun)
                ? () => agent.onCancelRun(lastRun.runId)
                : null,
              report: reportView,
              reportLoading: Boolean(report) && reportBody === undefined,
              runs: openRuns,
            } : null}
            saveRegistry={agent.saveRegistry}
            artifactId={reportArtifactId}
            exportSource={!agent.demo && reportArtifact && reportRun ? {
              runId: reportRun.runId, artifact: reportArtifact,
              options: { apiKey: agent.apiKey, workspaceId: agent.workspaceId },
            } : undefined}
            entry={open}
            loading={!runsReady}
            onBack={() => openResearch(null)}
            onRetryResult={onRetryResult}
            onSheet={(view, label) => {
              if (view === null) setSheet((now) => ({ ...now, open: false }))
              else showView(view, label)
            }}
            run={run}
            sheet={sheet.open ? { label: sheet.label, view: sheet.view } : null}
            sheetView={sheet.view}
          />
        ) : (
          <ResearchList actions={actions} entries={entries} onNewResearch={agent.canStart ? startResearch : agent.canStart} researchRuns={researchRuns} />
        )}
      </SheetBeside>
      {openId ? (
        <ResearchSheet
          agent={openSession ? { report: reportView, runs: openRuns, sessionId: openSession.id } : null}
          entry={open}
          focusLabel={sheet.view === 'sources' || sheet.view === 'claims' ? sheet.label : null}
          onShowMark={showMark}
          onClose={() => setSheet((now) => ({ ...now, open: false }))}
          onFocusLabel={(label) => setSheet((now) => ({ ...now, label }))}
          onView={(view) => showView(view)}
          open={sheet.open}
          run={run}
          view={sheet.view}
        />
      ) : null}
      <Dialog
        closeLabel={t.common.close}
        footer={(
          <>
            <Button onClick={() => setPendingQuestion(null)} type="button" variant="ghost">{t.common.cancel}</Button>
            <Button onClick={() => {
              if (pendingQuestion) onAsk(pendingQuestion)
              setPendingQuestion(null)
            }} type="button" variant="destructive">{t.agent.composer.discardDraft}</Button>
          </>
        )}
        onClose={() => setPendingQuestion(null)}
        open={pendingQuestion !== null}
        title={t.agent.composer.discardDraft}
      >
        <p className="t-body text-foreground">{t.agent.composer.askReplace}</p>
      </Dialog>
      <Dialog
        closeLabel={t.common.close}
        footer={(
          <>
            <Button onClick={() => setDeleting(null)} type="button" variant="ghost">{t.common.cancel}</Button>
            <Button
              data-research-delete
              onClick={() => {
                const entry = deleting
                setDeleting(null)
                if (!entry) return
                if (entry.origin === 'agent' && entry.sessionId) {
                  agent.onDeleteSession(entry.sessionId)
                  if (openId === entry.id) openResearch(null)
                  return
                }
                setDeleteBlocked(null)
                void onDelete(entry.id).then((reason) => {
                  if (reason) setDeleteBlocked(reason)
                  else if (openId === entry.id) openResearch(null)
                })
              }}
              type="button"
              variant="destructive"
            >
              {t.common.delete}
            </Button>
          </>
        )}
        onClose={() => setDeleting(null)}
        open={deleting !== null}
        title={t.deepResearch.deleteTitle}
      >
        <p className="t-body text-foreground">{fill(t.deepResearch.deleteBody, { title: deleting?.title ?? '' })}</p>
      </Dialog>
    </SheetLayout>
  )
}

/** What "Erneut starten" left to say beside its button: the whole question
 * could not be read, or the input of the Agent Desk holds a draft. */
export type RestartNotice = { kind: 'read_failed' } | { kind: 'replace'; question: string; version: number }

/** Brings a statement the review marked into view in the report, by its note,
 * and gives it the focus. */
function showMark(note: string) {
  const mark = [...document.querySelectorAll<HTMLElement>('[data-research-report] [data-claim-first]')]
    .find((element) => element.dataset.claimNote === note)
  if (!mark) return
  mark.scrollIntoView({ block: 'center' })
  mark.focus({ preventScroll: true })
}

const SHEET_VIEW_KEY = 'inqtrix.deepResearch.sheetView'

function readSheetView(): SheetView {
  try {
    const stored = window.localStorage.getItem(SHEET_VIEW_KEY)
    return SHEET_VIEWS.find((view) => view === stored) ?? 'overview'
  } catch {
    return 'overview'
  }
}

function storeSheetView(view: SheetView) {
  try {
    window.localStorage.setItem(SHEET_VIEW_KEY, view)
  } catch {
    // A private window may refuse storage; the sheet then opens on the overview.
  }
}

function ResearchList({
  actions,
  entries,
  onNewResearch,
  researchRuns,
}: {
  actions: ResearchActions
  entries: ResearchEntry[]
  /** Opens the Agent Desk with "Deep Research" chosen for a new session. */
  onNewResearch?: false | (() => void)
  researchRuns: Readonly<Record<string, ResearchRunRecord>>
}) {
  const { t } = useLocale()
  const d = t.deepResearch
  const [filter, setFilter] = useState<ResearchFilter>('all')
  const [query, setQuery] = useState('')
  const [view, setView] = useState<View>('cards')
  const shown = filterResearch(entries, filter, query)
  const groupName = (key: 'earlier' | 'running' | 'week') => (key === 'running' ? d.groupRunning : key === 'week' ? d.groupWeek : d.groupEarlier)
  const now = Date.now()
  const filters = [
    { label: d.filterAll, value: 'all' as const },
    { label: d.filterOwn, value: 'own' as const },
    { label: d.filterShared, value: 'shared' as const },
  ]
  return (
    <>
      <PageHead>
        <PageTitle>{t.navigation.deepResearch}</PageTitle>
        <PageHeadActions>
          <PageSearch clearLabel={t.common.clearSearch} label={d.search} onChange={setQuery} placeholder={d.search} value={query} />
          <span aria-label={t.resources.view} className="flex items-center gap-0.5" data-research-view role="group">
            <Button
              aria-label={t.resources.viewList}
              aria-pressed={view === 'list'}
              className={cn(view === 'list' && 'bg-accent text-foreground')}
              onClick={() => setView('list')}
              size="icon"
              type="button"
              variant="ghost"
            >
              <List />
            </Button>
            <Button
              aria-label={t.resources.viewTiles}
              aria-pressed={view === 'cards'}
              className={cn(view === 'cards' && 'bg-accent text-foreground')}
              onClick={() => setView('cards')}
              size="icon"
              type="button"
              variant="ghost"
            >
              <LayoutGrid />
            </Button>
          </span>
          <Button data-research-new disabled={!onNewResearch} onClick={onNewResearch || undefined} type="button">
            <Plus />
            <span className="narrow-place:sr-only">{d.newResearch}</span>
          </Button>
        </PageHeadActions>
      </PageHead>

      {onNewResearch === false && <p className="inqtrix-page-column t-meta text-muted-foreground">{d.requiresThorough}</p>}
      {entries.length > 0 ? (
        <div className="inqtrix-page-column flex flex-wrap items-center gap-x-4 gap-y-2 pb-3" data-research-filters>
          <Segmented label={d.filter} onChange={setFilter} options={filters} value={filter} />
          <span className="t-meta text-muted-foreground" data-research-count>
            {countLabel(shown.length, d.countOne, d.count)}
          </span>
          <span className="t-meta text-muted-foreground" title={d.attachableHint}>{d.attachable}</span>
        </div>
      ) : null}

      <div className="inqtrix-page-column min-h-0 flex-1 overflow-y-auto pb-4" data-research-scroll>
        {shown.length > 0 ? (
          view === 'cards' ? (
            researchTimeGroups(shown, now).map((group) => (
              <section aria-label={groupName(group.key)} className="pb-4" data-research-group={group.key} key={group.key}>
                <h2 className="t-caption pb-2 text-muted-foreground">{groupName(group.key)}</h2>
                <Gallery wide>
                  {group.entries.map((entry, index) => (
                    <ResearchCard
                      actions={actions}
                      entry={entry}
                      key={entry.id}
                      now={now}
                      run={researchRuns[entry.id] ?? null}
                      tabStop={index === 0}
                    />
                  ))}
                </Gallery>
              </section>
            ))
          ) : (
            <DataList columns={COLUMNS} data-research-list label={d.list}>
              <DataListHead>
                <DataListColumn>{d.columnResearch}</DataListColumn>
                <DataListColumn from="roomy">{d.columnConfidence}</DataListColumn>
                <DataListColumn>{d.columnClaims}</DataListColumn>
                <DataListColumn from="roomy">{d.columnSources}</DataListColumn>
                <DataListColumn from="wide">{d.columnDuration}</DataListColumn>
                <DataListColumn from="wide">{d.columnCreated}</DataListColumn>
                <DataListColumn><span className="sr-only">{d.more}</span></DataListColumn>
              </DataListHead>
              <DataListBody>
                {shown.map((entry) => (
                  <ResearchRow actions={actions} entry={entry} key={entry.id} now={now} run={researchRuns[entry.id] ?? null} />
                ))}
              </DataListBody>
            </DataList>
          )
        ) : entries.length === 0 ? (
          <EmptyState
            action={(
              <Button disabled={!onNewResearch} onClick={onNewResearch || undefined} type="button">
                <Plus />
                {d.newResearch}
              </Button>
            )}
            body={d.emptyBody}
            data-research-empty
            icon={Binoculars}
            title={d.emptyTitle}
          />
        ) : (
          <EmptyState
            action={(
              <Button
                onClick={() => {
                  setQuery('')
                  setFilter('all')
                }}
                type="button"
                variant="outline"
              >
                {d.clearFilter}
              </Button>
            )}
            body={d.nothingFoundBody}
            data-research-none
            icon={Search}
            title={d.nothingFound}
          />
        )}
      </div>
    </>
  )
}

/** The note a card or row carries where something needs attention. */
function Attention({ entry }: { entry: ResearchEntry }) {
  const { t } = useLocale()
  const d = t.deepResearch
  const attention = researchAttention(entry)
  if (!attention) return null
  return (
    <span className="flex shrink-0" data-research-attention={attention.kind}>
      <State size="meta" tone={attention.kind === 'cancelled' ? undefined : 'attention'}>
        {attention.kind === 'weak'
          ? countLabel(attention.count, d.weakOne, d.weak)
          : attention.kind === 'unreviewed' ? d.unreviewed : attention.kind === 'failed' ? d.failed : t.status.cancelled}
      </State>
    </span>
  )
}

function ResearchCard({ actions, entry, now, run, tabStop }: {
  actions: ResearchActions
  entry: ResearchEntry
  now: number
  run: ResearchRunRecord | null
  tabStop: boolean
}) {
  const { locale, t } = useLocale()
  const d = t.deepResearch
  // The menu stands over the card's corner, beside its button, not in it.
  return (
    <div className="inqtrix-research-card-place">
      <Card className="inqtrix-research-card" data-research={entry.id} onClick={() => openResearch(entry.id)} tabIndex={tabStop ? 0 : -1}>
        <CardHead
          detail={researchFacts(entry, now, locale, t)}
          detailKind="facts"
          icon={FileText}
          title={entry.title}
          trailing={entry.shared ? (
            <span className="flex shrink-0 items-center gap-1 t-meta text-muted-foreground" data-research-shared>
              <Users aria-hidden className="icon-xs" />
              {d.shared}
            </span>
          ) : null}
        />
        {entry.gist ? <CardText>{entry.gist}</CardText> : null}
        <span className="flex flex-wrap gap-x-3 t-meta text-muted-foreground" data-research-figures>
          {cardFigures(entry, t).map((part) => <span className="tabular-nums" key={part}>{part}</span>)}
        </span>
        <span className="flex items-center gap-3" data-research-bar>
          <ClaimBar states={entry.figures.claimStates} />
          <Attention entry={entry} />
        </span>
      </Card>
      <ResearchMore actions={actions} className="inqtrix-research-card-more" entry={entry} onOpen={() => openResearch(entry.id)} run={run} />
    </div>
  )
}

function ResearchRow({ actions, entry, now, run }: {
  actions: ResearchActions
  entry: ResearchEntry
  now: number
  run: ResearchRunRecord | null
}) {
  const { locale, t } = useLocale()
  const d = t.deepResearch
  const f = entry.figures
  const attention = researchAttention(entry)
  return (
    <DataListRow data-research={entry.id}>
      <DataListName
        leading={<IconTile icon={FileText} />}
        onClick={() => openResearch(entry.id)}
        title={(
          <span className="flex min-w-0 items-center gap-1.5">
            <span className="truncate">{entry.title}</span>
            {entry.shared ? <Users aria-label={d.shared} className="icon-xs shrink-0 text-muted-foreground" role="img" /> : null}
          </span>
        )}
      />
      <DataListCell className="t-list-regular tabular-nums text-muted-foreground" from="roomy">
        {f.confidence === null ? '–' : `${f.confidence}/10`}
      </DataListCell>
      <DataListCell>
        <ClaimBar states={f.claimStates} />
        {attention ? <Attention entry={entry} /> : <span className="t-list-regular tabular-nums text-muted-foreground">{f.claims}</span>}
      </DataListCell>
      <DataListCell className="t-list-regular tabular-nums text-muted-foreground" from="roomy">{f.sources ?? '–'}</DataListCell>
      <DataListCell className="t-list-regular text-muted-foreground" from="wide">
        {f.minutes === null ? '–' : countLabel(f.minutes, d.minutesOne, d.minutes)}
      </DataListCell>
      <DataListCell className="t-list-regular text-muted-foreground" from="wide">
        {changedLabel(Date.parse(entry.createdAt), now, locale, t)}
      </DataListCell>
      <DataListCell>
        <ResearchMore actions={actions} entry={entry} onOpen={() => openResearch(entry.id)} run={run} />
      </DataListCell>
    </DataListRow>
  )
}
