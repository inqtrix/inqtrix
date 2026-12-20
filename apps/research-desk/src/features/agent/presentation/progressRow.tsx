/**
 * The progress of one open scope, as a row under the step it belongs to.
 *
 * A frame (`inqtrix.operation.progress`) shows only in the words of the contract's vocabulary:
 * the stage its operation declares (`Presentation.progress`, published with the operation), the
 * unit and the facts it counts, the kinds and titles of the partial results it names, and the
 * glyph its operation declares. No name of an operation, a stage, a scope or a reference stands
 * in it (`architecture/noBackendNames.test.ts`): a stage nobody declared, or a unit or kind the
 * desk has no words for, shows nothing. The liveness the host counted for the scope (its provider
 * requests, its retries, its last activity) is a quiet line of its own.
 */
import { BookSearch, FileText, Globe2, PanelRightOpen, Search } from '@/components/icons'
import { fill } from '@/i18n/fill'
import { countLabel } from '@/i18n/plural'
import type { Locale, TranslationDictionary } from '@/i18n/translations'
import { formatClockTime } from '@/lib/time'

import type { AgentProgressEntry, AgentProgressFrame, AgentProgressRef } from '../model'
import {
  describeOperation,
  describeProgressScope,
  translationAt,
  type IconKey,
  type OperationDescriptor,
} from './operationDescriptors'

/** The facts of the contract, in the order a row names them. */
const FACT_ORDER = ['results', 'sources', 'references', 'claims', 'skipped', 'failed'] as const

/** The declaration that words a frame: its operation's, or the kernel row of its run scope. */
function frameDescriptor(entry: AgentProgressEntry): OperationDescriptor | undefined {
  return entry.scope === 'run'
    ? describeProgressScope(entry.scopeId)
    : describeOperation(entry.frame.operationId)
}

/** The words of a frame's stage, as its operation declares them; none for a stage nobody declared. */
export function progressStageLabel(entry: AgentProgressEntry, t: TranslationDictionary): string | undefined {
  const stage = entry.frame.stage
  const stages = frameDescriptor(entry)?.progressStages
  return stage && stages && Object.hasOwn(stages, stage) ? translationAt(t, stages[stage]) : undefined
}

/** How far a scope or a call got, in its unit: "3/12 Abschnitte", the count alone while the total is
 * unknown, the bare numbers for a unit the desk has no words for. */
export function progressAmount(
  done: number | undefined,
  total: number | undefined,
  unit: string | undefined,
  t: TranslationDictionary,
): string {
  const units = t.agent.progress.units as Readonly<Record<string, string>>
  const known = unit !== undefined && Object.hasOwn(units, unit) && Object.hasOwn(units, `${unit}One`)
  const words = (count: number, shown: string) => (
    known ? countLabel(count, units[`${unit}One`], units[unit], shown) : shown
  )
  if (total !== undefined && total > 0) return words(total, `${done ?? 0}/${total}`)
  return done !== undefined && done > 0 ? words(done, String(done)) : ''
}

/** The facts a scope or a call counted, each in its words, in the order of the contract. */
export function progressFacts(
  facts: Readonly<Record<string, number>> | undefined,
  t: TranslationDictionary,
): string[] {
  const words = t.agent.progress.facts
  return FACT_ORDER.flatMap((fact) => {
    const count = facts?.[fact]
    return count === undefined ? [] : [countLabel(count, words[`${fact}One`], words[fact])]
  })
}

function referenceText(ref: AgentProgressRef, t: TranslationDictionary): string {
  const kinds = t.agent.progress.refs as Readonly<Record<string, string>>
  return ref.title && Object.hasOwn(kinds, ref.kind) ? fill(kinds[ref.kind], { title: ref.title }) : ''
}

/** The line of a frame: its stage, how far it got, its facts, and the newest partial results it names.
 * The stage of a scope of the run itself, the model turn's, is what the head of the run says
 * (`runHeadline`), so its row does not say it twice. */
export function progressLine(entry: AgentProgressEntry, t: TranslationDictionary): string {
  const { frame } = entry
  return [
    entry.scope === 'run' ? undefined : progressStageLabel(entry, t),
    progressAmount(frame.done, frame.total, frame.unit ?? frameDescriptor(entry)?.progressUnit, t),
    ...progressFacts(frame.facts, t),
    ...frame.latest.map((ref) => referenceText(ref, t)),
  ].filter(Boolean).join(' · ')
}

/** The liveness of a scope as one line: its provider requests, its retries, and its last activity. */
export function livenessLine(
  liveness: AgentProgressFrame['liveness'],
  t: TranslationDictionary,
  locale: Locale,
): string {
  if (!liveness) return ''
  if (liveness.capacitySince !== undefined) return t.agent.activity.capacity
  const words = t.agent.progress
  return [
    countLabel(liveness.providerCalls, words.callsOne, words.calls),
    liveness.retries > 0 ? countLabel(liveness.retries, words.retriesOne, words.retries) : '',
    liveness.lastAttemptAt !== undefined
      ? fill(words.lastAttempt, { time: formatClockTime(liveness.lastAttemptAt, locale) })
      : '',
  ].filter(Boolean).join(' · ')
}

/** The glyph of an icon key, as an operation declares it. */
export function KeyGlyph({ iconKey }: { iconKey: IconKey }) {
  switch (iconKey) {
    case 'web':
      return <Globe2 className="mt-0.5 icon-xs shrink-0" />
    case 'knowledge':
      return <BookSearch className="mt-0.5 icon-xs shrink-0" />
    case 'document':
      return <FileText className="mt-0.5 icon-xs shrink-0" />
    case 'canvas':
      return <PanelRightOpen className="mt-0.5 icon-xs shrink-0" />
    case 'generic':
      return <Search className="mt-0.5 icon-xs shrink-0" />
  }
}

/** The progress below a step shares the icon on the step itself. */
export function ProgressRow({
  entry,
  locale,
  t,
}: {
  entry: AgentProgressEntry
  locale: Locale
  t: TranslationDictionary
}) {
  const line = progressLine(entry, t)
  const liveness = entry.frame.liveness?.capacitySince === undefined ? livenessLine(entry.frame.liveness, t, locale) : ''
  if (!line && !liveness) return null
  return (
    <div className="pl-5 t-meta text-muted-foreground" data-testid="agent-progress-row">
      {line && <p className="min-w-0 break-words">{line}</p>}
      {liveness && (
        <p className="t-hint text-muted-foreground" data-testid="agent-progress-liveness">
          {liveness}
        </p>
      )}
    </div>
  )
}
