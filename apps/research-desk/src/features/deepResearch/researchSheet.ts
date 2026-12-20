import { reportSources } from '@/features/agent'
import type { ResearchRunRecord } from '@/features/project/types'
import type { ResearchRunSnapshot } from '@/features/researchRuns/types'
import { CLAIM_STATES, SOURCE_TIERS, type ClaimState, type SourceTierKey } from './researchLibrary'

/** What the sheet beside a research shows: one of four views. */
export type SheetView = 'overview' | 'claims' | 'sources' | 'steps'
export const SHEET_VIEWS: readonly SheetView[] = ['overview', 'claims', 'sources', 'steps']

/** A source of a report as the sheet lists it. */
export type SourceRow = {
  /** The label the report cites it by ("E13"). */
  number?: number
  label: string
  title: string
  /** Where it comes from: the site without "www."; empty for the knowledge. */
  domain: string
  /** A page of the web, or a passage of the project's knowledge. */
  kind: 'knowledge' | 'web'
  /** The page; null for a passage of the knowledge. */
  url: string | null
  tier: SourceTierKey | null
  /** How often the report cites it. */
  times: number
  /** What the search provider said about it, or the passage of the knowledge. */
  snippet: string | null
  cited: boolean
}

function domainOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}

function labelNumber(label: string): number {
  const digits = /\d+/.exec(label)?.[0]
  return digits ? Number(digits) : Number.MAX_SAFE_INTEGER
}

const escape = (text: string) => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')

/** How often a report cites a label as a link: "[E13](…)". */
export function timesCited(markdown: string | undefined, label: string): number {
  if (!markdown) return 0
  return markdown.match(new RegExp(`\\[${escape(label)}\\]\\(`, 'g'))?.length ?? 0
}

/** The sources of a finished run: those the report cites, by their label,
 * then those the run looked at and the report does not cite. */
export function sourceRows(run: ResearchRunRecord | null): { cited: SourceRow[]; examined: SourceRow[] } {
  const references = run?.result?.references ?? []
  const markdown = run?.result?.markdown
  const reading = reportSources(markdown ?? '', references, 'en')
  const positions = new Map(reading.groups.flatMap(group =>
    group.references.map(ref => [ref.label, group.number] as const)))
  const rows = references.map((reference): SourceRow => {
    const domain = domainOf(reference.url)
    const tier = SOURCE_TIERS.find((key) => key === reference.tier) ?? null
    return {
      cited: reference.cited !== false,
      domain,
      kind: 'web',
      label: reference.label,
      snippet: reference.provider_snippet?.trim() || reference.excerpt?.trim() || null,
      tier,
      times: reading.counts.get(reference.label) ?? 0,
      number: positions.get(reference.label),
      title: reference.title?.trim() || domain,
      url: reference.url,
    }
  })
  const byLabel = (a: SourceRow, b: SourceRow) => labelNumber(a.label) - labelNumber(b.label) || a.label.localeCompare(b.label)
  return {
    cited: rows.filter(row => row.cited && positions.has(row.label))
      .sort((a, b) => (a.number ?? 0) - (b.number ?? 0)),
    examined: rows.filter((row) => !row.cited).sort(byLabel),
  }
}

/** A statement the run kept, as the sheet lists it. */
export type ClaimRow = {
  text: string
  state: ClaimState | null
  reason: string
  support: number
  contradict: number
}

export function claimRows(run: ResearchRunRecord | null): ClaimRow[] {
  return (run?.result?.topClaims ?? []).map((claim) => ({
    contradict: claim.contradict_count,
    reason: claim.status_reason?.trim() ?? '',
    state: CLAIM_STATES.find((state) => state === claim.status) ?? null,
    support: claim.support_count,
    text: claim.text,
  }))
}

/** The facts of the overview that are not figures of the strip. */
export type OverviewFacts = {
  /** Share of the run's subquestions covered, 0 to 1. */
  coverage: number | null
  /** The run's score for the quality of its sources, 0 to 1. */
  sourceQuality: number | null
  /** What the report stands on, as the server names it. */
  basis: string | null
  providerOnly: number | null
  cited: number | null
  /** The ceiling the evidence put on the confidence, with its reasons. */
  cap: { reasons: string[]; value: number } | null
  tokens: number | null
  seconds: number | null
}

const known = (value: unknown): number | null => (typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null)

export function overviewFacts(run: ResearchRunRecord | null): OverviewFacts {
  const metrics = run?.result?.metrics
  const snapshot = run?.snapshot
  const cap = known(metrics?.confidence_cap)
  const prompt = known(metrics?.prompt_tokens)
  const completion = known(metrics?.completion_tokens)
  return {
    basis: metrics?.evidence_basis ?? null,
    cap: cap === null ? null : { reasons: metrics?.confidence_cap_reasons ?? [], value: cap },
    cited: known(metrics?.cited_reference_count),
    coverage: known(metrics?.aspect_coverage) ?? known(snapshot?.aspect_coverage),
    providerOnly: known(metrics?.provider_only_reference_count),
    seconds: known(metrics?.elapsed_seconds) ?? known(run?.durationSeconds),
    sourceQuality: known(metrics?.sources?.quality_score) ?? known(snapshot?.source_quality_score),
    tokens: known(run?.result?.usage?.total_tokens)
      ?? (prompt !== null && completion !== null ? prompt + completion : null),
  }
}

/** The facts of the overview of a research of the Agent Desk: what its
 * research reported last. Basis, ceiling and tokens stand only in the result
 * of a run of the research surface. */
export function snapshotOverviewFacts(snapshot: ResearchRunSnapshot | undefined, seconds: number | null): OverviewFacts {
  return {
    basis: null,
    cap: null,
    cited: null,
    coverage: known(snapshot?.aspect_coverage),
    providerOnly: null,
    seconds,
    sourceQuality: known(snapshot?.source_quality_score),
    tokens: null,
  }
}

/** The label a link of the report cites, where its words are one of the
 * report's labels ("E13"); null for any other link. */
export function citedLabel(text: string | null | undefined, labels: ReadonlySet<string>): string | null {
  const label = text?.trim() ?? ''
  return labels.has(label) ? label : null
}
