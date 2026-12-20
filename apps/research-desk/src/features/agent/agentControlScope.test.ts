import { beforeEach, describe, expect, it, vi } from 'vitest'
import {
  cancelResearchRun,
  getAgentRunArtifact,
  listAgentRunApprovals,
  listAgentRunArtifacts,
  listAgentRunClarifications,
  listAgentSessionArtifacts,
  renameAgentRunArtifact,
} from '@/api/inqtrixClient'
import type { ResearchRunSummary } from '@/features/researchRuns/types'
import { agentRunFromSummary, type AgentRunRecord, type AgentSessionArtifactIndex } from './model'
import { agentControlScope, useAgentControlApi } from './useAgentControlApi'

// Execute the hook's fetch effect without a DOM test runtime; the visible
// behaviour is checked live.
vi.mock('react', async (original) => ({
  ...await original<typeof import('react')>(),
  useRef: <T,>(value: T) => ({ current: value }),
  useCallback: <T,>(callback: T) => callback,
  useMemo: <T,>(factory: () => T) => factory(),
  useEffect: (effect: () => unknown) => { effect() },
}))
vi.mock('@/api/inqtrixClient', async (original) => ({
  ...await original<typeof import('@/api/inqtrixClient')>(),
  cancelResearchRun: vi.fn(),
  getAgentRunArtifact: vi.fn(),
  listAgentRunApprovals: vi.fn(),
  listAgentRunArtifacts: vi.fn(),
  listAgentRunClarifications: vi.fn(),
  listAgentSessionArtifacts: vi.fn(),
  renameAgentRunArtifact: vi.fn(),
}))

const summary = (overrides: Partial<ResearchRunSummary>): ResearchRunSummary => ({
  access: { mode: 'owner' }, agent_overrides: {}, created_at: 1, elapsed_seconds: 1, error: null,
  events_url: '/events', finished_at: 2, kind: 'agent', mode: 'agent_kernel', question: 'Q',
  queue_position: null, run_id: 'run', snapshot: {}, stack: 'default',
  started_at: 1, status: 'completed', ...overrides,
} as ResearchRunSummary)

const staleRun = (overrides: Partial<ResearchRunSummary>): AgentRunRecord => {
  const run = agentRunFromSummary(summary(overrides))
  run.approvalsStale = true
  run.clarificationsStale = true
  run.artifactsStale = true
  return run
}

const staleIndex = { stale: true } as unknown as AgentSessionArtifactIndex

beforeEach(() => {
  vi.mocked(cancelResearchRun).mockReset().mockResolvedValue({} as never)
  vi.mocked(getAgentRunArtifact).mockReset().mockResolvedValue({ artifact_id: 'artifact-1' } as never)
  vi.mocked(listAgentRunApprovals).mockReset().mockResolvedValue([] as never)
  vi.mocked(listAgentRunArtifacts).mockReset().mockResolvedValue([] as never)
  vi.mocked(listAgentRunClarifications).mockReset().mockResolvedValue([] as never)
  vi.mocked(listAgentSessionArtifacts).mockReset().mockResolvedValue({ data: [] } as never)
  vi.mocked(renameAgentRunArtifact).mockReset().mockResolvedValue({} as never)
})

describe('control rows of the open session only', () => {
  it('names the runs of the open session only', () => {
    const runs = {
      'run-a': staleRun({ run_id: 'run-a', session_id: 'session-a' }),
      'run-b': staleRun({ run_id: 'run-b', session_id: 'session-b' }),
    }
    expect([...agentControlScope(runs, 'session-a')]).toEqual(['run-a'])
    expect([...agentControlScope(runs, null)]).toEqual([])
  })

  it('does not load the rows of runs in other sessions', async () => {
    // Opening the Agent Desk fetched approvals, clarifications and artifacts
    // for every agent run of every session at once (58 runs, 586 requests
    // after one reload), and the open session waited behind them.
    const dispatch = vi.fn()
    useAgentControlApi({
      apiKey: undefined,
      dispatch,
      enabled: true,
      onEditorDocumentsChanged: vi.fn(),
      runs: {
        'run-a': staleRun({ run_id: 'run-a', session_id: 'session-a' }),
        'run-b': staleRun({ run_id: 'run-b', session_id: 'session-b' }),
      },
      selectedSessionId: 'session-a',
      workspaceId: 'workspace-owner',
    })
    await vi.waitFor(() => expect(dispatch).toHaveBeenCalledTimes(3))
    expect(vi.mocked(listAgentRunApprovals).mock.calls.map((call) => call[0])).toEqual(['run-a'])
    expect(vi.mocked(listAgentRunClarifications).mock.calls.map((call) => call[0])).toEqual(['run-a'])
    expect(vi.mocked(listAgentRunArtifacts).mock.calls.map((call) => call[0])).toEqual(['run-a'])
  })

  it('loads the artifact index of the open session only', async () => {
    const dispatch = vi.fn()
    useAgentControlApi({
      apiKey: undefined,
      dispatch,
      enabled: true,
      onEditorDocumentsChanged: vi.fn(),
      runs: {},
      selectedSessionId: 'session-a',
      sessionArtifacts: { 'session-a': staleIndex, 'session-b': staleIndex },
      workspaceId: 'workspace-owner',
    })
    await vi.waitFor(() => expect(dispatch).toHaveBeenCalledTimes(1))
    expect(vi.mocked(listAgentSessionArtifacts).mock.calls.map((call) => call[0])).toEqual(['session-a'])
  })
})

describe('a session the server does not hold', () => {
  const viewId = 'shared-agent-view:run-shared'
  const sharedRun = () => staleRun({
    access: { mode: 'shared', permission: 'edit' },
    run_id: 'run-shared',
  })
  const control = (
    sessions: Record<string, { persistable?: boolean }>,
    dispatch = vi.fn(),
    sessionId = viewId,
    sessionArtifacts: Record<string, AgentSessionArtifactIndex> = { [sessionId]: staleIndex },
  ) => useAgentControlApi({
    apiKey: undefined,
    dispatch,
    enabled: true,
    onEditorDocumentsChanged: vi.fn(),
    runs: { 'run-shared': sharedRun() },
    selectedSessionId: sessionId,
    sessionArtifacts,
    sessions,
    workspaceId: 'workspace-owner',
  })
  const settled = () => new Promise((resolve) => setTimeout(resolve, 0))

  it('asks for no artifact list of a shared-run view', async () => {
    // The view is a local shell: `GET .../shared-agent-view:<id>/artifacts`
    // answered 404 on every run event and put an error on the session index.
    const dispatch = vi.fn()
    control({ [viewId]: { persistable: false } }, dispatch)
    await settled()
    expect(listAgentSessionArtifacts).not.toHaveBeenCalled()
    expect(dispatch).not.toHaveBeenCalledWith(
      expect.objectContaining({ type: 'markAgentSessionArtifactsError' }),
    )
  })

  it('still asks for the list of a real session', async () => {
    control({ 'session-a': {} }, vi.fn(), 'session-a')
    await settled()
    expect(vi.mocked(listAgentSessionArtifacts).mock.calls.map((call) => call[0]))
      .toEqual(['session-a'])
  })

  it('reports a rename as done without asking for the list of the view', async () => {
    // The rename succeeded on the server; a 404 from the list behind it turned
    // that into "rename failed" for a recipient with edit rights.
    vi.mocked(listAgentSessionArtifacts).mockRejectedValue(
      Object.assign(new Error('not found'), { status: 404 }),
    )
    const result = await control({ [viewId]: { persistable: false } })
      .renameArtifact('run-shared', 'artifact-1', 'Neuer Titel', viewId)
    expect(result).toEqual({ kind: 'renamed' })
    expect(renameAgentRunArtifact).toHaveBeenCalledTimes(1)
    expect(listAgentSessionArtifacts).not.toHaveBeenCalled()
  })

  it('refreshes the list after renaming in a real session', async () => {
    // No stale index here, so the request can only come from the rename.
    const dispatch = vi.fn()
    const result = await control({ 'session-a': {} }, dispatch, 'session-a', {})
      .renameArtifact('run-shared', 'artifact-1', 'Neuer Titel', 'session-a')
    expect(result).toEqual({ kind: 'renamed' })
    expect(vi.mocked(listAgentSessionArtifacts).mock.calls.map((call) => call[0]))
      .toEqual(['session-a'])
    expect(dispatch).toHaveBeenCalledWith(
      expect.objectContaining({ sessionId: 'session-a', type: 'setAgentSessionArtifacts' }),
    )
  })
})

describe('the stop of one child', () => {
  const control = (access: ResearchRunSummary['access'], dispatch = vi.fn()) => useAgentControlApi({
    apiKey: 'key-1',
    dispatch,
    enabled: true,
    onEditorDocumentsChanged: vi.fn(),
    runs: {
      'run-parent': agentRunFromSummary(summary({ access, run_id: 'run-parent', status: 'waiting_for_children' })),
    },
    selectedSessionId: null,
    workspaceId: 'workspace-owner',
  })

  it('asks the server to stop the child, never its parent, and marks the request on the parent', async () => {
    const dispatch = vi.fn()
    await control({ mode: 'owner' }, dispatch).cancelChildRun('run-parent', 'run-child')
    expect(vi.mocked(cancelResearchRun).mock.calls).toEqual([
      ['run-child', { apiKey: 'key-1', workspaceId: 'workspace-owner' }],
    ])
    expect(dispatch).toHaveBeenCalledWith({
      childRunId: 'run-child',
      runId: 'run-parent',
      type: 'markAgentChildCancelRequested',
    })
  })

  it('stops no child of a run shared for viewing', async () => {
    const dispatch = vi.fn()
    await expect(
      control({ mode: 'shared', permission: 'view' }, dispatch).cancelChildRun('run-parent', 'run-child'),
    ).rejects.toThrow()
    expect(cancelResearchRun).not.toHaveBeenCalled()
    expect(dispatch).not.toHaveBeenCalledWith(
      expect.objectContaining({ type: 'markAgentChildCancelRequested' }),
    )
  })
})

describe('the draft of a reviewed answer', () => {
  it('reads its text from the revision its event names', async () => {
    // The event of the second version carries no text; the run hook reads
    // the draft's revision and hands its text to the run.
    vi.mocked(getAgentRunArtifact).mockResolvedValue({ content_markdown: 'Erste Antwort.' } as never)
    const run = agentRunFromSummary(summary({ run_id: 'run-draft', session_id: 'session-a', status: 'running' }))
    run.answerDraftRevision = {
      artifactId: 'art-answer', createdAt: 1, draftId: 'drf-answer', referenceLabels: [], revision: 1,
    }
    const dispatch = vi.fn()
    useAgentControlApi({
      apiKey: undefined,
      dispatch,
      enabled: true,
      onEditorDocumentsChanged: vi.fn(),
      runs: { 'run-draft': run },
      selectedSessionId: 'session-a',
      workspaceId: 'workspace-owner',
    })
    await vi.waitFor(() => expect(dispatch).toHaveBeenCalledWith({
      markdown: 'Erste Antwort.', revision: 1, runId: 'run-draft', type: 'setAgentAnswerDraftText',
    }))
    expect(vi.mocked(getAgentRunArtifact).mock.calls.map((call) => call.slice(0, 3)))
      .toEqual([['run-draft', 'art-answer', 1]])
  })
})
