import type { ClaimMarkView } from '@/components/markdown/claimMarks'
import {
  agentArtifactReferences,
  linkifyAgentArtifactCitations,
  type AgentArtifactReference,
} from '@/features/agent/artifactCitations'
import type { AgentRunRecord } from '@/features/agent/model'
import { artifactClaimMarks, documentOutcome } from '@/features/agent/runPresentation'
import type { AgentReport } from './researchLibrary'
import type { SourceRow } from './researchSheet'
import { readingSources, isKnowledgeReference } from '@/features/agent'

/** What the page and the sheet show of a report of the Agent Desk. */
export type AgentReportView = {
  /** The report's text with its citations as links; null until it loaded. */
  original: string | null
  markdown: string | null
  references: AgentArtifactReference[]
  /** The statements the review marked in this text. */
  marks: ClaimMarkView[]
  /** The record of the review that read the report, in the server's words;
   * null where none arrived. */
  outcome: AgentRunRecord['outcome'] | null
}

export function agentReportView(report: AgentReport | null): AgentReportView {
  if (!report) return { original: null, markdown: null, marks: [], outcome: null, references: [] }
  const references = agentArtifactReferences(report.artifact.refs)
  // The marks describe the text the run delivered, never an edit of it.
  const shown = documentOutcome(report.run.outcome, report.artifact)
  const marks = artifactClaimMarks(shown, report.artifact).map(({ note, quote, state }) => ({ note, quote, state }))
  const body = report.artifact.contentMarkdown
  return {
    original: body ?? null,
    markdown: body === undefined ? null : linkifyAgentArtifactCitations(body, references),
    marks,
    outcome: report.run.outcome ?? null,
    references,
  }
}

function domainOf(url: string): string {
  try {
    return new URL(url).hostname.replace(/^www\./, '')
  } catch {
    return url
  }
}

/** The sources of a report of the Agent Desk: the references it carries, by
 * their label. A source of the web shows what the search provider said about
 * it; a source of the knowledge shows its passage. */
export function agentSourceRows(view: AgentReportView): SourceRow[] {
  const reading = readingSources(view.original ?? '', view.references, 'en')
  return reading.groups.flatMap(group => group.references.map((reference): SourceRow => {
      const knowledge = isKnowledgeReference(reference)
      const domain = !knowledge && reference.url ? domainOf(reference.url) : ''
      return {
        cited: true,
        domain,
        kind: knowledge ? 'knowledge' : 'web',
        label: reference.label,
        snippet: (knowledge ? reference.excerpt : reference.providerSnippet)?.trim() || null,
        tier: null,
        times: reading.counts.get(reference.label) ?? 0,
        number: group.number,
        title: reference.title.trim() || domain || reference.label,
        url: knowledge ? null : reference.url,
      }
    }))

}
