import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { translations } from '@/i18n/translations'
import {
  activityDisplayText,
  activityStepDisplayText,
} from './activityPresentation'
import { DEMO_OPERATION_DESCRIPTORS } from './demoOperationDescriptors'
import type { AgentStepEntry } from './model'
import {
  operationIcon,
  operationName,
  registerOperationDescriptors,
} from './presentation/operationDescriptors'

beforeEach(() => registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS))
afterEach(() => registerOperationDescriptors([]))

describe('agent activity presentation', () => {
  const de = translations.de
  it('names a stored line by the descriptor of its capability id, never by the id', () => {
    expect(activityDisplayText({
      count: 4,
      detail: 'knowledge.search',
      kind: 'searching',
      operationCode: 'knowledge.search',
    }, de)).toBe('Projektwissen-Suche · 4 Vorgänge')
  })

  it('names the kernel model turn with one word, running or settled', () => {
    // The regression: one row flipped between "Denkt nach" and
    // "Überlegung" each time a model turn started and settled. The state
    // is the glyph's job; the word stays.
    const turn = { detail: '', kind: 'working', operationCode: 'agent.model.turn' } as const
    const running = activityDisplayText({ ...turn, status: 'running' }, de)
    expect(running).toBe('Überlegung')
    expect(activityDisplayText({ ...turn, status: 'completed' }, de)).toBe(running)
    expect(activityDisplayText(turn, de)).toBe(running)
    // A failed turn still says so in words.
    expect(activityDisplayText({ ...turn, count: 2, status: 'failed' }, de))
      .toBe('Überlegung · Fehlgeschlagen · 2 Vorgänge')
  })

  it('keeps the state word of a settled line right behind its title', () => {
    // The row shows one line: a stop or failure behind a long search
    // query was cut away, and only the glyph still told the state.
    const search = {
      count: 2,
      detail: 'Wie hoch ist der aktuelle Leitzins der Bank of England, und seit wann gilt er?',
      kind: 'searching',
      operationCode: 'web_instant',
    } as const
    const title = activityDisplayText({ ...search, status: 'completed' }, de).split(' · ')[0]
    expect(activityDisplayText({ ...search, status: 'cancelled' }, de).split(' · ').slice(0, 2))
      .toEqual([title, 'Abgebrochen'])
    expect(activityDisplayText({ ...search, status: 'failed' }, de).split(' · ').slice(0, 2))
      .toEqual([title, 'Fehlgeschlagen'])
  })

  it('says that a turn stopped with its run, neither failed nor still running', () => {
    const turn = { detail: '', kind: 'working', operationCode: 'agent.model.turn', count: 2 } as const
    expect(activityDisplayText({ ...turn, status: 'cancelled' }, de)).toBe('Überlegung · Abgebrochen · 2 Vorgänge')
    // A line whose words change once it settled reads as settled, too.
    const summary = { kind: 'working', operationCode: 'discovery_summary', detail: 'Subject', count: 2 } as const
    expect(activityDisplayText({ ...summary, status: 'cancelled' }, de).split(' · ')[0])
      .toBe(activityDisplayText({ ...summary, status: 'completed' }, de).split(' · ')[0])
  })

  it('draws the glyph its descriptor names', () => {
    expect(operationIcon('web_instant')).toBe('web')
    expect(operationIcon('knowledge.search')).toBe('knowledge')
    expect(operationIcon('knowledge_collections')).toBe('knowledge')
    expect(operationIcon('write_canvas')).toBe('canvas')
    expect(operationIcon('propose_editor_patch')).toBe('document')
    expect(operationIcon('discovery_summary')).toBe('generic')
    expect(operationIcon('vendor.custom.lookup')).toBe('generic')
  })

  it('keeps the concrete purpose and deterministic progress', () => {
    expect(activityDisplayText({
      current: 2,
      detail: 'Regulatorische Auswirkungen in Deutschland',
      kind: 'searching',
      operationCode: 'search_project_knowledge',
      total: 4,
    }, de)).toBe(
      'Projektwissen-Suche · Regulatorische Auswirkungen in Deutschland · 2/4',
    )
  })

  it('leaves an unknown operation visible', () => {
    expect(activityDisplayText({
      detail: '',
      kind: 'working',
      operationCode: 'vendor.custom.lookup',
    }, de)).toBe('vendor.custom.lookup')
  })

  it('names evidence retrieval and its registered subject without implying verification', () => {
    expect(operationName('read_evidence', de)).toBe('Belege nachlesen')
    expect(activityDisplayText({ kind: 'searching', operationCode: 'read_evidence', detail: 'Original study', status: 'running' }, de))
      .toBe('Liest vorhandene Belege · Original study')
    expect(activityDisplayText({ kind: 'searching', operationCode: 'read_evidence', detail: 'Original study', status: 'completed' }, de))
      .toBe('Vorhandene Belege aufgerufen · Original study')
  })

  it('names the reading of an attached research report, never by the raw tool name', () => {
    // The timeline row of this tool showed 'read_research_report' itself.
    expect(operationName('read_research_report', de)).toBe('Recherchebericht lesen')
    expect(operationName('read_research_report', translations.en)).toBe('Read research report')
  })

  it('names the citation of read passages by what it does, never by the raw tool name', () => {
    expect(operationName('cite_document_passages', de)).toBe('Stellen belegen')
    expect(operationName('cite_document_passages', translations.en)).toBe('Cite passages')
    expect(activityDisplayText({
      kind: 'searching',
      operationCode: 'cite_document_passages',
      detail: 'Dokumenttext ab Zeichen 40.001, 3 Stellen',
      status: 'completed',
    }, de)).toBe('Stellen belegen · Dokumenttext ab Zeichen 40.001, 3 Stellen')
  })

  it('shows a whole-document reading with its window progress against every planned window', () => {
    expect(operationIcon('document_analysis')).toBe('document')
    const reading = { kind: 'reading', operationCode: 'document_analysis', detail: 'KI-Verordnung', current: 4, total: 32 } as const
    expect(activityDisplayText({ ...reading, status: 'running' }, de))
      .toBe('Liest ein Dokument Abschnitt für Abschnitt · KI-Verordnung · 4/32')
    // A budget stop settles at 4 of 32: the row never claims the whole document.
    expect(activityDisplayText({ ...reading, status: 'completed' }, de))
      .toBe('Dokumentanalyse abgeschlossen · KI-Verordnung · 4/32')
  })

  // A line whose descriptor names a wording while it runs says something
  // else once it settled.
  it.each(['discovery_summary', 'document_analysis'] as const)(
    'does not describe a settled %s line as ongoing work', (operationCode) => {
      const activity = { kind: 'working', operationCode, detail: 'Subject', count: 2 }
      const running = activityDisplayText({ ...activity, status: 'running' }, de)
      const completed = activityDisplayText({ ...activity, status: 'completed' }, de)
      const failed = activityDisplayText({ ...activity, status: 'failed' }, de)
      expect(completed).not.toBe(running)
      expect(failed).not.toContain(running.split(' · ')[0])
      expect(failed).toContain('Fehlgeschlagen · Subject · 2 Vorgänge')
    },
  )

  // A tool's row keeps its one name, running or settled: the glyph carries the state.
  it.each(['web_instant', 'knowledge.search', 'knowledge_collections'] as const)(
    'keeps the name of a %s line while it runs and once it settled', (operationCode) => {
      const activity = { kind: 'working', operationCode, detail: 'Subject', count: 2 }
      const running = activityDisplayText({ ...activity, status: 'running' }, de)
      expect(activityDisplayText({ ...activity, status: 'completed' }, de)).toBe(running)
      expect(activityDisplayText({ ...activity, status: 'failed' }, de)).toContain('Fehlgeschlagen · Subject · 2 Vorgänge')
    },
  )

  it('keeps technical operation ids behind a human fallback explanation', () => {
    expect(activityDisplayText({
      detail: 'Veraltetes Task-Budget wird ignoriert',
      kind: 'working',
      operationCode: 'task.legacy_budget_ignored',
    }, de)).toBe('Veraltetes Task-Budget wird ignoriert')
  })

  it('renders operation result metrics without relabelling them as sources', () => {
    expect(activityDisplayText({
      detail: 'Welche Marktprognosen widersprechen sich?',
      kind: 'searching',
      metrics: { result_count: 4 },
      operationCode: 'web_instant',
    }, de)).toContain('4 Ergebnisse')
  })

  it('counts a single result, reference and claim in the singular', () => {
    // A plural-only count would read
    // "Projektwissen-Suche · 1/1 · 1 Ergebnisse".
    const search = { detail: '', kind: 'searching', operationCode: 'knowledge_search', status: 'completed', current: 1, total: 1 } as const
    expect(activityDisplayText({ ...search, metrics: { result_count: 1, reference_count: 1, claim_count: 1 } }, de))
      .toBe('Projektwissen-Suche · 1/1 · 1 Ergebnis · 1 Beleg · 1 Aussage')
    expect(activityDisplayText({ ...search, metrics: { result_count: 2, reference_count: 0, claim_count: 3 } }, de))
      .toBe('Projektwissen-Suche · 1/1 · 2 Ergebnisse · 0 Belege · 3 Aussagen')
  })

  it('says a failed reading failed instead of calling it finished', () => {
    const reading = { kind: 'reading', operationCode: 'document_analysis', detail: 'KI-Verordnung', total: 32 } as const
    const unread = activityDisplayText({ ...reading, current: 0, status: 'failed' }, de)
    expect(unread).toBe('Dokument konnte nicht gelesen werden · Fehlgeschlagen · KI-Verordnung · 0/32')
    expect(unread).not.toContain(de.agent.activityOperations.documentAnalysisSummary)
  })

  it('calls a failed reading with windows already read a partial analysis, not an unread document', () => {
    // "konnte nicht gelesen werden … 4/32" would contradict its own
    // progress — the citation step can fail after windows were read.
    const reading = { kind: 'reading', operationCode: 'document_analysis', detail: 'KI-Verordnung', current: 4, total: 32 } as const
    const partial = activityDisplayText({ ...reading, status: 'failed' }, de)
    expect(partial).toBe('Dokument nur teilweise ausgewertet · Fehlgeschlagen · KI-Verordnung · 4/32')
    expect(activityDisplayText({ ...reading, status: 'failed' }, translations.en))
      .toBe('Document only partly analysed · Failed · KI-Verordnung · 4/32')
  })
})

describe('activityStepDisplayText', () => {
  it('names a read canvas document by its title and never by its id', () => {
    // The row once read "Read canvas · {\"artifact_id\": \"art_…\"}" and
    // fell back to the bare id; the id now arrives as data beside the row.
    const names: Record<string, string> = { art_1: 'wochenueberblick.md' }
    const row: AgentStepEntry = {
      activityKind: 'searching',
      activityOperationCode: 'read_canvas',
      artifactId: 'art_1',
      at: 2,
      kind: 'activity',
      seq: 1,
      status: 'completed',
    }
    const de = translations.de
    expect(activityStepDisplayText(row, de, (id) => names[id])).toBe('Canvas lesen · wochenueberblick.md')
    expect(activityStepDisplayText({ ...row, artifactId: 'art_unknown' }, de, (id) => names[id]))
      .toBe('Canvas lesen')
  })
})
