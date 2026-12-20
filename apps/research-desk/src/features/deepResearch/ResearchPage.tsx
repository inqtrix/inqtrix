import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react'

import { AlertTriangle, AtSign, ChevronRight, ListTree, PanelRightClose, PanelRightOpen, RotateCcw, Square } from '@/components/icons'
import { MarkdownRenderer } from '@/components/markdown/MarkdownRenderer'
import { MarkdownSelectionCopyMenu } from '@/components/markdown/MarkdownSelectionCopyMenu'
import { Button } from '@/components/ui/button'
import { EmptyState } from '@/components/ui/empty-state'
import { Dialog } from '@/components/ui/dialog'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { PageHead, PageHeadActions } from '@/components/ui/page-head'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import {
  AgentSources, readingSources, reportSources, useReadingCopy, agentCitationLabelFromHref,
  type ExportSource,
} from '@/features/agent'
import { bindingEndText } from '@/features/agent/bindingEnd'
import type { AgentRunRecord } from '@/features/agent/model'
import type { ResearchRunRecord } from '@/features/project/types'
import { useLocale } from '@/i18n/LocaleProvider'
import type { TranslationDictionary } from '@/i18n/translations'
import { runFailureText } from '@/lib/runFailure'
import { cn } from '@/lib/utils'
import { FigureStrip } from './ResearchFigures'
import type { ResearchEntry } from './researchLibrary'
import { ResearchMore, type ResearchActions } from './ResearchMore'
import { citedLabel, type SheetView } from './researchSheet'
import { useReportOutline } from './reportOutline'
import { researchFacts } from './researchWords'
import { Course, NowLine } from './ResearchLive'
import { rememberRound, researchCourse, researchNow } from './researchProgress'
import { researchChildrenOf } from './researchLibrary'
import type { AgentReportView } from './agentReport'
import type { RestartNotice } from './DeepResearchWorkspace'
import { fill } from '@/i18n/fill'

/**
 * The page of one research, finished: under its title and question the four
 * figures, small, then the report alone, drawn by the app's reading system in
 * the style "Dokument", with its outline at the side where the page
 * is wide enough and behind "Inhalt" in the head where it is not. A
 * separating line the report's text holds is room here, no line. A figure,
 * a citation of the report and the button at the head's end open the sheet;
 * a citation opens it at its source, whose marks then light in the report.
 */
export function ResearchPage({
  actions,
  agent = null,
  entry,
  saveRegistry, artifactId,
  exportSource,
  loading,
  onBack,
  onRetryResult,
  onSheet,
  run,
  sheet,
  sheetView,
}: {
  actions: ResearchActions
  /** A research of the Agent Desk: its runs, its report where it has one,
   * the gate it waits at and how it ended where it did not finish. */
  agent?: {
    ended: {
      notice: RestartNotice | null
      onConfirm: () => void
      onDismiss: () => void
      onRestart?: false | (() => void)
      run: AgentRunRecord
    } | null
    /** The gate the research waits at, drawn as the Agent Desk draws it. */
    gate: ReactNode
    /** Stops the running research; null where it does not run or may not be stopped. */
    onCancel: (() => void) | null
    report: AgentReportView
    reportLoading: boolean
    runs: AgentRunRecord[]
  } | null
  /** The research, or null where it is not (or no longer) here. */
  entry: ResearchEntry | null
  /** The list of researches is still on its way: an unknown one may yet come. */
  saveRegistry?: import('@/features/agent').CanvasSaveRegistry
  artifactId?: string
  exportSource?: ExportSource
  loading: boolean
  onBack: () => void
  onRetryResult: (runId: string) => void
  /** Opens the sheet at a view (and a source, by its label), or closes it. */
  onSheet: (view: SheetView | null, label?: string | null) => void
  run: ResearchRunRecord | null
  /** The open sheet: its view and the source it shows; null while closed. */
  sheet: { label: string | null; view: SheetView } | null
  /** The view the sheet shows when it opens. */
  sheetView: SheetView
}) {
  const { locale, t } = useLocale()
  const d = t.deepResearch
  const scrollerRef = useRef<HTMLDivElement | null>(null)
  const bodyRef = useRef<HTMLDivElement | null>(null)
  const clipboard = useReadingCopy(saveRegistry, artifactId)
  const original = run?.result?.markdown ?? agent?.report.original ?? undefined
  const reading = useMemo(() => {
    if (!original) return null
    if (agent) return readingSources(original, agent.report.references, locale)
    return reportSources(original, run?.result?.references ?? [], locale)
  }, [original, agent, run?.result?.references, locale])
  const markdown = reading?.linked
  const running = entry?.end === 'running'
  // What a round brought is the difference of the states it ended with; the
  // state of each research is kept before the course is drawn from it.
  if (entry?.sessionId && agent) {
    for (const child of researchChildrenOf(agent.runs)) rememberRound(entry.sessionId, child)
  }
  const outline = useReportOutline(bodyRef, scrollerRef, markdown)
  const agentReferences = agent?.report.references
  const labels = useMemo(
    () => new Set((run?.result?.references ?? agentReferences ?? []).map((reference) => reference.label)),
    [agentReferences, run],
  )
  const lit = sheet?.view === 'sources' ? sheet.label : null
  const [stopping, setStopping] = useState(false)

  // The marks of the source the sheet shows light in the report.
  useEffect(() => {
    const body = bodyRef.current
    if (!body) return
    for (const anchor of body.querySelectorAll<HTMLAnchorElement>('a')) {
      anchor.toggleAttribute('data-cited-lit', lit !== null && (agentCitationLabelFromHref(anchor.getAttribute('href')) ?? citedLabel(anchor.textContent, labels)) === lit)
    }
  }, [labels, lit, markdown])

  // A citation of the report opens its source in the sheet instead of the page;
  // a statement the review marked opens it at that statement.
  const openCitation = (event: MouseEvent<HTMLDivElement>) => {
    const mark = (event.target as HTMLElement | null)?.closest<HTMLElement>('.claim-mark[data-claim-note]')
    if (mark && !(event.target as HTMLElement).closest('a')) {
      onSheet('claims', mark.dataset.claimNote ?? null)
      return
    }
    const anchor = (event.target as HTMLElement | null)?.closest('a')
    const label = agentCitationLabelFromHref(anchor?.getAttribute('href')) ?? citedLabel(anchor?.textContent, labels)
    if (!label || event.metaKey || event.ctrlKey || event.shiftKey) return
    event.preventDefault()
    onSheet('sources', label)
  }
  const openMarkByKey = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key !== 'Enter' && event.key !== ' ') return
    const mark = (event.target as HTMLElement | null)?.closest<HTMLElement>('.claim-mark[data-claim-first]')
    if (!mark) return
    event.preventDefault()
    onSheet('claims', mark.dataset.claimNote ?? null)
  }

  const head = (
    <PageHead>
      <nav aria-label={d.path} className="inqtrix-crumbs min-w-0 t-list" data-research-path>
        <button className="inqtrix-crumb" onClick={onBack} type="button">{d.back}</button>
        {entry ? (
          <>
            <ChevronRight aria-hidden className="icon-sm shrink-0 text-muted-foreground" />
            <span aria-current="page" className="inqtrix-crumb truncate" data-current>{entry.title}</span>
          </>
        ) : null}
      </nav>
      <PageHeadActions>
        {running && agent?.onCancel ? (
          <Button data-research-cancel onClick={() => setStopping(true)} type="button" variant="ghost">
            <Square />
            <span className="narrow-place:sr-only">{d.stop}</span>
          </Button>
        ) : null}
        {outline.entries.length > 0 ? (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button className="wide-place:hidden" data-research-contents type="button" variant="ghost">
                <ListTree />
                {d.contents}
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent
              align="end"
              className="max-h-[60svh] overflow-y-auto"
              // The focus goes to the chosen heading, not back to "Inhalt".
              onCloseAutoFocus={(event) => {
                event.preventDefault()
                outline.focusChosen()
              }}
            >
              {outline.entries.map((heading, index) => (
                <DropdownMenuItem
                  className={cn(heading.level === 3 && 'pl-6')}
                  key={`${index}-${heading.text}`}
                  onSelect={() => outline.goTo(index)}
                >
                  {heading.text}
                </DropdownMenuItem>
              ))}
            </DropdownMenuContent>
          </DropdownMenu>
        ) : null}
        {entry && entry.origin === 'earlier' && entry.end === 'done' && markdown ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button data-research-ask onClick={() => actions.onAsk(entry)} type="button" variant="ghost">
                <AtSign />
                <span className="narrow-place:sr-only">{d.ask}</span>
              </Button>
            </TooltipTrigger>
            <TooltipContent>{d.askHint}</TooltipContent>
          </Tooltip>
        ) : null}
        {entry ? <ResearchMore actions={actions} entry={entry} run={run}
          copyBlocked={clipboard.blocked || clipboard.state === 'copying'}
          onCopy={entry.end === 'done' && reading ? () => void clipboard.copy(reading.markdown, exportSource) : undefined}
        /> : null}
        {entry ? (
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                aria-expanded={sheet !== null}
                aria-label={d.sheet}
                data-research-sheet-toggle
                onClick={() => onSheet(sheet ? null : sheetView)}
                size="icon"
                type="button"
                variant="ghost"
              >
                {sheet ? <PanelRightClose /> : <PanelRightOpen />}
              </Button>
            </TooltipTrigger>
            <TooltipContent>{d.sheet}</TooltipContent>
          </Tooltip>
        ) : null}
      </PageHeadActions>
    </PageHead>
  )

  const stopDialog = (
    <Dialog
      closeLabel={t.common.close}
      footer={(
        <>
          <Button onClick={() => setStopping(false)} type="button" variant="ghost">{d.stopKeep}</Button>
          <Button
            data-research-cancel-confirm
            onClick={() => {
              setStopping(false)
              agent?.onCancel?.()
            }}
            type="button"
            variant="destructive"
          >
            {d.stop}
          </Button>
        </>
      )}
      onClose={() => setStopping(false)}
      open={stopping && Boolean(agent?.onCancel)}
      title={d.stopTitle}
    >
      <p className="t-body text-foreground">{d.stopBody}</p>
    </Dialog>
  )

  if (!entry) {
    return (
      <>
        {head}
        {loading ? (
          <EmptyState body={d.loading} />
        ) : (
          <EmptyState
            action={<Button onClick={onBack} type="button" variant="outline">{d.backToList}</Button>}
            data-research-gone=""
            title={d.gone}
          />
        )}
      </>
    )
  }

  const question = entry.question.trim() !== entry.title.trim() ? entry.question : null
  return (
    <>
      {head}
      {stopDialog}
      <div className="min-h-0 flex-1 overflow-y-auto" data-research-page={entry.id} ref={scrollerRef}>
        {clipboard.message && <p className="inqtrix-page-column t-meta" role="status">{clipboard.message}</p>}
        <div className="inqtrix-report-page">
          <article className="inqtrix-report-article" data-research-article>
            <h1 className="t-display text-foreground" data-research-title>{entry.title}</h1>
            {question ? <p className="t-body text-muted-foreground" data-research-question>{question}</p> : null}
            <p className="t-meta text-muted-foreground" data-research-facts>{researchFacts(entry, Date.now(), locale, t)}</p>
            {running && agent ? <NowLine now={researchNow(agent.runs)} /> : null}
            {agent?.ended ? <EndedLine ended={agent.ended} round={researchNow(agent.runs).round} /> : null}
            <FigureStrip
              active={sheet?.view ?? null}
              figures={entry.figures}
              muted={entry.end === 'failed' || entry.end === 'cancelled'}
              onOpen={(view) => onSheet(sheet?.view === view ? null : view)}
              unreviewed={entry.review === 'unchecked'}
            />
            {running && agent?.gate ? <div className="inqtrix-research-gate" data-research-gate>{agent.gate}</div> : null}
            {entry.origin === 'earlier' && entry.end === 'done' ? (
              <p className="t-meta text-muted-foreground" data-research-earlier>{d.earlierNote}</p>
            ) : null}
            {running ? (
              <>
                {agent && entry.sessionId ? <Course steps={researchCourse(entry.sessionId, agent.runs)} /> : null}
                <p className="t-meta text-muted-foreground" data-research-report-later>{d.reportLater}</p>
              </>
            ) : entry.end !== 'done' && agent ? (
              <p className="t-meta text-muted-foreground" data-research-ended={entry.end}>{d.endedNote}</p>
            ) : entry.end !== 'done' ? (
              <p className="t-meta text-muted-foreground" data-research-ended={entry.end}>
                {entry.end === 'failed' ? d.failed : t.status.cancelled}. {d.endedNote}
              </p>
            ) : markdown ? (
              <MarkdownSelectionCopyMenu aiGenerated className="w-full min-w-0 max-w-full [overflow-wrap:anywhere]" markdown={reading?.selectable ?? markdown}>
                <div
                  className="inqtrix-research-report"
                  data-research-report
                  data-numbered-sources
                  onClickCapture={openCitation}
                  onKeyDown={openMarkByKey}
                  ref={bodyRef}
                >
                  <MarkdownRenderer claimMarks={agent?.report.marks} markdown={markdown} variant="report" />
                  {reading && <AgentSources reading={reading} onOpenEvidence={label => onSheet('sources', label)} />}
                  {reading?.tail && <MarkdownRenderer markdown={reading.tail} variant="report" />}
                </div>
              </MarkdownSelectionCopyMenu>
            ) : run?.resultError ? (
              <div className="flex flex-col items-start gap-2" data-research-load-failed>
                <p className="t-meta text-muted-foreground">{d.loadFailed}</p>
                <Button onClick={() => onRetryResult(entry.id)} size="sm" type="button" variant="outline">{d.retry}</Button>
              </div>
            ) : run?.result || (agent && !agent.reportLoading) ? (
              <p className="t-meta text-muted-foreground" data-research-no-report>{d.noReport}</p>
            ) : (
              <p className="t-meta text-muted-foreground" data-research-loading>{d.loading}</p>
            )}
          </article>
          {outline.entries.length > 0 ? (
            <nav aria-label={d.outline} className="inqtrix-report-rail" data-research-outline>
              {outline.entries.map((heading, index) => (
                // The sections stand always, their parts under the one being read.
                heading.level === 3 && outline.sections[index] !== outline.sections[outline.current] ? null : (
                <button
                  aria-current={index === outline.current ? 'true' : undefined}
                  className="t-meta"
                  data-level={heading.level}
                  key={`${index}-${heading.text}`}
                  onClick={() => outline.goTo(index)}
                  type="button"
                >
                  {heading.text}
                </button>
                )
              ))}
            </nav>
          ) : null}
        </div>
      </div>
    </>
  )
}

/** Where a research of the Agent Desk stopped and why, in the words of the
 * Agent Desk, with "Erneut starten": a new research from the same question. */
function EndedLine({ ended, round }: {
  ended: NonNullable<NonNullable<Parameters<typeof ResearchPage>[0]['agent']>['ended']>
  /** The round the research stood in when it stopped, where it had begun one. */
  round: number | null
}) {
  const { t } = useLocale()
  const d = t.deepResearch
  const timeline = t.agent.timeline
  const failed = ended.run.status === 'failed'
  // A research one stopped oneself is no fault: it says so calmly.
  const Icon = failed ? AlertTriangle : Square
  return (
    <div className="inqtrix-research-ended" data-research-ended-line={ended.run.status} role="status">
      <Icon aria-hidden className={cn('icon-sm shrink-0', failed ? 'text-destructive' : 'text-muted-foreground')} />
      <div className="flex min-w-0 flex-1 flex-col gap-1">
        <p className="break-words t-meta text-foreground">
          {endedText(ended.run, t)}
          {round ? ` · ${fill(d.stoppedIn, { round: String(round) })}` : ''}
        </p>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <Button data-research-restart disabled={!ended.onRestart} onClick={ended.onRestart || undefined} size="sm" title={d.restartHint} type="button" variant="outline">
            <RotateCcw />
            {d.restart}
          </Button>
          {ended.onRestart === false && <span className="t-meta text-muted-foreground">{d.requiresThorough}</span>}
          {ended.notice?.kind === 'read_failed' ? (
            <p className="t-meta text-destructive" data-research-restart-failed role="alert">{timeline.restartReadFailed}</p>
          ) : null}
        </div>
        {ended.onRestart && ended.notice?.kind === 'replace' ? (
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1" data-research-restart-replace role="group">
            <p className="t-meta text-foreground">{timeline.restartReplacePrompt}</p>
            <Button onClick={ended.onConfirm} size="sm" type="button" variant="outline">{timeline.restartReplace}</Button>
            <Button onClick={ended.onDismiss} size="sm" type="button" variant="ghost">{t.common.cancel}</Button>
          </div>
        ) : null}
      </div>
    </div>
  )
}

function endedText(run: AgentRunRecord, t: TranslationDictionary): string {
  const timeline = t.agent.timeline
  if (run.status === 'cancelled') return bindingEndText(run, t) ?? timeline.cancelled
  return run.error || run.errorCode
    ? fill(timeline.taskFailed, { error: runFailureText(run.error ?? '', t, run.errorCode) })
    : timeline.failure
}
