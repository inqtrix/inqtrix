import { changedLabel } from '@/features/promptLibrary/templates'
import { countLabel } from '@/i18n/plural'
import type { TranslationDictionary } from '@/i18n/translations'
import type { ResearchEntry } from './researchLibrary'

/** How long and how deep a research went; what the run did not report is
 * left out. A card, the page and the search tell a research apart by it. */
export function researchExtent(entry: ResearchEntry, t: TranslationDictionary): string[] {
  const d = t.deepResearch
  return [
    entry.figures.minutes === null ? null : countLabel(entry.figures.minutes, d.minutesOne, d.minutes),
    entry.depth === 'tief' ? t.agent.composer.tierTief : entry.depth === 'gruendlich' ? t.agent.composer.tierGruendlich : null,
  ].filter((part): part is string => part !== null)
}

/** When, how long and how deep, as a card and the page's quiet line say it. */
export function researchFacts(entry: ResearchEntry, now: number, locale: string, t: TranslationDictionary): string {
  return [changedLabel(Date.parse(entry.createdAt), now, locale, t), ...researchExtent(entry, t)].filter(Boolean).join(' · ')
}

/** The figures of a card in one line: confidence, sources, statements. */
export function cardFigures(entry: ResearchEntry, t: TranslationDictionary): string[] {
  const d = t.deepResearch
  const f = entry.figures
  return [
    f.confidence === null ? null : `${d.confidence} ${f.confidence}/10`,
    f.sources === null ? null : countLabel(f.sources, d.sourcesCountOne, d.sourcesCount),
    f.claims > 0 ? countLabel(f.claims, d.claimsCountOne, d.claimsCount) : null,
  ].filter((part): part is string => part !== null)
}
