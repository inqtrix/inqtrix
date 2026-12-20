import { useState } from 'react'
import { ChevronRight } from '@/components/icons'
import { CitationGroupList, citationViews, groupCitationsByDocument, firstOpenableCitation } from '@/features/knowledge'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { cn } from '@/lib/utils'
import { AgentDisclosure } from './AgentDisclosure'
import { agentReferenceAsKnowledge, isKnowledgeReference } from './artifactCitations'
import { WebEvidenceSourceRow } from './WebEvidenceSourceRow'
import type { ReadingSource, readingSources } from './sourceList'
import { taskResultReferenceGroups } from './taskResultReferences'

function SourceDetail({ group, open }: { group: ReadingSource; open: (label: string) => void }) {
  const { t } = useLocale()
  if (isKnowledgeReference(group.references[0])) {
    const views = citationViews(group.references.map(agentReferenceAsKnowledge), [], t.knowledge.viewerSection)
    return <CitationGroupList activeKey={null}
      groups={groupCitationsByDocument(views.map(view => ({ ...view, canOpen: true })))}
      onOpen={view => open(view.label)}
      onOpenDocument={document => {
        const first = firstOpenableCitation(document)
        if (first) open(first.label)
      }} />
  }
  const sources = taskResultReferenceGroups(group.references.map(ref => ({
    ...ref, query_id: ref.queryId, citation_id: ref.citationId, grounded_support: ref.groundedSupport,
    provider_snippet: ref.providerSnippet, source_id: ref.sourceId,
  })))
  return sources.map(item => item.kind === 'web' && <WebEvidenceSourceRow
    key={item.reference.key} reference={item.reference}
    onInspect={() => open(item.reference.label ?? group.references[0].label)} />)
}

/** A short title and locator on one baseline. Only the open row needs
 * the passage, provenance and navigation of the detailed reader. */
export function AgentSources({ reading, onOpenEvidence, folded = false }: {
  reading: ReturnType<typeof readingSources>
  onOpenEvidence: (label: string) => void
  folded?: boolean
}) {
  const { t } = useLocale()
  const [expanded, setExpanded] = useState(!folded)
  const { groups } = reading
  if (!groups.length) return null
  return (
    <section className="mt-3 max-w-4xl border-t border-border/70 pt-1.5" data-testid="agent-sources">
      <button type="button" aria-expanded={expanded} onClick={() => setExpanded(current => !current)}
        className="flex min-h-control-sm items-center gap-1 t-label text-muted-foreground hover:text-foreground">
        {reading.basis ? t.agent.canvas.basis : countLabel(groups.length,
          t.agent.timeline.sourcesSummaryOne, t.agent.timeline.sourcesSummary)}
        <ChevronRight className={cn('icon-xs transition-transform motion-reduce:transition-none', expanded && 'rotate-90')} />
      </button>
      {expanded && <ol>
        {groups.map(group => <li key={group.references[0].label}>
          <AgentDisclosure className="px-1 hover:bg-accent/50 rounded-md"
            icon={<span className="text-brand t-label tabular-nums">[{group.number}]</span>}
            summary={<span className="block text-left font-normal [overflow-wrap:anywhere]">
              <span className="t-list text-foreground">{group.title}</span>
              {group.details && <span className="ml-2 inline-block t-meta">{group.details}</span>}
            </span>}>
            <SourceDetail group={group} open={onOpenEvidence} />
          </AgentDisclosure>
        </li>)}
      </ol>}
    </section>
  )
}
