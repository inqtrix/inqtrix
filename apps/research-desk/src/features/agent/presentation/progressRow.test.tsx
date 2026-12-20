import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { translations } from '@/i18n/translations'

import { DEMO_OPERATION_DESCRIPTORS } from '../demoOperationDescriptors'
import type { AgentProgressEntry } from '../model'
import { registerOperationDescriptors } from './operationDescriptors'
import { ProgressRow } from './progressRow'

function entry(frame: Partial<AgentProgressEntry['frame']>, scope = 'invocation', scopeId = 'call_7f3a'): AgentProgressEntry {
  return {
    runId: 'run_9c1d', scope, scopeId, epoch: 'seg_4b2e|1', seq: 3, open: true,
    frame: { facts: {}, latest: [], ...frame },
  }
}

const render = (progress: AgentProgressEntry, locale: 'de' | 'en' = 'de') =>
  renderToStaticMarkup(<ProgressRow entry={progress} locale={locale} t={translations[locale]} />)

beforeEach(() => registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS))
afterEach(() => registerOperationDescriptors([]))

describe('the progress row', () => {
  it('says where a call stands in the words of its stage, unit, facts and references', () => {
    const html = render(entry({
      operationId: 'documents.analyze', stage: 'map', done: 3, total: 12, unit: 'window',
      facts: { references: 2 }, latest: [{ kind: 'document', title: 'Rahmenvertrag 2026' }],
      liveness: { providerCalls: 4, retries: 1, lastAttemptAt: 1_700_000_200 },
    }))
    expect(html).toContain('Wertet die Abschnitte aus')
    expect(html).toContain('3/12 Abschnitte')
    expect(html).toContain('2 Belege')
    expect(html).toContain('Dokument „Rahmenvertrag 2026“')
    expect(html).toContain('4 Anfragen')
    expect(html).toContain('1 Wiederholung')
    expect(render(entry({ operationId: 'documents.analyze', stage: 'map', done: 1, total: 1, unit: 'window' }), 'en'))
      .toContain('1/1 section')
  })

  it('names nothing of the backend: no operation, stage, scope, run or reference id', () => {
    const html = render(entry({
      operationId: 'plugin.crunch', stage: 'crunch_rows', done: 2, total: 5, unit: 'item',
      latest: [{ kind: 'source', title: '' }],
    }))
    for (const name of ['plugin.crunch', 'crunch_rows', 'call_7f3a', 'run_9c1d', 'seg_4b2e']) {
      expect(html).not.toContain(name)
    }
    expect(html).toContain('2/5 Einträge')
    const known = render(entry({ operationId: 'documents.analyze', stage: 'verify' }))
    for (const name of ['documents.analyze', 'analyze_document', 'verify']) expect(known).not.toContain(name)
  })

  it('shows the liveness of a model turn as a quiet line, and leaves its stage to the head of the run', () => {
    const html = render(entry({
      stage: 'compacting', liveness: { providerCalls: 1, retries: 0, lastAttemptAt: 1_700_000_200 },
    }, 'run', 'model_turn'))
    expect(html).toContain('1 Anfrage')
    expect(html).not.toContain('Wiederholung')
    expect(html).not.toContain('Verdichtet den Verlauf')
    expect(html).not.toContain('model_turn')
    expect(html).not.toContain('compacting')
  })

  it('shows nothing for a frame that says nothing', () => {
    expect(render(entry({ operationId: 'documents.analyze' }))).toBe('')
  })
})
