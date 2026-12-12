import type { Dispatch } from 'react'

import type { ProjectState } from '@/features/project/types'
import type { ResearchDeskAction } from '@/features/researchDesk/state'
import { clearScrollMemory } from '@/features/scroll/scrollMemory'
import { isConversation } from '@/features/deepResearch/researchLibrary'
import { useLocale } from '@/i18n/LocaleProvider'
import { AgentSessionRail } from './AgentSessionRail'
import { agentScrollKey } from './agentScroll'
import type { AgentSessionSync } from './useAgentSessionsApi'

/**
 * The Agent Desk's sessions as the sidebar shows them on every page and in
 * the phone's drawer: the rail with its actions, wired to the store and to
 * the session sync, which the shell runs. Choosing a session selects it and
 * hands over to `onChoose`, which opens the Agent Desk with it. A Deep
 * Research is no conversation: it stands under "Deep Research", not here.
 */
export function AgentSessionList({
  dispatch,
  onChoose,
  sessionsKnown,
  state,
  sync,
}: {
  dispatch: Dispatch<ResearchDeskAction>
  /** After a session was chosen: open the Agent Desk, close the drawer. */
  onChoose: () => void
  /** Whether the first listing of the sessions has finished, with or
   * without success: only then does an empty list mean there are none. */
  sessionsKnown: boolean
  state: ProjectState
  sync: AgentSessionSync
}) {
  const { t } = useLocale()
  const conversations = Object.fromEntries(
    Object.entries(state.agentSessions).filter(([, session]) => isConversation(session)),
  )
  const titleConflict = Object.values(state.agentSessions).find((session) => session.titleConflict)?.titleConflict
  const syncError = (sync.observationStopped ? t.common.observationStopped(sync.error) : sync.error)
    ?? (titleConflict ? t.sessionTitles.conflict(titleConflict) : null)
  return (
    <AgentSessionRail
      onAdoptVisibleOrder={(itemIds, folderIds) => dispatch({
        desk: 'agent',
        folderIds,
        itemIds,
        type: 'adoptExplorerOrder',
      })}
      onChangeSortMode={(mode) => dispatch({ desk: 'agent', mode, type: 'setExplorerSortMode' })}
      onCreateSessionGroup={() =>
        dispatch({ title: t.agent.sessions.createGroup, type: 'createAgentSessionGroup' })}
      onDeleteSession={(sessionId) => {
        const session = state.agentSessions[sessionId]
        if (session?.persistable === false) return
        // The remembered position dies with the session: a later session
        // reusing the id would otherwise inherit a stranger's scroll offset.
        const memoryKey = agentScrollKey(sessionId)
        if (memoryKey) clearScrollMemory(memoryKey)
        void sync.deleteSession(sessionId)
      }}
      onDeleteSessionGroup={(groupId) => dispatch({ groupId, type: 'deleteAgentSessionGroup' })}
      onMoveSessionGroup={(groupId, targetIndex) =>
        dispatch({ groupId, targetIndex, type: 'moveAgentSessionGroup' })}
      onMoveSessionToGroup={(sessionId, groupId, targetIndex) => {
        if (state.agentSessions[sessionId]?.persistable === false) return
        dispatch({ groupId, sessionId, targetIndex, type: 'moveAgentSessionToGroup' })
      }}
      onRenameSession={(sessionId, title) => {
        if (state.agentSessions[sessionId]?.persistable === false) return
        dispatch({ sessionId, title, type: 'renameAgentSession' })
      }}
      onRenameSessionGroup={(groupId, title) =>
        dispatch({ groupId, title, type: 'renameAgentSessionGroup' })}
      onRetrySessionDeletion={(sessionId) => {
        void sync.retrySessionDeletion(sessionId)
      }}
      onSelectSession={(sessionId) => {
        dispatch({ sessionId, type: 'selectAgentSession' })
        onChoose()
      }}
      onTogglePinnedSession={(sessionId) =>
        dispatch({ sessionId, type: 'togglePinnedAgentSession' })}
      pinnedSessionIds={state.ui.pinnedExplorer.agentSessionIds}
      runs={state.agentRuns}
      selectedSessionId={state.selectedAgentSessionId}
      sessionGroupOrder={state.agentSessionGroupOrder}
      sessionGroups={state.agentSessionGroups}
      sessionOrder={state.agentSessionOrder.filter((id) => id in conversations)}
      sessions={conversations}
      sessionsKnown={sessionsKnown}
      sortMode={state.ui.explorerSort.agent}
      syncError={syncError}
    />
  )
}
