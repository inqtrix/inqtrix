import { AtSign, Copy, Download, FileDown, FileText, MoreHorizontal, Share2, Trash2 } from '@/components/icons'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuCheckboxItem,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import type { ResearchRunRecord } from '@/features/project/types'
import { useLocale } from '@/i18n/LocaleProvider'
import { cn } from '@/lib/utils'
import type { ResearchEntry } from './researchLibrary'
import { fill } from '@/i18n/fill'

/** What can be done with a research, wherever it stands: its page, its
 * card, its row. A shared research is someone else's: it cannot be shared on
 * or deleted from here. */
export type ResearchActions = {
  onAsk: (entry: ResearchEntry) => void
  /** Opens the question before a research is deleted. */
  onDelete: (entry: ResearchEntry) => void
  onExport: (run: ResearchRunRecord, kind: 'markdown' | 'word') => void
  /** Offers its report under "@" in every conversation, or no longer. */
  onOffer: (entry: ResearchEntry, offered: boolean) => void
  /** Left out where sharing is off. */
  onShare?: (entry: ResearchEntry) => void
}

/** The menu "Mehr" of a research. */
export function ResearchMore({
  actions,
  className,
  entry,
  copyBlocked,
  onCopy,
  onOpen,
  run,
}: {
  actions: ResearchActions
  className?: string
  entry: ResearchEntry
  /** On a card or a row: the menu opens the research as well. */
  copyBlocked?: boolean
  onCopy?: () => void
  onOpen?: () => void
  run: ResearchRunRecord | null
}) {
  const { t } = useLocale()
  const d = t.deepResearch
  const hasReport = entry.end === 'done' && Boolean(run?.result?.markdown)
  // A research of the Agent Desk is opened and deleted from here; its export,
  // its offer under "@" and its sharing come with its report's contract.
  const earlier = entry.origin === 'earlier'
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          aria-label={fill(d.moreFor, { title: entry.title })}
          className={cn('shrink-0', className)}
          data-research-more={entry.id}
          size="icon"
          type="button"
          variant="ghost"
        >
          <MoreHorizontal />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end" data-research-menu>
        {/* On its page "Dazu fragen" has its own button in the head. */}
        {onOpen ? (
          <>
            <DropdownMenuItem onSelect={onOpen}>
              <FileText aria-hidden className="text-muted-foreground" />
              {d.open}
            </DropdownMenuItem>
            {earlier ? (
              <DropdownMenuItem disabled={!hasReport} onSelect={() => actions.onAsk(entry)}>
                <AtSign aria-hidden className="text-muted-foreground" />
                {d.ask}
              </DropdownMenuItem>
            ) : null}
            {earlier ? <DropdownMenuSeparator /> : null}
          </>
        ) : null}
        {onCopy && (
          <DropdownMenuItem disabled={copyBlocked} onSelect={onCopy}>
            <Copy aria-hidden className="text-muted-foreground" />
            {t.agent.canvas.copyMarkdown}
          </DropdownMenuItem>
        )}
        {earlier ? (
          <>
            <DropdownMenuItem disabled={!hasReport || !run} onSelect={() => run && actions.onExport(run, 'markdown')}>
              <Download aria-hidden className="text-muted-foreground" />
              {t.report.exportMarkdown}
            </DropdownMenuItem>
            <DropdownMenuItem disabled={!hasReport || !run} onSelect={() => run && actions.onExport(run, 'word')}>
              <FileDown aria-hidden className="text-muted-foreground" />
              {t.report.exportWord}
            </DropdownMenuItem>
            <DropdownMenuCheckboxItem
              checked={entry.offered}
              disabled={!hasReport}
              onCheckedChange={(checked) => actions.onOffer(entry, checked === true)}
              onSelect={(event) => event.preventDefault()}
            >
              {d.offer}
            </DropdownMenuCheckboxItem>
          </>
        ) : null}
        {entry.shared ? null : (
          <>
            {actions.onShare && earlier ? (
              <DropdownMenuItem onSelect={() => actions.onShare?.(entry)}>
                <Share2 aria-hidden className="text-muted-foreground" />
                {t.sharing.share}
              </DropdownMenuItem>
            ) : null}
            <DropdownMenuSeparator />
            <DropdownMenuItem className="text-destructive focus:text-destructive" onSelect={() => actions.onDelete(entry)}>
              <Trash2 aria-hidden className="text-destructive" />
              {t.common.delete}
            </DropdownMenuItem>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
