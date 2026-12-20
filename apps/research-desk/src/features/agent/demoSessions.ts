/**
 * The demo's conversations as sessions of the Agent Desk: the chats of the
 * demo project and its knowledge question, each question with its answer a
 * finished run of the kernel. The demo's research runs are no conversations:
 * their reports stand under "Deep Research". The runs travel the reducer's
 * own path, as a reload replays a finished run: the summary, the run's events
 * as one history batch, its artifacts. Nothing here reaches a server.
 */

import type { AgentArtifactDetailWire, AgentArtifactMetaWire } from '@/features/agent/types'
import type {
  ChatThreadRecord,
  KnowledgeThreadItemRecord,
  ProjectState,
} from '@/features/project/types'
import type { ResearchDeskAction } from '@/features/researchDesk/state'
import type { ResearchRunEvent } from '@/features/researchRuns/types'
import { demoExecutionBlock, demoRunSummary, demoUnreviewedOutcome } from './demo'
import { DEFAULT_AGENT_SOURCE_POLICY } from './executionPolicy'
import type { AgentSessionRecord } from './model'

/** Prefix of the demo's session ids, apart from the ids of the desks they come from. */
export const DEMO_AGENT_SESSION_PREFIX = 'agent-demo-'

/** A reference as an artifact carries it on the wire. */
type RefWire = AgentArtifactDetailWire['refs'][number]

/** One finished question of a demo conversation. */
type DemoTurn = {
  question: string
  askedAt: string
  answer: string
  answeredAt: string
  /** The Stufe the turn is shown with. */
  tier: 'schnell' | 'gruendlich' | 'tief'
  /** The model that answered, where the demo file names it. */
  model?: string
  /** The search the kernel ran for it, shown as its tool call. */
  tool?: { name: string; preview: string }
  /** What the run's settings line counts: its uses of the web and of the
   * project knowledge, and the web searches behind them. */
  used?: { knowledge: number; web: number; webSearches: number }
  refs?: RefWire[]
  /** The code a run failed with before it answered; such a turn has no
   * answer. */
  failedWith?: string
}

type DemoConversation = { id: string; title: string; turns: DemoTurn[] }

const seconds = (iso: string) => new Date(iso).getTime() / 1000

/** A chat thread: each question with the answer after it; an answer with no
 * question before it is the thread's greeting, not a turn. */
function chatConversation(thread: ChatThreadRecord): DemoConversation {
  const turns: DemoTurn[] = []
  let question: ChatThreadRecord['messages'][number] | null = null
  for (const message of thread.messages) {
    if (message.role === 'user') {
      question = message
      continue
    }
    if (!question) continue
    turns.push({
      answer: message.contentMarkdown,
      answeredAt: message.createdAt,
      askedAt: question.createdAt,
      model: message.modelResolution?.model,
      question: question.contentMarkdown,
      tier: 'schnell',
    })
    question = null
  }
  return { id: `${DEMO_AGENT_SESSION_PREFIX}${thread.id}`, title: thread.title, turns }
}

/** The knowledge question: the search in the collection as its tool call,
 * the answer with its K labels, each label's passage as its reference. */
function knowledgeConversation(item: KnowledgeThreadItemRecord): DemoConversation | null {
  if (!item.answer) return null
  return {
    id: `${DEMO_AGENT_SESSION_PREFIX}${item.id}`,
    title: item.question,
    turns: [{
      answer: item.answer.answerMarkdown,
      answeredAt: item.completedAt ?? item.createdAt,
      askedAt: item.createdAt,
      question: item.question,
      // The knowledge reference in the agent's wire words: the same
      // passage under the same label.
      refs: item.answer.references.map((reference) => ({
        chunk_index: reference.chunkIndex ?? null,
        document_id: reference.documentId ?? null,
        label: reference.label,
        source_text: reference.sourceText ?? reference.excerpt ?? '',
        title: reference.title ?? reference.documentId ?? reference.label,
      })),
      tier: 'schnell',
      tool: { name: 'search_project_knowledge', preview: item.question },
      used: { knowledge: 1, web: 0, webSearches: 0 },
    }],
  }
}

/** A question a restart of the server ended before it was answered: the
 * end every run of the process before a restart takes, parked ones too.
 * Its way on is a new start with the same question. */
const RESTARTED: DemoConversation = {
  id: `${DEMO_AGENT_SESSION_PREFIX}neustart`,
  title: 'Pflichten für Anbieter von Hochrisiko-KI',
  turns: [{
    answer: '',
    answeredAt: '2026-01-01T12:04:00.000Z',
    askedAt: '2026-01-01T12:00:00.000Z',
    failedWith: 'server_restarted',
    question: 'Welche Pflichten haben Anbieter von Hochrisiko-KI-Systemen nach dem AI Act?',
    tier: 'gruendlich',
  }],
}

/** The demo's conversations in the Agent Desk's order, newest first. */
function agentDemoConversations(seed: ProjectState): DemoConversation[] {
  const chats = seed.chatThreadOrder.flatMap((id) => {
    const thread = seed.chatThreads[id]
    return thread ? [chatConversation(thread)] : []
  })
  const knowledge = seed.knowledgeItemOrder.flatMap((id) => {
    const item = seed.knowledgeItems[id]
    const conversation = item ? knowledgeConversation(item) : null
    return conversation ? [conversation] : []
  })
  const lastAnswer = (conversation: DemoConversation) =>
    conversation.turns.at(-1)?.answeredAt ?? ''
  return [...chats, ...knowledge, RESTARTED]
    .filter((conversation) => conversation.turns.length > 0)
    .sort((a, b) => lastAnswer(b).localeCompare(lastAnswer(a)))
}

function event(runId: string, sequence: number, at: number, type: string, data: Record<string, unknown>): ResearchRunEvent {
  return { created_at: at, data, run_id: runId, sequence, type }
}

function artifact(
  runId: string,
  sessionId: string,
  at: number,
  part: { id: string; kind: 'answer' | 'deliverable'; markdown: string; refs: RefWire[]; title: string },
): { detail: AgentArtifactDetailWire; meta: AgentArtifactMetaWire } {
  const meta: AgentArtifactMetaWire = {
    artifact_id: part.id,
    created_at: at,
    kind: part.kind,
    refs_count: part.refs.length,
    revision: 1,
    run_id: runId,
    session_id: sessionId,
    status: 'ready',
    title: part.title,
    updated_at: at,
    updated_by: 'agent',
  }
  return {
    detail: {
      ...meta,
      content_markdown: part.markdown,
      refs: part.refs,
      revisions: [{ created_at: at, created_by: 'agent', revision: 1, status: 'ready' }],
    },
    meta,
  }
}

/** One finished turn as the reducer receives a finished run: its summary,
 * its events as one history batch, its artifacts. */
function turnActions(sessionId: string, runId: string, turn: DemoTurn): ResearchDeskAction[] {
  const asked = seconds(turn.askedAt)
  const answered = Math.max(asked, seconds(turn.answeredAt))
  const responseForm = 'chat'
  const sourcePolicy = { ...DEFAULT_AGENT_SOURCE_POLICY }
  const used = turn.used ?? { knowledge: 0, web: 0, webSearches: 0 }
  const failed = turn.failedWith !== undefined
  const base = demoRunSummary(
    runId,
    sessionId,
    turn.question,
    'autonomous',
    failed ? 'failed' : 'completed',
    responseForm,
    sourcePolicy,
    undefined,
    turn.tier,
  )
  const summary = {
    ...base,
    created_at: asked,
    elapsed_seconds: answered - asked,
    finished_at: answered,
    // The model that answered, as the run reports it, not as a pick of the
    // person: the run's settings, never its overrides.
    snapshot: {
      ...base.snapshot,
      execution: demoExecutionBlock({
        autonomy: 'autonomous',
        tier: turn.tier ?? 'standard',
        modelSelection: turn.model ? { effort: null, model: turn.model, tier: null } : undefined,
        responseForm,
        sourcePolicy,
        toolUseCounts: { knowledge: used.knowledge, web: used.web },
        webSearches: used.webSearches,
      }),
    },
    started_at: asked,
  }
  const answer = artifact(runId, sessionId, answered, {
    id: `answer-${runId}`,
    kind: 'answer',
    markdown: turn.answer,
    refs: turn.refs ?? [],
    title: 'Antwort',
  })
  let sequence = 0
  const next = () => (sequence += 1)
  if (failed) {
    return [
      { select: false, summary, type: 'upsertAgentRunSummary' },
      {
        events: [
          event(runId, next(), asked, 'inqtrix.agent.phase.changed', { phase: 'intake' }),
          event(runId, next(), asked, 'inqtrix.agent.phase.changed', { phase: 'execution', previous_phase: 'intake' }),
          event(runId, next(), answered, 'inqtrix.run.failed', {
            error: { code: turn.failedWith, message: 'The server restarted while the run was open.' },
          }),
        ],
        type: 'appendApiRunEvents',
      },
    ]
  }
  const events = [
    event(runId, next(), asked, 'inqtrix.agent.phase.changed', { phase: 'intake' }),
    event(runId, next(), asked, 'inqtrix.agent.phase.changed', { phase: 'execution', previous_phase: 'intake' }),
    ...(turn.tool
      ? [
        event(runId, next(), asked, 'inqtrix.agent.tool.started', {
          args_preview: turn.tool.preview,
          tool: turn.tool.name,
          tool_call_id: `call-${runId}`,
        }),
        event(runId, next(), answered, 'inqtrix.agent.tool.finished', {
          status: 'success',
          tool: turn.tool.name,
          tool_call_id: `call-${runId}`,
        }),
      ]
      : []),
    ...(turn.model
      ? [event(runId, next(), answered, 'inqtrix.node.model_resolution', {
        effort: '',
        effort_source: 'provider_default',
        model: turn.model,
        model_source: 'tier:high',
        node: 'agent_kernel',
        requested_tier: '',
        tier: 'high',
      })]
      : []),
    event(runId, next(), answered, 'inqtrix.agent.artifact.created', {
      artifact_id: answer.meta.artifact_id, kind: 'answer', revision: 1, updated_by: 'agent',
    }),
    event(runId, next(), answered, 'inqtrix.agent.phase.changed', { phase: 'done', previous_phase: 'execution' }),
    event(runId, next(), answered, 'inqtrix.agent.outcome', demoUnreviewedOutcome(runId, turn.tier === 'schnell' ? 'waived' : 'not_run')),
    event(runId, next(), answered, 'inqtrix.run.completed', {}),
  ]
  return [
    { select: false, summary, type: 'upsertAgentRunSummary' },
    { events, type: 'appendApiRunEvents' },
    { artifacts: [answer.meta], runId, type: 'setAgentRunArtifacts' },
    { artifact: answer.detail, runId, type: 'setAgentRunArtifactDetail' },
  ]
}

/**
 * The demo project's Agent Desk: its conversations as sessions, newest
 * first, and the actions that bring their finished runs through the
 * reducer. The sessions belong to the demo alone and never cross the
 * session persistence API.
 */
export function agentDemoSessions(seed: ProjectState): {
  actions: ResearchDeskAction[]
  order: string[]
  sessions: Record<string, AgentSessionRecord>
} {
  const conversations = agentDemoConversations(seed)
  const sessions: Record<string, AgentSessionRecord> = {}
  const actions: ResearchDeskAction[] = []
  for (const conversation of conversations) {
    const first = conversation.turns[0]
    const last = conversation.turns.at(-1) ?? first
    sessions[conversation.id] = {
      createdAt: first.askedAt,
      groupId: null,
      id: conversation.id,
      persistable: false,
      runIds: [],
      sourcePolicy: { ...DEFAULT_AGENT_SOURCE_POLICY },
      title: conversation.title,
      updatedAt: last.answeredAt,
    }
    conversation.turns.forEach((turn, index) => {
      actions.push(...turnActions(conversation.id, `${conversation.id}-run-${index + 1}`, turn))
    })
  }
  return { actions, order: conversations.map((conversation) => conversation.id), sessions }
}
