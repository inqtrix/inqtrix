import { describe, expect, it } from 'vitest'

import {
  agentSessionFingerprint,
  agentSessionMetadataFromJson,
  serverAgentSessionFingerprint,
  serverAgentSessionPayload,
} from '@/features/agent/agentSessionSync'
import type { AgentChildProgressRecord, AgentRunRecord, AgentSessionRecord } from '@/features/agent/model'
import { DERIVED_AGENT_SESSION_UPDATED_AT } from '@/features/agent/model'
import { createEmptyProjectState } from '@/features/project/seedProject'
import { researchDeskReducer } from '@/features/researchDesk/state'
import {
  agentResearchEntries,
  conversationToRestore,
  holdsResearch,
  isConversation,
  researchTimeGroups,
  snapshotFigures,
} from './researchLibrary'
import { rememberRound, researchCourse, researchNow } from './researchProgress'

// The questions: does a session marked as a Deep Research keep its mark on
// the server and through the hydration, does the sidebar leave it out, does
// the place list it with what its research reported, and does its page say
// what the run does and which steps it has reached?

function session(overrides: Partial<AgentSessionRecord> = {}): AgentSessionRecord {
  return {
    createdAt: '2026-11-25T08:00:00.000Z',
    groupId: null,
    id: 'session-1',
    runIds: [],
    sourcePolicy: { knowledge: 'available', web: 'available' },
    title: 'Pflichten im Mittelstand',
    updatedAt: '2026-11-25T08:00:00.000Z',
    ...overrides,
  }
}

function child(overrides: Partial<AgentChildProgressRecord>): AgentChildProgressRecord {
  return { childRunId: 'child-1', taskId: 'research', updatedAt: 1, ...overrides }
}

function run(overrides: Partial<AgentRunRecord> = {}): AgentRunRecord {
  return {
    approvals: [],
    approvalsStale: false,
    artifactOrder: [],
    artifacts: {},
    artifactsStale: false,
    childGates: {},
    children: {},
    clarifications: [],
    clarificationsStale: false,
    createdAt: '2026-11-25T08:00:01.000Z',
    kind: 'agent',
    lastSequence: 0,
    phase: 'execution',
    question: 'Welche Pflichten bringt der EU AI Act für den Mittelstand?',
    runId: 'run-1',
    status: 'running',
    stepLog: [],
    touchedArtifacts: [],
    ...overrides,
  }
}

describe('the mark of a Deep Research on its session', () => {
  it('rides items_json, round-trips, and changes the fingerprint on both sides of the autosave', () => {
    const marked = session({ kind: 'deep-research' })
    const payload = serverAgentSessionPayload(marked)
    expect(agentSessionMetadataFromJson(payload.items_json).kind).toBe('deep-research')
    expect(agentSessionMetadataFromJson(serverAgentSessionPayload(session()).items_json).kind).toBeUndefined()
    expect(agentSessionFingerprint(marked)).not.toBe(agentSessionFingerprint(session()))
    const wire = (itemsJson: string) => ({
      created_at: 1, group_id: null, id: 'session-1', items_json: itemsJson, title: 'T', updated_at: 1,
    })
    expect(serverAgentSessionFingerprint(wire(payload.items_json)))
      .not.toBe(serverAgentSessionFingerprint(wire(serverAgentSessionPayload(session()).items_json)))
    expect(agentSessionMetadataFromJson(JSON.stringify({ kind: 'something else' })).kind).toBeUndefined()
  })

  it('comes back with the hydration, stays once set, and marks an empty session when its first question starts one', () => {
    const wire = {
      created_at: 1_764_057_600, group_id: null, id: 'session-1',
      items_json: serverAgentSessionPayload(session({ kind: 'deep-research' })).items_json,
      title: 'Pflichten', updated_at: 1_764_057_600,
    }
    const hydrated = researchDeskReducer(createEmptyProjectState(), { groups: [], sessions: [wire], type: 'upsertServerAgentSessions' })
    expect(hydrated.agentSessions['session-1']?.kind).toBe('deep-research')
    const again = researchDeskReducer(hydrated, {
      groups: [],
      sessions: [{ ...wire, items_json: JSON.stringify({ source_policy: { knowledge: 'available', web: 'available' } }), updated_at: wire.updated_at + 10 }],
      type: 'upsertServerAgentSessions',
    })
    expect(again.agentSessions['session-1']?.kind).toBe('deep-research')
    const plain = researchDeskReducer(createEmptyProjectState(), {
      groups: [],
      sessions: [{ ...wire, id: 'session-2', items_json: JSON.stringify({}) }],
      type: 'upsertServerAgentSessions',
    })
    expect(plain.agentSessions['session-2']?.kind).toBeUndefined()
    const marked = researchDeskReducer(plain, { sessionId: 'session-2', type: 'markAgentSessionDeepResearch' })
    expect(marked.agentSessions['session-2']?.kind).toBe('deep-research')
    expect(marked.agentSessions['session-2']?.updatedAt).not.toBe(plain.agentSessions['session-2']?.updatedAt)
  })
})

describe('the sidebar and the place', () => {
  it('lists a conversation in the sidebar, a Deep Research not, and a session built from a run only once its row said what it is', () => {
    expect(isConversation(session())).toBe(true)
    expect(isConversation(session({ kind: 'deep-research' }))).toBe(false)
    expect(isConversation(session({ updatedAt: DERIVED_AGENT_SESSION_UPDATED_AT }))).toBe(false)
    expect(isConversation(session({ metadataHydrated: true, updatedAt: DERIVED_AGENT_SESSION_UPDATED_AT }))).toBe(true)
    expect(isConversation(session({ persistable: false, updatedAt: DERIVED_AGENT_SESSION_UPDATED_AT }))).toBe(true)
  })

  it('opens the Agent Desk on a conversation, never on a research, and on none while a research is about to start', () => {
    const chat = session({ id: 'chat', runIds: ['run-chat'] })
    const older = session({ id: 'older', runIds: ['run-older'] })
    const research = session({ id: 'research', kind: 'deep-research', runIds: ['run-research'] })
    const sessions = { chat, older, research }
    const order = ['older', 'chat', 'research']
    const runs = {
      'run-chat': run({ createdAt: '2026-11-25T09:00:00.000Z', runId: 'run-chat' }),
      'run-older': run({ createdAt: '2026-11-24T09:00:00.000Z', runId: 'run-older' }),
      // The research was talked in last.
      'run-research': run({ createdAt: '2026-11-25T10:00:00.000Z', runId: 'run-research' }),
    }
    // Nothing remembered: the conversation talked in last, not the research.
    expect(conversationToRestore(false, null, order, sessions, runs)).toBe('chat')
    // A remembered conversation comes back; a remembered research does not.
    expect(conversationToRestore(false, 'older', order, sessions, runs)).toBe('older')
    expect(conversationToRestore(false, 'research', order, sessions, runs)).toBe('chat')
    // While a research is about to start, its question belongs to a new session.
    expect(conversationToRestore(true, 'older', order, sessions, runs)).toBeNull()
    // Only researches: none to open.
    expect(conversationToRestore(false, null, ['research'], { research }, runs)).toBeNull()
    // A research whose runs have not arrived yet is pending; with them it is not.
    const [waiting] = agentResearchEntries({ research }, ['research'], {}, Date.now())
    expect(waiting.pending).toBe(true)
    const [arrived] = agentResearchEntries({ research }, ['research'], runs, Date.now())
    expect(arrived.pending).toBe(false)
    // A session from the server comes without its runs; they attach once the
    // runs are listed. Before that it is pending; after it, a research
    // without runs has just begun.
    const fresh = { ...research, runIds: [] }
    expect(agentResearchEntries({ research: fresh }, ['research'], {}, Date.now(), false)[0].pending).toBe(true)
    expect(agentResearchEntries({ research: fresh }, ['research'], {}, Date.now(), true)[0].pending).toBe(false)
    // A research chosen as the Agent Desk comes up is let go of.
    expect(holdsResearch('research', sessions)).toBe(true)
    expect(holdsResearch('chat', sessions)).toBe(false)
    expect(holdsResearch(null, sessions)).toBe(false)
  })

  it('lists the marked sessions with what their researches reported together; a review role is no research', () => {
    const runs = {
      'run-1': run({
        agentTier: 'gruendlich',
        children: {
          old: child({ childRunId: 'old', snapshot: { completed_rounds: 1, confidence: 4, total_sources: 3 }, updatedAt: 1 }),
          review: child({ childRunId: 'review', snapshot: { confidence: 9, total_sources: 99 }, taskId: 'role-review', updatedAt: 9 }),
          latest: child({
            childRunId: 'latest',
            snapshot: {
              claim_status_counts: { attributed: 2, unverified: 1, verified: 3 },
              completed_rounds: 2, confidence: 7.6, executed_queries: 6, source_tier_counts: { primary: 4, unknown: 2 }, total_sources: 6,
            },
            updatedAt: 5,
          }),
        },
      }),
    }
    const sessions = {
      'session-1': session({ kind: 'deep-research', runIds: ['run-1'] }),
      'session-2': session({ id: 'session-2' }),
    }
    const [entry, ...rest] = agentResearchEntries(sessions, ['session-1', 'session-2'], runs, Date.parse('2026-11-25T08:02:01.000Z'))
    expect(rest).toEqual([])
    expect(entry).toMatchObject({
      depth: 'gruendlich', end: 'running', id: 'agent:session-1', origin: 'agent', sessionId: 'session-1',
      title: 'Pflichten im Mittelstand',
    })
    // Both researches count; a report is no surer than its least sure part.
    expect(entry.figures).toMatchObject({
      claims: 6, confidence: 4, minutes: 2, rounds: 3, searches: 6, sources: 9,
      tiers: { low: 0, mainstream: 0, primary: 4, stakeholder: 0, unknown: 2 },
    })
    expect(researchTimeGroups([entry], Date.parse('2026-11-25T09:00:00.000Z')).map((group) => group.key)).toEqual(['running'])
    const done = agentResearchEntries(
      { 'session-1': sessions['session-1'] },
      ['session-1'],
      { 'run-1': { ...runs['run-1'], status: 'completed' } },
      0,
    )[0]
    expect(done.end).toBe('done')
  })
})

describe('the page of a running research', () => {
  it('says what the run does: it begins, searches, writes, is reviewed, or waits, and its estimate and round', () => {
    expect(researchNow([run()]).activity).toBe('begins')
    const searching = run({ children: { a: child({ currentNode: 'search', snapshot: { active_round: 2, max_rounds: 3, progress_estimate: 0.55 } }) } })
    expect(researchNow([searching])).toMatchObject({ activity: 'searches', maxRounds: 3, progress: 0.55, round: 2 })
    const writing = run({ children: { a: child({ currentNode: 'answer', snapshot: { sections_total: 4, total_sources: 1, writing_section: 2 } }) } })
    expect(researchNow([writing])).toMatchObject({ activity: 'writes', section: 2, sections: 4 })
    const reviewed = run({ children: {
      a: child({ runStatus: 'completed', snapshot: { done: true, total_sources: 1 } }),
      r: child({ childRunId: 'r', runStatus: 'running', taskId: 'role-review' }),
    } })
    expect(researchNow([reviewed]).activity).toBe('reviews')
    expect(researchNow([{ ...searching, status: 'waiting_for_approval' }]).activity).toBe('waits')
    expect(researchNow([run({ children: { a: child({ snapshot: { progress_estimate: 3, total_sources: 1 } }) } })]).progress).toBe(1)
  })

  it('names no round while the question is classified, and the research\'s words only while they say what it does', () => {
    const classifying = run({ children: { a: child({ currentNode: 'analyze', snapshot: { active_round: 0, current_node: 'analyze', last_message: 'Analysiere Frage...', max_rounds: 1 } }) } })
    expect(researchNow([classifying])).toMatchObject({ message: 'Analysiere Frage...', round: null })
    // A section names itself; the writer's own line would say it twice.
    const writing = run({ children: { a: child({ currentNode: 'answer', snapshot: { completed_rounds: 1, last_message: 'Schreibe Berichtsabschnitt 1/2', sections_total: 2, total_sources: 1, writing_section: 1 } }) } })
    expect(researchNow([writing])).toMatchObject({ message: null, round: 1, section: 1 })
    // A finished research's last word is only its state.
    const finished = run({ children: { a: child({ message: 'completed', runStatus: 'completed', snapshot: { completed_rounds: 1, last_message: 'completed', total_sources: 1 } }) } })
    expect(researchNow([finished]).message).toBeNull()
  })

  it('judges no confidence before a round ended', () => {
    expect(snapshotFigures({ active_round: 0, confidence: 0, max_rounds: 1 }, null).confidence).toBeNull()
    expect(snapshotFigures({ completed_rounds: 1, confidence: 4 }, null).confidence).toBe(4)
  })

  it('lists the steps reached, a round with what it brought as the difference of the states it ended with', () => {
    const at = (snapshot: AgentChildProgressRecord['snapshot'], runStatus = 'running') => [run({ children: { a: child({ runStatus, snapshot }) } })]
    const first = { claim_status_counts: { verified: 2 }, completed_rounds: 1, confidence: 5, executed_queries: 4, total_sources: 9 }
    const second = { active_round: 2, claim_status_counts: { verified: 5 }, completed_rounds: 2, confidence: 8, executed_queries: 7, total_sources: 15 }
    const reported = (snapshot: AgentChildProgressRecord['snapshot']) => child({ snapshot })
    // The run counts the round, then still judges its finds: the round ends
    // with its last state before the next one begins.
    rememberRound('s', reported({ ...first, claim_status_counts: { verified: 1 }, confidence: 0, total_sources: 12 }))
    rememberRound('s', reported(first))
    // Once round 2 searches, what it finds is round 2's.
    rememberRound('s', reported({ ...first, active_round: 2, total_sources: 100 }))
    rememberRound('s', reported(second))
    expect(researchCourse('s', at({ ...second, current_node: 'answer', sections_total: 4, writing_section: 1 }))).toEqual([
      { kind: 'classified', state: 'done' },
      { confidence: 5, kind: 'round', round: 1, state: 'done', yield: { claims: 2, queries: 4, sources: 9 } },
      { confidence: 8, kind: 'round', round: 2, state: 'done', yield: { claims: 3, queries: 3, sources: 6 } },
      { kind: 'report', section: 1, sections: 4, state: 'running' },
    ])
    expect(researchCourse('t', at({ active_round: 1, current_node: 'search', total_sources: 2 }))).toEqual([
      { kind: 'classified', state: 'done' },
      { confidence: null, kind: 'round', round: 1, state: 'running', yield: null },
    ])
    expect(researchCourse('u', at({ current_node: 'analyze', max_rounds: 3 }))).toEqual([{ kind: 'classified', state: 'running' }])
    expect(researchNow(at({ current_node: 'analyze', max_rounds: 3 })).activity).toBe('classifies')
    expect(researchCourse('u', [run()])).toEqual([])
  })
})

describe('a research that delegated several researches', () => {
  // Two researches one after the other: the tiles showed the second one's
  // figures alone, and the course began again at "round 1" when it started.
  const first = child({
    childRunId: 'first',
    runStatus: 'completed',
    snapshot: {
      claim_status_counts: { unverified: 1, verified: 3 }, completed_rounds: 2, confidence: 8, done: true,
      executed_queries: 12, source_tier_counts: { primary: 4, unknown: 1 }, total_sources: 5,
    },
    startedAt: 10,
    updatedAt: 20,
  })
  const second = child({
    childRunId: 'second',
    currentNode: 'search',
    snapshot: {
      active_round: 2, claim_status_counts: { attributed: 1, verified: 2 }, completed_rounds: 1, confidence: 6,
      executed_queries: 7, source_tier_counts: { mainstream: 2, primary: 1 }, total_sources: 3,
    },
    startedAt: 30,
    updatedAt: 40,
  })
  // The one heard from last is listed first: neither tiles nor course may depend on it.
  const delegating = run({ children: { second, first } })

  it('counts the figures of every research of the session together', () => {
    const [entry] = agentResearchEntries(
      { 'session-1': session({ kind: 'deep-research', runIds: ['run-1'] }) },
      ['session-1'],
      { 'run-1': delegating },
      Date.parse('2026-11-25T08:02:01.000Z'),
    )
    expect(entry.figures).toMatchObject({
      claimStates: { attributed: 1, contested: 0, unverified: 1, verified: 5 },
      claims: 7,
      confidence: 6,
      rounds: 3,
      searches: 19,
      sources: 8,
      tiers: { low: 0, mainstream: 2, primary: 5, stakeholder: 0, unknown: 1 },
    })
  })

  it('adds up what the phases of every research counted, the one heard from last as any other', () => {
    const counted = run({
      children: {
        second: child({ childRunId: 'second', counts: { claims: 3, queries: 7, rounds: 1, sources: 3 }, updatedAt: 40 }),
        first: child({ childRunId: 'first', counts: { claims: 4, queries: 12, rounds: 2, sources: 5 }, updatedAt: 20 }),
      },
    })
    const [entry] = agentResearchEntries(
      { 'session-1': session({ kind: 'deep-research', runIds: ['run-1'] }) },
      ['session-1'],
      { 'run-1': counted },
      Date.parse('2026-11-25T08:02:01.000Z'),
    )

    expect(entry.figures).toMatchObject({ claims: 7, rounds: 3, searches: 19, sources: 8 })
  })

  it('shows the course of each research under its number, in the order they began', () => {
    const steps = researchCourse('several', [delegating]).map((step) => (
      step.kind === 'subtask' ? `subtask ${step.number} ${step.state}`
        : step.kind === 'round' ? `round ${step.round} ${step.state}`
          : `${step.kind} ${step.state}`
    ))
    expect(steps).toEqual([
      'subtask 1 done', 'classified done', 'round 1 done', 'round 2 done', 'report done',
      'subtask 2 running', 'classified done', 'round 1 done', 'round 2 running',
    ])
  })
})
