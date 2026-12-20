import { canonicalizeCitationGroups, prosePieces } from '@/components/markdown/citationGrammar'
import { agentArtifactReferences, isAgentCitationLabel, type AgentArtifactReference } from './artifactCitations'
import { safeEvidenceHttpUrl } from './evidenceProvenance'

type Entry = AgentArtifactReference
export type ReadingSource = {
  number: number
  title: string
  details: string
  references: Entry[]
}
type Reading = {
  groups: ReadingSource[]
  counts: Map<string, number>
  linked: string
  markdown: string
  selectable: string
  originalQuote: (quote: string) => string
  tail: string
  basis: boolean
}

function address(ref: Entry) {
  if (ref.documentId || !ref.url || /\/v1\/sources\//.test(ref.url)) return null
  const safe = safeEvidenceHttpUrl(ref.url)
  if (!safe) return null
  const url = new URL(safe)
  return url.username || url.password ? null : safe
}

function where(ref: Entry, de: boolean) {
  if (!ref.documentId) return ''
  if (ref.pageNumber != null && ref.pageNumber > 0) return (de ? 'S. ' : 'p. ') + ref.pageNumber
  if (ref.chunkIndex != null && ref.chunkIndex >= 0) return (de ? 'Abschnitt ' : 'section ') + (ref.chunkIndex + 1)
  return ''
}

function locations(group: Entry[], de: boolean) {
  const values = new Map<string, Set<string>>()
  for (const ref of group) {
    const place = where(ref, de)
    if (!place) continue
    const [key, number] = place.split(' ')
    if (!values.has(key)) values.set(key, new Set())
    values.get(key)!.add(number)
  }
  return [...values].map(([key, numbers]) => key + ' ' + [...numbers].join(', ')).join('. ')
}

function escapeTitle(title: string) {
  return title.trim().replace(/\s+/g, ' ').replace(/[\\[\]*_<>|$~#]/g, '\\$&')
}

function domainName(value: string) {
  return value.trim().toLowerCase().replace(/^www\./, '')
}

function sourceTitle(ref: Entry, de: boolean) {
  if (ref.documentId) {
    return ref.title === ref.documentId || ref.title === ref.url || ref.title.includes('://')
      ? de ? 'Dokument' : 'Document'
      : ref.title
  }
  const link = address(ref)
  return ref.title === ref.url || ref.title === ref.label
    ? link ? new URL(link).hostname : de ? 'Quelle nicht verfügbar' : 'Source unavailable'
    : ref.title
}

/** Recognise the linked bibliography of a stored report only when its
 * entries resolve to the report's own destinations. Keep any afterword. */
function splitReport(text: string, refs: Map<string, Entry>) {
  const heading = /^## (?:References|Referenzen)[ \t]*\r?\n(?:[ \t]*\r?\n)*/gm
  const row = /[-*] \[([KWE][0-9]+)\]\((https?:\/\/\S+?)\)(?:[ \t]+[—–-][ \t]+([^\r\n]*))?[ \t]*(?:\r?\n|$)/y
  const prose = prosePieces(text).map(p => p.prose ? p.text : ' '.repeat(p.text.length)).join('')
  for (const found of prose.matchAll(heading)) {
    const labels: string[] = []
    let end = found.index + found[0].length
    for (;;) {
      row.lastIndex = end
      const item = row.exec(text)
      if (!item) break
      const ref = refs.get(item[1])
      if (!ref || address(ref) !== safeEvidenceHttpUrl(item[2])) break
      const target = address(ref)
      if (!target || (item[3] && ![ref.title, domainName(new URL(target).hostname)].includes(item[3].trim()))) break
      labels.push(item[1])
      end = row.lastIndex
    }
    const tail = text.slice(end)
    if (labels.length && !/^[-*] /.test(tail) && !/\[[KWE]\d+\]/.test(tail)) {
      return { body: text.slice(0, found.index).trimEnd(), tail: tail.replace(/^[\r\n]+/, ''), labels }
    }
  }
  return { body: text, tail: '', labels: [] as string[] }
}

/** Portable rendering for local reports and demo data. For server artifacts
 * the export endpoint checks the current revision and document visibility. */
export function readingSources(text: string, references: readonly Entry[], locale: string): Reading {
  const de = locale === 'de'
  const refs = new Map(references.map(ref => [ref.label, ref]))
  const byHref = new Map<string, Entry>()
  for (const ref of references) {
    const link = address(ref)
    if (link && !byHref.has(link)) byHref.set(link, ref)
  }
  const { body, tail, labels } = splitReport(text, refs)
  const counts = new Map<string, number>()
  const byKey = new Map<string, ReadingSource>()
  const byLabel = new Map<string, ReadingSource>()
  function add(label: string) {
    const ref = refs.get(label)
    if (!ref) return
    const url = address(ref)
    const key = ref.documentId
      ? JSON.stringify([ref.documentId, ref.revisionId])
      : url || label
    let group = byKey.get(key)
    if (!group) {
      const title = sourceTitle(ref, de)
      const domain = url ? domainName(new URL(url).hostname) : ''
      group = {
        number: byKey.size + 1, title,
        details: domain === domainName(title) ? '' : domain, references: [],
      }
      byKey.set(key, group)
    }
    if (!byLabel.has(label)) group.references.push(ref)
    byLabel.set(label, group)
    return group
  }

  const normalized = canonicalizeCitationGroups(body, isAgentCitationLabel)
  const prose = prosePieces(normalized)
  const replacements: { start: number; end: number; source: string }[] = []
  let linked = ''
  let markdown = ''
  let selectable = ''
  const marker = /(?<!\\)\[([KWE]\d+)\](?:\(([^()\s]*(?:\([^()\s]*\)[^()\s]*)*)\))?/g
  const formula = /\$\$[\s\S]*?\$\$|\\\[[\s\S]*?\\\]|\\\(.*?\\\)|\$[^$\n]+\$/g
  for (const piece of prose) {
    const opaque = piece.prose ? [...piece.text.matchAll(formula)] : []
    let cursor = 0
    if (piece.prose) for (const match of piece.text.matchAll(marker)) {
      if (opaque.some(m => m.index <= match.index && match.index < m.index + m[0].length)) continue
      const ref = refs.get(match[1]) ?? (match[1].startsWith('E') && match[2]
        ? byHref.get(safeEvidenceHttpUrl(match[2]) ?? '') : undefined)
      if (!ref) continue
      const label = ref.label
      const group = add(label)!
      counts.set(label, (counts.get(label) ?? 0) + 1)
      const location = where(ref, de)
      const printed = String(group.number) + (location ? ', ' + location : '')
      const before = piece.text.slice(cursor, match.index)
      const destination = address(ref)
      const selected = destination ? '[[' + printed + ']](' + destination + ')' : '[' + printed + ']'
      selectable += before + selected
      replacements.push({
        start: selectable.length - selected.length,
        end: selectable.length,
        source: match[0],
      })
      linked += before + '[[' + printed + ']](#kref-' + label + ')'
      markdown += before + '[' + printed + ']'
      if (match[2] && !ref.documentId && !match[2].startsWith('#kref-')
          && address(ref) !== safeEvidenceHttpUrl(match[2])) {
        const warning = de ? ' (abweichendes Linkziel)' : ' (conflicting link target)'
        linked += warning
        markdown += warning
      }
      cursor = match.index + match[0].length
    }
    selectable += piece.text.slice(cursor)
    linked += piece.text.slice(cursor)
    markdown += piece.text.slice(cursor)
  }
  for (const label of labels) add(label)
  const alreadyListed = /^## (?:Sources(?: consulted)?|Quellen|Herangezogene Quellen)\r?\n\s*[-*] \[1\] /m.test(text)
  const basis = !counts.size && !labels.length && !alreadyListed
  if (basis) for (const ref of references) add(ref.label)
  const groups = [...byKey.values()]
  const heading = basis ? (de ? 'Herangezogene Quellen' : 'Sources consulted') : (de ? 'Quellen' : 'Sources')
  const rows = groups.map(group => {
    const ref = group.references[0]
    const title = escapeTitle(group.title)
    const url = address(ref)
    if (ref.documentId) group.details = locations(group.references, de)
    const source = ref.documentId
      ? ['*' + title + '*.', group.details && group.details + '.', de ? 'Projektdatei' : 'Project document'].filter(Boolean).join(' ')
      : url ? '[' + title + '](' + url.replaceAll('(', '%28').replaceAll(')', '%29') + ')'
        : de ? 'Quelle nicht verfügbar' : 'Source unavailable'
    return '- [' + group.number + '] ' + source + '.'
  })
  if (rows.length) markdown = [markdown.trimEnd(), '## ' + heading, rows.join('\n'), tail].filter(Boolean).join('\n\n')
  // A comment anchors in the stored text. Resolve by position rather
  // than replacing matching numbers elsewhere in a user's sentence.
  function originalQuote(quote: string) {
    const start = selectable.indexOf(quote)
    if (start < 0 || start !== selectable.lastIndexOf(quote)) return quote
    const end = start + quote.length
    let restored = ''
    let pos = start
    for (const change of replacements) {
      if (change.start < start || change.end > end) continue
      restored += selectable.slice(pos, change.start) + change.source
      pos = change.end
    }
    return restored + selectable.slice(pos, end)
  }
  return { groups, linked, markdown, counts, basis, tail, selectable, originalQuote }
}

export function reportSources(markdown: string, refs: readonly Record<string, unknown>[], locale: string) {
  return readingSources(markdown, agentArtifactReferences(refs), locale)
}
