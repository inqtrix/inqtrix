import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { translations } from '../../i18n/translations'
import { DEMO_OPERATION_DESCRIPTORS } from './demoOperationDescriptors'
import { operationName, registerOperationDescriptors } from './presentation/operationDescriptors'
import { childRowKeys } from './eventCatalog.fixture'
import { reviewChangedLines } from './answerDraft'
import { demoDeepLane, demoRunSummary } from './demo'
import { applyRunEnvelope } from './events'
import { agentRunFromSummary } from './model'
import type { ResearchRunEvent } from '@/features/researchRuns/types'

const t = translations.de

beforeEach(() => registerOperationDescriptors(DEMO_OPERATION_DESCRIPTORS))
afterEach(() => registerOperationDescriptors([]))

function lane() {
  let seq = 0
  const summary = demoRunSummary(
    'RA-demo-parity', 'session-parity', 'Was ist neu bei KI diese Woche?', 'balanced',
    'running', 'auto', undefined, undefined, 'tief',
  )
  return { steps: demoDeepLane('RA-demo-parity', () => (seq += 1), summary), summary }
}

function eventsOf(steps: ReturnType<typeof demoDeepLane>): ResearchRunEvent[] {
  return steps
    .flatMap((step) => step.actions)
    .flatMap((action) => ('event' in action && action.type === 'appendApiRunEvent' ? [action.event] : []))
}

/**
 * The demo is the shop window: its deep lane (Stufe Tief) shows what the
 * kernel does there — the report in the canvas, the answer read while the
 * review role re-reads the evidence, and the review's outcome — through the
 * same reducer and presenter the live transcript uses, with only the fields
 * the real child projection carries.
 */
describe('demo deep lane parity', () => {
  it('shows the answer while the review runs and marks what the review changed', () => {
    const { steps } = lane()
    const events = eventsOf(steps)
    const kinds = events.map((event) => event.type)
    const drafts = events.filter((event) => event.type === 'inqtrix.answer.draft')
    const review = events.findIndex((event) => event.data.narration_id === 'kernel_deep_review')
    const actions = steps.flatMap((step) => step.actions)
    // The draft's text is a revision of the answer: the demo hands it to the
    // run as the run hook does once it has read that revision.
    const texts = actions.flatMap((action) => (action.type === 'setAgentAnswerDraftText' ? [action] : []))
    const published = actions
      .flatMap((action) => (action.type === 'setAgentRunArtifactDetail' && action.artifact.kind === 'answer'
        ? [action.artifact]
        : []))
      .at(-1)
    expect([
      drafts.map((event) => [event.schema_version, event.data.revision, event.data.markdown]),
      texts.map((action) => action.revision),
      kinds.indexOf('inqtrix.answer.draft') < review,
      published?.revisions.map((row) => [row.revision, row.status]),
      [...reviewChangedLines(texts[0]?.markdown ?? '', published?.content_markdown ?? '')],
    ]).toEqual([
      [[2, 1, undefined]],
      [1],
      true,
      [[1, 'draft'], [2, 'writing'], [3, 'ready']],
      [1],
    ])
  })

  it('writes its report into the canvas before the review, and delegates no mission', () => {
    const { steps } = lane()
    const events = eventsOf(steps)
    const order = events.map((event) => `${event.type}:${String(event.data.tool ?? '')}`)
    expect(events.filter((event) => event.type.startsWith('inqtrix.agent.tool.') && event.data.tool === 'write_canvas')
      .map((event) => event.type.split('.').at(-1))).toEqual(['started', 'finished'])
    expect(order.indexOf('inqtrix.agent.tool.finished:write_canvas'))
      .toBeLessThan(order.indexOf('inqtrix.agent.tool.started:review_role'))
    const report = steps
      .flatMap((step) => step.actions)
      .flatMap((action) => (action.type === 'setAgentRunArtifactDetail' && action.artifact.kind === 'deliverable'
        ? [action.artifact]
        : []))
      .at(-1)
    expect([report?.title, report?.status, report?.content_markdown?.startsWith('# Markteinschätzung')])
      .toEqual(['Markteinschätzung: EU AI Act und der KI-Mittelstand', 'ready', true])
    expect(events.some((event) => event.data.tool === 'run_deep_mission')).toBe(false)
  })

  it('uses only projected child.progress keys for its review role', () => {
    const { steps } = lane()
    const child = eventsOf(steps).filter((event) => event.type === 'inqtrix.agent.child.progress')
    // The role's snapshot, its settled steps and the end of its answer turn: name and count, never content.
    expect(child.map((event) => [event.data.event_type, event.data.tool ?? null])).toEqual([
      ['inqtrix.run.snapshot', null],
      ['inqtrix.agent.tool.finished', 'read_evidence'],
      ['inqtrix.agent.tool.finished', 'read_project_document'],
      ['inqtrix.budget.updated', null],
      ['inqtrix.agent.phase.changed', null],
    ])
    for (const event of child) {
      const crossing = childRowKeys(String(event.data.event_type))
      for (const key of Object.keys(event.data)) {
        expect(crossing.has(key), `stray demo key ${key}`).toBe(true)
      }
    }
  })

  it('shows the Deep review as one delegation row joined to its role child', () => {
    const { steps, summary } = lane()
    const events = eventsOf(steps)
    const rows = events
      .filter((event) => event.type.startsWith('inqtrix.agent.tool.') && event.data.tool === 'review_role')
      .map((event) => [event.type.split('.').at(-1), event.data.invocation_id])
    // One row, started once and finished once, under the role's origin key.
    expect(rows).toEqual([['started', 'role-review'], ['finished', 'role-review']])
    let record = agentRunFromSummary(summary)
    for (const event of events) record = applyRunEnvelope(record, event)
    expect(record.children['RA-demo-parity-review'].taskId).toBe('role-review')
    const row = record.stepLog.find((item) => item.activityKey === 'tool:role-review')
    expect(row?.status).toBe('completed')
    expect(operationName(String(row?.activityOperationCode), t)).toBe('Prüfrolle (Unterauftrag)')
    expect(operationName('review_role', translations.en)).toBe('Review role (delegated)')
    const phases = record.stepLog.filter((item) => item.kind === 'phase').map((item) => item.phase)
    expect(phases).toEqual(['execution', 'done'])
  })
})

describe('section role row', () => {
  it('is labelled in both languages', () => {
    expect(operationName('section_role', translations.de)).toBe('Abschnitt mit Nachlesen (Unterauftrag)')
    expect(operationName('section_role', translations.en)).toBe('Section with source reading (delegated)')
  })
})
