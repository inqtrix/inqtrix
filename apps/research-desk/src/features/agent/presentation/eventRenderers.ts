/**
 * How the desk shows a run event type it has no handler of its own for: the
 * register of the server's event catalog.
 *
 * The server publishes every type of its catalog (`/v1/capabilities` ->
 * `events`; the snapshot `tests/fixtures/registry_manifest.json`). A type the
 * reducer handles itself (`CORE_HANDLERS` in `events.ts`) is applied there;
 * every other type the catalog names shows as its entry's `presentation`
 * says, from a translation key and payload fields and never from the type's
 * name: one row per value of its `entity_key`, or no row at all. A type the
 * catalog does not name is applied nowhere, only counted.
 *
 * A transcript line of the runtime is worded here as well, from the template
 * its event names (`narrationText`).
 */
import type { RunEventCatalogEntry } from '@/features/researchRuns'
import { fill } from '@/i18n/fill'
import { isLocale } from '@/i18n/locales'
import { countLabel } from '@/i18n/plural'
import { translations } from '@/i18n/translations'
import { asFiniteNumber, asString } from '@/lib/coerce'
import type { AgentRunOutcome, AgentStepEntry } from '../model'
import { agentTierIdOf, tierLabel } from '../runSetupLabels'

let registered: readonly RunEventCatalogEntry[] | null | undefined
let byType = new Map<string, RunEventCatalogEntry>()

/** Replace the register with the catalog the server publishes. The desk
 * registers it as the capabilities arrive, before a run's events apply. */
export function registerEventCatalog(
  entries: readonly RunEventCatalogEntry[] | null | undefined,
): void {
  if (entries === registered) return
  registered = entries
  byType = new Map((entries ?? []).map((entry) => [entry.type, entry]))
}

/** The catalog entry of a type; undefined for a type the catalog does not name. */
export function eventSpec(type: string): RunEventCatalogEntry | undefined {
  return byType.get(type)
}

/** The row an event of *spec*'s type shows, or undefined where its type shows
 * none. A type that names an entity keeps one row per entity: the row's
 * `activityKey` is the type and the entity, so a later event updates it. */
export function presentedStep(
  spec: RunEventCatalogEntry,
  data: Record<string, unknown>,
): Omit<AgentStepEntry, 'at' | 'seq'> | undefined {
  const { detail_fields: detailFields, label_key: labelKey, timeline } = spec.presentation
  if ((timeline !== 'step' && timeline !== 'notice') || !labelKey) return undefined
  const detail = detailFields.map((field) => fieldText(data[field])).filter(Boolean).join(' · ')
  const entity = spec.entity_key ? fieldText(data[spec.entity_key]) : ''
  return {
    kind: 'presented',
    labelKey,
    ...(detail ? { detail } : {}),
    ...(entity ? { activityKey: `${spec.type}:${entity}` } : {}),
  }
}

function fieldText(value: unknown): string {
  const number = asFiniteNumber(value)
  return number === undefined ? (asString(value)?.trim() ?? '') : String(number)
}

/** The slot a line that names the run's outcome record fills from that
 * record: its summary, so the line says what the record says. */
export const OUTCOME_SLOT = 'summary'

/**
 * The words of a narration line. The model's prose, and the server's in a
 * row stored before lines were templates, show as they came. A runtime line
 * is worded from its template in the line's own language, never the
 * interface's: the run's answer language, as the server's prose was before.
 * A template with a count takes its singular twin (`…One`) for one, a code
 * reads in words (`agent.narrationCodes`), a number with the language's
 * digit grouping, and a line that names the run's outcome record fills its
 * summary from it. A line with a template, a code or a value the desk does
 * not have says nothing, also while the record it names has not arrived.
 */
export function narrationText(entry: AgentStepEntry, outcome?: AgentRunOutcome): string {
  if (entry.text) return entry.text
  const key = entry.templateKey
  if (!key) return ''
  const locale = isLocale(entry.language) ? entry.language : 'en'
  const templates: Readonly<Record<string, string>> = translations[locale].agent.narrationTemplates
  const codes: Readonly<Record<string, Readonly<Record<string, string>>>> = translations[locale].agent.narrationCodes
  if (!Object.hasOwn(templates, key)) return ''
  const params = entry.params ?? {}
  const values: Record<string, string> = {}
  for (const [name, value] of Object.entries(params)) {
    if (name === 'tier') {
      const tier = agentTierIdOf(value)
      values[name] = tier ? tierLabel(tier, translations[locale]) : translations[locale].agent.timeline.unknownTier
      continue
    }
    const words = Object.hasOwn(codes, name) ? codes[name] : undefined
    if (words && !Object.hasOwn(words, String(value))) return ''
    values[name] = words ? words[String(value)] : typeof value === 'number' ? value.toLocaleString(locale) : value
  }
  if (outcome && entry.related?.some((ref) => ref.kind === 'entity' && ref.key === outcome.outcomeId)) {
    values[OUTCOME_SLOT] = outcome.summary
  }
  const one = `${key}One`
  const template = Object.hasOwn(templates, one) && typeof params.count === 'number'
    ? countLabel(params.count, templates[one], templates[key], values.count)
    : templates[key]
  const text = fill(template, values)
  // A slot nothing filled leaves the line unsaid rather than half said.
  return /\{[A-Za-z_]+\}/.test(text) ? '' : text
}
