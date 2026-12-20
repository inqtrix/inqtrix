import { describe, expect, it } from 'vitest'

import { createEmptyProjectState } from '@/features/project/seedProject'
import { researchDeskReducer } from '@/features/researchDesk/state'
import type { ResearchRunEvent, ResearchRunSummary } from '@/features/researchRuns/types'
import { reviewChangedLines } from './answerDraft'
import { draftRevisionToRead } from './model'

describe('a finished run read again after a reload', () => {
  const runId = 'run_reviewed_1'
  const summary: ResearchRunSummary = {
    access: { mode: 'owner' }, run_id: runId, status: 'completed', queue_position: null,
    question: 'Wie ist die Lage?', stack: 'default', mode: 'agent_kernel', kind: 'agent', session_id: 's-reviewed',
    agent_overrides: {}, created_at: 1_700_000_000, started_at: 1_700_000_001, finished_at: 1_700_000_090,
    elapsed_seconds: 89, snapshot: {}, error: null, events_url: `/v1/runs/${runId}/events`,
  }
  const stored = (sequence: number, type: string, data: Record<string, unknown>, version = 1): ResearchRunEvent => ({
    type, run_id: runId, sequence, created_at: 1_700_000_000 + sequence, schema_version: version, data,
  })

  it('shows on the published answer what the review changed against the draft revision', () => {
    // The stored events name the draft's revision; its text lives only there.
    let state = researchDeskReducer(createEmptyProjectState(), { summary, type: 'upsertAgentRunSummary' })
    state = researchDeskReducer(state, {
      events: [
        stored(1, 'inqtrix.answer.draft', {
          artifact_id: 'art-answer', draft_id: 'drf-answer', revision: 1, reference_labels: [],
        }, 2),
        stored(2, 'inqtrix.answer.started', { artifact_id: 'art-answer', publication_id: 'pub-answer' }),
        stored(3, 'inqtrix.answer.ready', { artifact_id: 'art-answer', publication_id: 'pub-answer', status: 'ready' }),
        stored(4, 'inqtrix.run.completed', {}),
      ],
      type: 'appendApiRunEvents',
    })
    const read = draftRevisionToRead(state.agentRuns[runId])

    // What the run hook reads from that revision.
    state = researchDeskReducer(state, {
      markdown: 'Erste Antwort.', revision: read?.revision ?? 0, runId, type: 'setAgentAnswerDraftText',
    })

    const draft = state.agentRuns[runId].answerDraft
    expect([read?.revision, draft?.markdown]).toEqual([1, 'Erste Antwort.'])
    expect([...reviewChangedLines(draft?.markdown ?? '', '## Lage\n\nErste Antwort.')]).toEqual([1, 2])
  })

  it('never takes the draft of a run stopped in its review for a finished answer', () => {
    // The end of the run released the answer's row (`ready`), and its only
    // revision is the draft it never published, now `interrupted`.
    const meta = {
      artifact_id: 'art-answer', run_id: runId, session_id: null, kind: 'answer' as const, title: 'Antwort',
      status: 'ready' as const, revision: 1, updated_by: 'agent' as const, refs_count: 0,
      created_at: 1_700_000_010, updated_at: 1_700_000_090,
    }
    let state = researchDeskReducer(createEmptyProjectState(), {
      summary: { ...summary, status: 'cancelled' }, type: 'upsertAgentRunSummary',
    })
    state = researchDeskReducer(state, { artifacts: [meta], runId, type: 'setAgentRunArtifacts' })
    state = researchDeskReducer(state, {
      artifact: {
        ...meta, content_markdown: 'Erste Antwort.', payload: {}, refs: [],
        revisions: [{ revision: 1, created_by: 'agent', created_at: 1_700_000_010, status: 'interrupted' }],
      },
      runId,
      type: 'setAgentRunArtifactDetail',
    })
    const detailed = state.agentRuns[runId].artifacts['art-answer']?.status
    // A later list row carries no revisions: it does not make the text finished.
    state = researchDeskReducer(state, { artifacts: [meta], runId, type: 'setAgentRunArtifacts' })

    expect([detailed, state.agentRuns[runId].artifacts['art-answer']?.status]).toEqual(['interrupted', 'interrupted'])
  })
})

describe('the lines the review changed', () => {
  it('names none when the reviewed answer is the draft', () => {
    expect([...reviewChangedLines('A.\n\nB.', 'A.\n\nB.')]).toEqual([])
  })

  it('names the lines of the reviewed answer the draft did not hold', () => {
    expect([...reviewChangedLines('Erste Antwort.', '## Lage\n\nErste Antwort.')]).toEqual([1, 2])
  })

  it('takes a trailing line end for no change', () => {
    expect([...reviewChangedLines('A.', 'A.\n')]).toEqual([])
  })

  it('names one item of a list, not the list', () => {
    expect([
      ...reviewChangedLines('1. Eins\n2. Zwei\n3. Drei', '1. Eins\n2. Zwei, belegt\n3. Drei'),
    ]).toEqual([2])
  })

  it('counts lines as the renderer reads them after display math', () => {
    // The renderer turns `\[ x \]` into three lines; a change after it is
    // marked on the line the renderer sees, not on the source line.
    expect([
      ...reviewChangedLines('\\[ x^2 \\]\n\nAlt.', '\\[ x^2 \\]\n\nNeu.'),
    ]).toEqual([5])
  })
})
