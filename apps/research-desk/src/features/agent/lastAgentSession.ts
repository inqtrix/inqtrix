/**
 * The agent session a user opened last, remembered in this browser for each
 * user and workspace, so that a reload opens it again. The server keeps no
 * selection; a storage that refuses to work (private mode, blocked site data,
 * a full quota) means "no choice", never a broken desk.
 */

type StorageLike = Pick<Storage, 'getItem' | 'setItem'>

export type LastAgentSessionScope = { userId: string; workspaceId: string }

function lastAgentSessionKey({ userId, workspaceId }: LastAgentSessionScope): string {
  return `inqtrix.researchDesk.lastAgentSession.${workspaceId}.${userId}`
}

/** The session this user opened last in this workspace, or `null`. */
export function readLastAgentSession(
  storage: StorageLike | null,
  scope: LastAgentSessionScope,
): string | null {
  try {
    const value = storage?.getItem(lastAgentSessionKey(scope))
    return typeof value === 'string' && value.length > 0 ? value : null
  } catch {
    return null
  }
}

export function rememberLastAgentSession(
  storage: StorageLike | null,
  scope: LastAgentSessionScope,
  sessionId: string,
): void {
  try {
    storage?.setItem(lastAgentSessionKey(scope), sessionId)
  } catch {
    // Not remembered: the next reload opens the newest session.
  }
}

/** This page's local storage, or `null` where reading it is refused. */
export function browserStorage(): StorageLike | null {
  try {
    return typeof window === 'undefined' ? null : window.localStorage
  } catch {
    return null
  }
}
