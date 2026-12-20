import { useEffect, useId, useRef, type ReactNode } from 'react'

import { ChevronRight, ExternalLink } from '@/components/icons'
import { Segmented } from '@/components/ui/segmented'
import { Sheet, SheetBody, SheetHead, SheetTitle } from '@/components/ui/sheet'
import type { ClaimMarkView } from '@/components/markdown/claimMarks'
import type { AgentRunRecord } from '@/features/agent/model'
import type { ResearchRunRecord } from '@/features/project/types'
import { State, type StateTone } from '@/components/ui/state'
import { countLabel } from '@/i18n/plural'
import { useLocale } from '@/i18n/LocaleProvider'
import type { TranslationDictionary } from '@/i18n/translations'
import { formatCount, formatDurationMsShort, intlLocale } from '@/lib/time'
import { cn } from '@/lib/utils'
import { ClaimBar, ConfidenceMeter, SourceBar, claimStateWord, tierWord } from './ResearchFigures'
import {
  CLAIM_STATES,
  SOURCE_TIERS,
  type ClaimState,
  type ResearchEntry,
  type SourceTierKey,
} from './researchLibrary'
import { agentSourceRows, type AgentReportView } from './agentReport'
import { researchChildOf } from './researchLibrary'
import { Course } from './ResearchLive'
import { researchCourse } from './researchProgress'
import {
  claimRows,
  overviewFacts,
  snapshotOverviewFacts,
  sourceRows,
  type OverviewFacts,
  type SheetView,
  type SourceRow,
} from './researchSheet'
import { fill } from '@/i18n/fill'

/** The sheet's width until a person pulls its edge: 400 px. */
const SHEET_REM = 25

/**
 * The sheet beside a research's page: overview, statements, sources and the
 * course of the run, each with the words of its figures. It pushes the page
 * aside and never covers it. Opened at a source, it marks that source's row
 * with the straight bar of the design.
 */
export function ResearchSheet({
  agent,
  entry,
  focusLabel,
  onClose,
  onFocusLabel,
  onShowMark,
  onView,
  open,
  run,
  view,
}: {
  /** A research of the Agent Desk: its report and its runs. */
  agent: { report: AgentReportView; runs: AgentRunRecord[]; sessionId: string } | null
  entry: ResearchEntry | null
  /** The source the sheet was opened at, by its label; under "Aussagen" the
   * statement the review marked, by its note. */
  focusLabel: string | null
  onClose: () => void
  onFocusLabel: (label: string | null) => void
  /** Brings a marked statement into view in the report. */
  onShowMark: (note: string) => void
  onView: (view: SheetView) => void
  open: boolean
  run: ResearchRunRecord | null
  view: SheetView
}) {
  const { t } = useLocale()
  const d = t.deepResearch
  const titleId = useId()
  const options = (['overview', 'claims', 'sources', 'steps'] as const).map((value) => ({ label: d.views[value], value }))
  return (
    <Sheet
      labelledBy={titleId}
      name="research"
      onClose={onClose}
      open={open && entry !== null}
      resizeLabel={t.common.resizeSheet}
      subject={entry?.id}
      width={SHEET_REM}
    >
      <SheetHead backLabel={d.sheetBack} closeLabel={d.sheetClose} data-research-sheet-head onClose={onClose}>
        <SheetTitle className="sr-only" id={titleId}>{d.views[view]}</SheetTitle>
        <Segmented className="min-w-0 flex-1" label={d.sheetViews} onChange={onView} options={options} value={view} />
      </SheetHead>
      <SheetBody data-research-sheet={view}>
        {entry ? (
          view === 'overview' ? <Overview agent={agent} entry={entry} run={run} />
            : view === 'claims' ? (
              agent ? (
                <AgentClaims entry={entry} focusNote={focusLabel} marks={agent.report.marks} onFocusNote={onFocusLabel} onShowMark={onShowMark} />
              ) : <Claims entry={entry} run={run} />
            )
              : view === 'sources' ? (
                <Sources
                  focusLabel={focusLabel}
                  onFocusLabel={onFocusLabel}
                  rows={agent ? { cited: agentSourceRows(agent.report), examined: [] } : sourceRows(run)}
                />
              )
                : agent ? <AgentSteps runs={agent.runs} sessionId={agent.sessionId} /> : <Steps run={run} />
        ) : null}
      </SheetBody>
    </Sheet>
  )
}

/** A part of the sheet: a quiet name and, at its end, its figure. */
function Part({ children, figure, name, part }: { children: ReactNode; figure?: ReactNode; name: string; part: string }) {
  return (
    <section className="inqtrix-research-part" data-research-part={part}>
      <h3 className="flex items-baseline gap-2 t-section text-foreground">
        <span className="min-w-0 flex-1">{name}</span>
        {figure ? <span className="t-meta tabular-nums text-muted-foreground">{figure}</span> : null}
      </h3>
      {children}
    </section>
  )
}

/** The words of a bar, one row per kind with its colour and its count. */
function Legend<K extends string>({ counts, kind, order, word }: {
  counts: Record<K, number>
  kind: 'claims' | 'sources'
  order: readonly K[]
  word: (key: K) => string
}) {
  const shown = order.filter((key) => counts[key] > 0)
  if (shown.length === 0) return null
  return (
    <ul className="inqtrix-legend" data-legend={kind}>
      {shown.map((key) => (
        <li className="t-meta" key={key}>
          <i aria-hidden data-part={key} />
          <span className="min-w-0 flex-1 text-muted-foreground">{word(key)}</span>
          <span className="tabular-nums text-foreground">{counts[key]}</span>
        </li>
      ))}
    </ul>
  )
}

function percent(value: number, locale: string): string {
  return new Intl.NumberFormat(intlLocale(locale), { maximumFractionDigits: 0, style: 'percent' }).format(value)
}

function decimal(value: number, locale: string): string {
  return new Intl.NumberFormat(intlLocale(locale), { maximumFractionDigits: 2, minimumFractionDigits: 2 }).format(value)
}

function basisWords(basis: string | null, facts: ReturnType<typeof overviewFacts>, t: TranslationDictionary): string {
  const words = t.report.evidenceBasisWords
  if (basis === 'provider_context') {
    return facts.providerOnly !== null && facts.cited !== null && facts.providerOnly > 0 && facts.providerOnly < facts.cited
      ? fill(words.providerOnly, { providerOnly: String(facts.providerOnly), cited: String(facts.cited) })
      : words.providerContext
  }
  if (basis === 'evidence') return words.evidence
  if (basis === 'none') return words.none
  return words.notRecorded
}

function agentFacts(runs: readonly AgentRunRecord[]): OverviewFacts {
  const seconds = runs.at(-1)?.elapsedSeconds
  return snapshotOverviewFacts(researchChildOf(runs)?.snapshot, typeof seconds === 'number' ? seconds : null)
}

function Overview({ agent, entry, run }: {
  agent: { report: AgentReportView; runs: AgentRunRecord[] } | null
  entry: ResearchEntry
  run: ResearchRunRecord | null
}) {
  const { locale, t } = useLocale()
  const d = t.deepResearch
  const f = entry.figures
  const facts = agent ? agentFacts(agent.runs) : overviewFacts(run)
  const depth = entry.depth === 'tief' ? t.agent.composer.tierTief : entry.depth === 'gruendlich' ? t.agent.composer.tierGruendlich : null
  const effort: Array<[string, string]> = [
    [d.effortRounds, f.rounds === null ? '–' : String(f.rounds)],
    [d.effortSearches, f.searches === null ? '–' : String(f.searches)],
    [d.effortDuration, facts.seconds === null ? '–' : formatDurationMsShort(facts.seconds * 1000)],
    ...(depth ? [[d.effortDepth, depth] as [string, string]] : []),
    [d.effortTokens, facts.tokens === null ? '–' : formatCount(facts.tokens, locale)],
  ]
  return (
    <div className="flex flex-col" data-research-overview>
      <Part figure={f.confidence === null ? '–' : fill(d.confidenceTen, { value: String(f.confidence) })} name={d.confidence} part="confidence">
        <ConfidenceMeter value={f.confidence} />
        <p className="t-meta text-muted-foreground">
          {f.rounds !== null && f.rounds > 0 ? countLabel(f.rounds, d.finishedRoundsOne, d.finishedRounds) : d.notJudged}
        </p>
        {facts.cap ? (
          <p className="t-meta text-warning" data-research-cap>
            {t.report.confidenceCap}: {facts.cap.value}/10
            {facts.cap.reasons.length > 0
              ? ` (${facts.cap.reasons.map((reason) => (t.report.confidenceCapReasons as Record<string, string>)[reason] ?? reason).join('; ')})`
              : ''}
          </p>
        ) : null}
        {facts.coverage !== null ? (
          <p className="flex justify-between t-meta text-muted-foreground" data-research-coverage>
            <span>{t.report.aspectCoverage}</span>
            <span className="tabular-nums text-foreground">{percent(facts.coverage, locale)}</span>
          </p>
        ) : null}
      </Part>
      <Part figure={String(f.claims)} name={d.claims} part="claims">
        <ClaimBar states={f.claimStates} />
        <Legend counts={f.claimStates} kind="claims" order={CLAIM_STATES} word={(state: ClaimState) => claimStateWord(state, t)} />
      </Part>
      <Part figure={f.sources === null ? '–' : countLabel(f.sources, d.seenOne, d.seen)} name={d.sources} part="sources">
        <SourceBar tiers={f.tiers} />
        <Legend counts={f.tiers} kind="sources" order={SOURCE_TIERS} word={(tier: SourceTierKey) => tierWord(tier, t)} />
        <p className="t-meta text-muted-foreground" data-research-quality>
          {[
            facts.sourceQuality === null ? null : `${t.report.sourceQuality} ${decimal(facts.sourceQuality, locale)}`,
            f.cited === null ? null : countLabel(f.cited, d.citedOne, d.cited),
          ].filter(Boolean).join(' · ')}
        </p>
      </Part>
      {agent ? <ReviewPart entry={entry} outcome={agent.report.outcome} /> : (
        <Part name={t.report.evidenceBasis} part="basis">
          <p className="t-meta text-muted-foreground">{basisWords(facts.basis, facts, t)}</p>
        </Part>
      )}
      <Part name={d.effort} part="effort">
        <dl className="inqtrix-research-facts">
          {effort.map(([name, value]) => (
            <div key={name}>
              <dt className="t-meta text-muted-foreground">{name}</dt>
              <dd className="t-meta tabular-nums text-foreground">{value}</dd>
            </div>
          ))}
        </dl>
      </Part>
    </div>
  )
}

/** How the review of the report ended, in the server's words; a report no
 * review read says "Ohne Prüfung". */
function ReviewPart({ entry, outcome }: { entry: ResearchEntry; outcome: AgentReportView['outcome'] }) {
  const { t } = useLocale()
  const d = t.deepResearch
  if (entry.end !== 'done' || !outcome) return null
  return (
    <Part
      figure={entry.review === 'unchecked' ? <span className="text-warning" data-research-unreviewed>{d.unreviewed}</span> : undefined}
      name={d.review}
      part="review"
    >
      <p className="t-meta text-foreground" data-research-review>{outcome.summary}</p>
      {outcome.details ? <p className="t-meta text-muted-foreground">{outcome.details}</p> : null}
      {outcome.lines.length > 0 ? (
        <ul className="flex flex-col gap-1" data-research-review-lines>
          {outcome.lines.map((line, index) => (
            <li className="t-meta text-muted-foreground" key={`${index}-${line.kind}`}>{line.text}</li>
          ))}
        </ul>
      ) : null}
    </Part>
  )
}

function stateTone(state: ClaimState | null): StateTone | undefined {
  return state === 'verified' ? 'done' : state === 'unverified' || state === 'contested' ? 'attention' : undefined
}

function Claims({ entry, run }: { entry: ResearchEntry; run: ResearchRunRecord | null }) {
  const { t } = useLocale()
  const d = t.deepResearch
  const rows = claimRows(run)
  return (
    <div className="flex flex-col" data-research-claims>
      <Part figure={String(entry.figures.claims)} name={d.claims} part="claims">
        <ClaimBar states={entry.figures.claimStates} />
        <Legend counts={entry.figures.claimStates} kind="claims" order={CLAIM_STATES} word={(state: ClaimState) => claimStateWord(state, t)} />
      </Part>
      <p className="px-1 pb-2 t-meta text-muted-foreground">
        {rows.length > 0 ? countLabel(rows.length, d.topClaimsOne, d.topClaims) : d.noTopClaims}
      </p>
      <ul className="flex flex-col gap-1.5">
        {rows.map((claim, index) => (
          <li className="inqtrix-research-row" data-research-claim={claim.state ?? 'other'} key={`${index}-${claim.text.slice(0, 24)}`}>
            <State size="meta" tone={stateTone(claim.state)}>{claim.state ? claimStateWord(claim.state, t) : t.deepResearch.tiers.unknown}</State>
            <p className="t-body text-foreground">{claim.text}</p>
            {claim.reason ? <p className="t-meta text-muted-foreground">{claim.reason}</p> : null}
            <p className="t-meta tabular-nums text-muted-foreground">
              {fill(t.report.claimSupport, { support: String(claim.support), contradict: String(claim.contradict) })}
            </p>
          </li>
        ))}
      </ul>
    </div>
  )
}

/** The state word of a statement the review marked, where the app has one. */
function markStateWord(state: string, t: TranslationDictionary): string | null {
  const known: Record<string, ClaimState> = { attributed: 'attributed', contested: 'contested', insufficient: 'unverified' }
  return known[state] ? claimStateWord(known[state], t) : null
}

/** A marked passage as a line of words: a table row's cells side by side,
 * without the labels of its citations, which stand in the report. */
function plainQuote(quote: string): string {
  return quote
    .replace(/\s*\[[KWE]\d+\]/g, '')
    .split('|')
    .map((cell) => cell.trim())
    .filter(Boolean)
    .join(' · ')
}

/** The statements of a report of the Agent Desk: their sum by state, then
 * each statement the review marked, with its note. One opens at its place in
 * the report. */
function AgentClaims({ entry, focusNote, marks, onFocusNote, onShowMark }: {
  entry: ResearchEntry
  focusNote: string | null
  marks: readonly ClaimMarkView[]
  onFocusNote: (note: string | null) => void
  onShowMark: (note: string) => void
}) {
  const { t } = useLocale()
  const d = t.deepResearch
  return (
    <div className="flex flex-col" data-research-claims>
      <Part figure={String(entry.figures.claims)} name={d.claims} part="claims">
        <ClaimBar states={entry.figures.claimStates} />
        <Legend counts={entry.figures.claimStates} kind="claims" order={CLAIM_STATES} word={(state: ClaimState) => claimStateWord(state, t)} />
      </Part>
      {entry.review === 'unchecked' ? (
        <p className="px-1 pb-2 t-meta text-warning" data-research-unreviewed-note>{d.unreviewedNote}</p>
      ) : entry.end === 'done' && entry.review === 'checked' ? (
        <p className="px-1 pb-2 t-meta text-muted-foreground">
          {marks.length > 0 ? countLabel(marks.length, d.marksOne, d.marks) : d.noMarks}
        </p>
      ) : null}
      <ul className="flex flex-col gap-1.5">
        {marks.map((mark, index) => {
          const word = markStateWord(mark.state, t)
          const focused = mark.note === focusNote
          return (
            <li
              className="inqtrix-research-row inqtrix-research-mark"
              data-focused={focused ? '' : undefined}
              data-research-mark={mark.state}
              key={`${index}-${mark.note.slice(0, 24)}`}
            >
              <button
                aria-pressed={focused}
                className="inqtrix-research-mark-main"
                onClick={() => {
                  onFocusNote(mark.note)
                  onShowMark(mark.note)
                }}
                type="button"
              >
                {word ? <State size="meta" tone="attention">{word}</State> : null}
                <span className="t-body text-foreground">{plainQuote(mark.quote)}</span>
                <span className="t-meta text-muted-foreground">{mark.note}</span>
              </button>
            </li>
          )
        })}
      </ul>
    </div>
  )
}

function SourceItem({ focused, onFocus, row }: { focused: boolean; onFocus: () => void; row: SourceRow }) {
  const { t } = useLocale()
  const d = t.deepResearch
  const ref = useRef<HTMLLIElement | null>(null)
  useEffect(() => {
    if (focused) ref.current?.scrollIntoView({ block: 'nearest' })
  }, [focused])
  const details = Boolean(row.snippet || row.url)
  const facts = [
    // A source without a title is named by its site already.
    row.kind === 'knowledge' ? d.knowledge : row.title === row.domain ? null : row.domain,
    // A level only where the source carries one: an unknown one is no "nicht eingeordnet".
    row.kind === 'knowledge' || !row.tier ? null : tierWord(row.tier, t),
    row.cited && row.times > 0 ? countLabel(row.times, d.citedTimesOne, d.citedTimes) : null,
  ].filter(Boolean).join(' · ')
  return (
    <li
      className={cn('inqtrix-research-row', 'inqtrix-research-source')}
      data-focused={focused ? '' : undefined}
      data-research-source={row.label}
      ref={ref}
    >
      <button aria-pressed={focused} aria-expanded={details ? focused : undefined} className="inqtrix-research-source-main" onClick={onFocus} type="button">
        <span aria-hidden className="inqtrix-research-initial t-caption">{(row.domain || row.title).slice(0, 1).toUpperCase()}</span>
        <span className="flex min-w-0 flex-1 flex-col">
          <span className="truncate t-list text-foreground">{row.title}</span>
          <span className="truncate t-meta text-muted-foreground">{facts}</span>
        </span>
        <span className="inqtrix-research-label t-caption tabular-nums">{row.number ?? row.label}</span>
        {details && <ChevronRight className={cn('icon-xs shrink-0 transition-transform motion-reduce:transition-none',
          focused && 'rotate-90')} />}
      </button>
      {focused && details ? (
        <div className="flex flex-col gap-1.5 pl-9" data-research-source-detail>
          {row.snippet ? (
            <p className="t-meta text-muted-foreground">
              {row.kind === 'knowledge' ? d.knowledgePassage : t.agent.canvas.providerSnippet}: „{row.snippet}“
            </p>
          ) : null}
          {row.url ? (
            <a className="inline-flex w-fit items-center gap-1 t-meta text-brand hover:underline" href={row.url} rel="noreferrer noopener" target="_blank">
              <ExternalLink aria-hidden className="icon-xs" />
              {d.openSource}
            </a>
          ) : null}
        </div>
      ) : null}
    </li>
  )
}

function Sources({ focusLabel, onFocusLabel, rows }: {
  focusLabel: string | null
  onFocusLabel: (label: string | null) => void
  rows: { cited: SourceRow[]; examined: SourceRow[] }
}) {
  const { t } = useLocale()
  const d = t.deepResearch
  const { cited, examined } = rows
  if (cited.length === 0 && examined.length === 0) {
    return <p className="px-1 t-meta text-muted-foreground" data-research-sources-none>{d.noSourceRows}</p>
  }
  const item = (row: SourceRow) => (
    <SourceItem
      focused={row.label === focusLabel}
      key={row.label}
      onFocus={() => onFocusLabel(row.label === focusLabel ? null : row.label)}
      row={row}
    />
  )
  return (
    <div className="flex flex-col gap-3" data-research-sources>
      <ul aria-label={t.report.reportReferences} className="flex flex-col gap-1">{cited.map(item)}</ul>
      {examined.length > 0 ? (
        <section aria-label={t.report.examinedSources} className="flex flex-col gap-1" data-research-examined>
          <h3 className="px-1 t-caption text-muted-foreground">{t.report.examinedSources} · {examined.length}</h3>
          <ul className="flex flex-col gap-1">{examined.map(item)}</ul>
          <p className="px-1 t-meta text-muted-foreground">{d.examinedNote}</p>
        </section>
      ) : null}
    </div>
  )
}

/** The course of a research of the Agent Desk: the same as on its page while it ran. */
function AgentSteps({ runs, sessionId }: { runs: AgentRunRecord[]; sessionId: string }) {
  const { t } = useLocale()
  const steps = researchCourse(sessionId, runs)
  if (steps.length === 0) return <p className="px-1 t-meta text-muted-foreground" data-research-steps-none>{t.report.agentStepsEmpty}</p>
  return <Course steps={steps} />
}

function Steps({ run }: { run: ResearchRunRecord | null }) {
  const { locale, t } = useLocale()
  const events = run?.events ?? []
  if (events.length === 0) return <p className="px-1 t-meta text-muted-foreground" data-research-steps-none>{t.report.agentStepsEmpty}</p>
  const time = new Intl.DateTimeFormat(intlLocale(locale), { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  return (
    <ol className="inqtrix-research-steps" data-research-steps>
      {events.map((event) => (
        <li data-severity={event.severity} key={event.id}>
          {/* A warning and an error say so in the colour of a warning. */}
          <span className={cn('min-w-0 flex-1 t-meta', event.severity === 'warning' || event.severity === 'error' ? 'text-warning' : 'text-foreground')}>{event.title}</span>
          <time className="shrink-0 t-meta tabular-nums text-muted-foreground" dateTime={event.createdAt}>
            {time.format(new Date(event.createdAt))}
          </time>
        </li>
      ))}
    </ol>
  )
}
