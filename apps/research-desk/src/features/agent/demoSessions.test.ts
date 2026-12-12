import { describe, expect, it } from 'vitest'

import { createEmptyProjectState, createSeedProjectState } from '@/features/project/seedProject'
import { researchDeskReducer, type ResearchDeskState } from '@/features/researchDesk/state'
import { offersRestart } from './bindingEnd'
import { DEMO_AGENT_SESSION_PREFIX } from './demoSessions'

// The question each test answers: does the demo bring its conversations
// into the Agent Desk as sessions of finished runs, by the reducer's own
// path, with the content of the demo's files, and does leaving the demo
// take them away again?

function demo(): ResearchDeskState {
  return researchDeskReducer(createEmptyProjectState(), { enabled: true, type: 'setDemoMode' })
}

const seed = createSeedProjectState()

function sessionOf(state: ResearchDeskState, sourceId: string) {
  const session = state.agentSessions[`${DEMO_AGENT_SESSION_PREFIX}${sourceId}`]
  if (!session) throw new Error(`No demo session for ${sourceId}`)
  return session
}

function answerOf(state: ResearchDeskState, runId: string) {
  return state.agentRuns[runId]?.artifacts[`answer-${runId}`]
}

describe('the demo sessions of the Agent Desk', () => {
  it('ends one question with a restart of the server, which offers to start it again', () => {
    const state = demo()
    const session = state.agentSessions[`${DEMO_AGENT_SESSION_PREFIX}neustart`]
    const run = state.agentRuns[session.runIds[0]]
    expect(run.status).toBe('failed')
    expect(run.errorCode).toBe('server_restarted')
    expect(offersRestart(run)).toBe(true)
  })

  it('lists every chat, the knowledge question and the question a restart ended, newest first', () => {
    const state = demo()
    expect(state.agentSessionOrder).toHaveLength(seed.chatThreadOrder.length + seed.knowledgeItemOrder.length + 1)
    for (const id of seed.chatThreadOrder) expect(sessionOf(state, id).title).toBe(seed.chatThreads[id].title)
    const lastAnswers = state.agentSessionOrder.map((id) => state.agentSessions[id].updatedAt)
    expect(lastAnswers).toEqual([...lastAnswers].sort().reverse())
  })

  it('leaves the research runs to "Deep Research": none of them is a session, all of them stay runs of the project', () => {
    const state = demo()
    expect(seed.researchRunOrder.length).toBeGreaterThan(0)
    for (const id of seed.researchRunOrder) {
      expect(state.agentSessions[`${DEMO_AGENT_SESSION_PREFIX}${id}`]).toBeUndefined()
      expect(state.researchRuns[id]?.summary.title).toBe(seed.researchRuns[id].summary.title)
    }
  })

  it('makes every question of a chat a finished run that answers with the chat\'s answer', () => {
    const state = demo()
    const thread = seed.chatThreads[seed.chatThreadOrder[0]]
    const questions = thread.messages.filter((message) => message.role === 'user')
    const session = sessionOf(state, thread.id)
    expect(session.runIds).toHaveLength(questions.length)
    session.runIds.forEach((runId, index) => {
      const run = state.agentRuns[runId]
      expect(run.status).toBe('completed')
      expect(run.question).toBe(questions[index].contentMarkdown)
      const answer = thread.messages[thread.messages.indexOf(questions[index]) + 1]
      expect(answerOf(state, runId)?.contentMarkdown).toBe(answer.contentMarkdown)
    })
  })

  it('cites the knowledge question\'s passages under their labels', () => {
    const state = demo()
    const item = seed.knowledgeItems[seed.knowledgeItemOrder[0]]
    const [runId] = sessionOf(state, item.id).runIds
    expect(answerOf(state, runId)?.refs?.map((reference) => reference.label)).toEqual(
      item.answer?.references.map((reference) => reference.label),
    )
  })

  it('keeps the demo sessions away from the session persistence and from the unsaved state', () => {
    const state = demo()
    for (const id of state.agentSessionOrder) expect(state.agentSessions[id].persistable).toBe(false)
    expect(state.dirty).toBe(createSeedProjectState().dirty)
    expect(state.selectedAgentSessionId).toBeNull()
  })

  it('takes the sessions away with the demo', () => {
    const left = researchDeskReducer(demo(), { enabled: false, type: 'setDemoMode' })
    expect(left.agentSessionOrder).toEqual([])
    expect(left.agentRuns).toEqual({})
  })
})
