import { Binoculars, CheckCircle2 } from '@/components/icons'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { ExplorerSectionLabel } from '@/components/ui/explorer-list'
import { NavRow } from '@/components/ui/nav-row'
import { countLabel } from '@/i18n/plural'
import { useLocale } from '@/i18n/LocaleProvider'
import type { TranslationDictionary } from '@/i18n/translations'
import type { ResearchActivityItem } from './researchActivity'
import { activityWords, ProgressRing } from './ResearchLive'
import { fill } from '@/i18n/fill'

/** What the second line of a research says: where it is and what it does,
 * or that its report is ready. */
export function researchLine(item: ResearchActivityItem, t: TranslationDictionary): string {
  const d = t.deepResearch
  if (item.state === 'finished') return d.reportReady
  const words = activityWords(item.now, t)
  const place = item.now.activity === 'writes'
    ? (item.now.section !== null && item.now.sections !== null
      ? fill(d.sectionOf, { section: String(item.now.section), total: String(item.now.sections) })
      : null)
    : item.now.round !== null ? fill(d.roundOnly, { round: String(item.now.round) }) : null
  return [place, words.title].filter(Boolean).join(' · ')
}

function Row({ item, onOpen }: { item: ResearchActivityItem; onOpen: (id: string) => void }) {
  const { t } = useLocale()
  const line = researchLine(item, t)
  return (
    <button
      className="inqtrix-research-sidebar-row"
      data-research-sidebar-item={item.id}
      data-state={item.state}
      onClick={() => onOpen(item.id)}
      type="button"
    >
      {item.state === 'running' ? (
        <ProgressRing label={line} progress={item.now.progress} size="sm" />
      ) : (
        <CheckCircle2 aria-hidden className="icon-md shrink-0 text-success" />
      )}
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="truncate t-list-regular text-foreground">{item.title}</span>
        <span className="truncate t-meta text-muted-foreground" data-research-sidebar-line>{line}</span>
      </span>
    </button>
  )
}

/**
 * Above the sessions of the Agent Desk: the researches that run ("Läuft
 * gerade") and those that finished and were not opened yet ("Fertig"). The
 * rows read in two lines, unlike a conversation; a click leads to the
 * research's page from wherever one is. Only there while there is something.
 */
export function ResearchSidebarSection({ items, onOpen }: { items: readonly ResearchActivityItem[]; onOpen: (id: string) => void }) {
  const { t } = useLocale()
  const d = t.deepResearch
  const running = items.filter((item) => item.state === 'running')
  const finished = items.filter((item) => item.state === 'finished')
  if (items.length === 0) return null
  return (
    <div className="mt-3 flex shrink-0 flex-col gap-0.5 px-2" data-research-sidebar>
      {running.length > 0 ? (
        <section aria-label={d.groupRunning} className="flex flex-col gap-0.5">
          <ExplorerSectionLabel>{d.groupRunning}</ExplorerSectionLabel>
          {running.map((item) => <Row item={item} key={item.id} onOpen={onOpen} />)}
        </section>
      ) : null}
      {finished.length > 0 ? (
        <section aria-label={d.sectionFinished} className="flex flex-col gap-0.5">
          <ExplorerSectionLabel>{d.sectionFinished}</ExplorerSectionLabel>
          {finished.map((item) => <Row item={item} key={item.id} onOpen={onOpen} />)}
        </section>
      ) : null}
    </div>
  )
}

/** In the Editor the sidebar belongs to the files: a research there is one
 * row of the activity above the account, whose menu names each research. */
export function ResearchActivityRow({ items, onOpen }: { items: readonly ResearchActivityItem[]; onOpen: (id: string) => void }) {
  const { t } = useLocale()
  const d = t.deepResearch
  if (items.length === 0) return null
  const running = items.filter((item) => item.state === 'running').length
  const finished = items.length - running
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <NavRow
          data-research-activity-row
          icon={running > 0 ? Binoculars : CheckCircle2}
          label={running > 0 ? countLabel(running, d.researchRunningOne, d.researchRunning) : countLabel(finished, d.reportsReadyOne, d.reportsReady)}
        />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-72" side="top">
        <DropdownMenuLabel>{t.navigation.deepResearch}</DropdownMenuLabel>
        {items.map((item) => (
          <DropdownMenuItem data-research-activity-entry={item.id} key={item.id} onSelect={() => onOpen(item.id)}>
            <span className="min-w-0 flex-1 truncate">{item.title}</span>
            <span className="shrink-0 t-hint text-muted-foreground">{researchLine(item, t)}</span>
          </DropdownMenuItem>
        ))}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
