import type { CSSProperties, ReactNode } from 'react'

import { countLabel } from '@/i18n/plural'
import { useLocale } from '@/i18n/LocaleProvider'
import type { TranslationDictionary } from '@/i18n/translations'
import { cn } from '@/lib/utils'
import {
  CLAIM_STATES,
  SOURCE_TIERS,
  type ClaimState,
  type ResearchFigures as Figures,
  type SourceTierKey,
} from './researchLibrary'
import type { SheetView } from './researchSheet'
import { fill } from '@/i18n/fill'

/** What each figure opens in the sheet. */
const FIGURE_VIEW: Record<'claims' | 'confidence' | 'searches' | 'sources', SheetView> = {
  claims: 'claims',
  confidence: 'overview',
  searches: 'steps',
  sources: 'sources',
}

/** The words of a statement's state, as the research names them. */
export function claimStateWord(state: ClaimState, t: TranslationDictionary): string {
  const r = t.report
  return state === 'verified'
    ? r.claimStatusVerified
    : state === 'attributed'
      ? r.claimStatusAttributed
      : state === 'contested' ? r.claimStatusContested : r.claimStatusUnverified
}

export function tierWord(tier: SourceTierKey, t: TranslationDictionary): string {
  return t.deepResearch.tiers[tier]
}

/** What a bar says in words: each part with its count, in the bar's order. */
function said<K extends string>(order: readonly K[], counts: Record<K, number>, word: (key: K) => string): string[] {
  return order.filter((key) => counts[key] > 0).map((key) => `${counts[key]} ${word(key)}`)
}

/**
 * A thin bar of parts, one per kind, each as wide as its count. Colour never
 * says the kinds alone: the bar names them as its label and its tooltip.
 */
function StackBar<K extends string>({
  counts,
  empty,
  kind,
  order,
  word,
}: {
  counts: Record<K, number>
  /** What the bar says while it holds nothing. */
  empty: string
  kind: 'claims' | 'sources'
  order: readonly K[]
  word: (key: K) => string
}) {
  const words = said(order, counts, word)
  return (
    <span
      aria-label={words.join(', ') || empty}
      className="inqtrix-fbar"
      data-bar={kind}
      data-empty={words.length === 0 ? '' : undefined}
      role="img"
      title={words.join(' · ') || undefined}
    >
      {order.map((key) => (
        <i
          data-part={key}
          data-zero={counts[key] > 0 ? undefined : ''}
          key={key}
          style={{ flexGrow: counts[key] } as CSSProperties}
        />
      ))}
    </span>
  )
}

export function ClaimBar({ states }: { states: Figures['claimStates'] }) {
  const { t } = useLocale()
  return <StackBar counts={states} empty={t.deepResearch.noClaims} kind="claims" order={CLAIM_STATES} word={(state) => claimStateWord(state, t)} />
}

export function SourceBar({ tiers }: { tiers: Figures['tiers'] }) {
  const { t } = useLocale()
  return <StackBar counts={tiers} empty={t.deepResearch.noSources} kind="sources" order={SOURCE_TIERS} word={(tier) => tierWord(tier, t)} />
}

/** Ten steps of confidence; before the first judgement none is lit. */
export function ConfidenceMeter({ value }: { value: number | null }) {
  const { t } = useLocale()
  const d = t.deepResearch
  return (
    <span
      aria-label={value === null ? d.notJudged : fill(d.confidenceOf, { value: String(value) })}
      className="inqtrix-fbar"
      data-bar="meter"
      role="img"
    >
      {Array.from({ length: 10 }, (_, index) => (
        <i data-on={value !== null && index < value ? '' : undefined} key={index} />
      ))}
    </span>
  )
}

/** One tick per search. Ticks count; they never fill the width like a bar of progress. */
export function SearchTicks({ count }: { count: number | null }) {
  const { t } = useLocale()
  const d = t.deepResearch
  const n = count ?? 0
  return (
    <span
      aria-label={n > 0 ? countLabel(n, d.searchesCountOne, d.searchesCount) : d.noSearches}
      className="inqtrix-fbar"
      data-bar="ticks"
      data-empty={n > 0 ? undefined : ''}
      role="img"
    >
      {Array.from({ length: n }, (_, index) => <i key={index} />)}
    </span>
  )
}

/** The value of a figure: the number, or "–" where the run reported none. */
function value(number: number | null): string {
  return number === null ? '–' : String(number)
}

/** The words under each figure, as a finished research states them. */
export function figureWords(figures: Figures, t: TranslationDictionary, unreviewed = false) {
  const d = t.deepResearch
  const weak = figures.claimStates.unverified
  const verified = figures.claimStates.verified
  return {
    // A report no review read says so first; its statements are not checked.
    claims: unreviewed
      ? { text: d.unreviewed, tone: 'attention' as const }
      : weak > 0
      ? { text: countLabel(weak, d.weakOne, d.weak), tone: 'attention' as const }
      : verified > 0
        ? { text: countLabel(verified, d.verifiedOne, d.verified), tone: null }
        : { text: figures.claims > 0 ? countLabel(figures.claims, d.claimsCountOne, d.claimsCount) : d.noClaims, tone: null },
    confidence: figures.rounds !== null && figures.rounds > 0
      ? countLabel(figures.rounds, d.afterRoundsOne, d.afterRounds)
      : figures.confidence === null ? d.notJudged : '',
    searches: [
      figures.rounds !== null && figures.rounds > 0 ? countLabel(figures.rounds, d.roundsOne, d.rounds) : null,
      figures.minutes !== null ? countLabel(figures.minutes, d.minutesOne, d.minutes) : null,
    ].filter(Boolean).join(' · '),
    // Every number has its words: the sources the report cites; while it runs,
    // how many are primary, or that none has been seen yet.
    sources: figures.cited !== null
      ? countLabel(figures.cited, d.citedOne, d.cited)
      : !figures.sources
        ? d.noSources
        : figures.tiers.primary > 0 ? countLabel(figures.tiers.primary, d.primaryCountOne, d.primaryCount) : '',
  }
}

/**
 * The four figures of a research in one row under its question: confidence,
 * statements, sources, searches. Each has its label, its number, a thin bar
 * and a line of words; on a narrow page they stand two by two.
 */
export function FigureStrip({
  active = null,
  figures,
  muted = false,
  onOpen,
  unreviewed = false,
}: {
  /** The view of the sheet that is open; its figure stays marked. */
  active?: SheetView | null
  figures: Figures
  muted?: boolean
  /** Opens what belongs to a figure in the sheet; without it the figures are text. */
  onOpen?: (view: SheetView) => void
  /** No review read the report: the statements say "Ohne Prüfung". */
  unreviewed?: boolean
}) {
  const { t } = useLocale()
  const d = t.deepResearch
  const words = figureWords(figures, t, unreviewed)
  const cell = (
    key: 'claims' | 'confidence' | 'searches' | 'sources',
    label: string,
    number: string,
    unit: string | null,
    bar: ReactNode,
    line: string,
    tone: 'attention' | null = null,
  ) => {
    const view = FIGURE_VIEW[key]
    const parts = (
      <>
        <span className="t-meta text-muted-foreground">{label}</span>
        <span className="inqtrix-fig-value t-list">
          {number}
          {unit ? <span className="t-meta text-muted-foreground">{unit}</span> : null}
        </span>
        {bar}
        <span className="inqtrix-fig-line t-meta" title={line || undefined}>{line}</span>
      </>
    )
    return onOpen ? (
      <button
        aria-pressed={active === view}
        className="inqtrix-fig"
        data-figure={key}
        data-tone={tone ?? undefined}
        onClick={() => onOpen(view)}
        type="button"
      >
        {parts}
      </button>
    ) : (
      <div className="inqtrix-fig" data-figure={key} data-tone={tone ?? undefined}>{parts}</div>
    )
  }
  return (
    <div className={cn('inqtrix-figs', muted && 'opacity-60')} data-figures>
      {cell('confidence', d.confidence, value(figures.confidence), figures.confidence === null ? null : '/10',
        <ConfidenceMeter value={figures.confidence} />, words.confidence)}
      {cell('claims', d.claims, String(figures.claims), null, <ClaimBar states={figures.claimStates} />,
        words.claims.text, words.claims.tone)}
      {cell('sources', d.sources, value(figures.sources), null, <SourceBar tiers={figures.tiers} />, words.sources)}
      {cell('searches', d.searches, value(figures.searches), null, <SearchTicks count={figures.searches} />, words.searches)}
    </div>
  )
}
