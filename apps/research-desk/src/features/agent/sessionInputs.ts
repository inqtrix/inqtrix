import type { AgentInputLimits, InputSpace, SendAgentInput } from './types'

export type InputTarget = {
  kind: 'manual' | 'answer' | SendAgentInput['delivery']
  run?: string
  question?: string
}

export function matchesTarget(target: InputTarget, run?: string, question?: string) {
  if (target.kind === 'manual') return !run
  return !!run && target.run === run && (target.kind !== 'answer' || (!!question && question === target.question))
}

export function inputIssue(
  message: Pick<SendAgentInput, 'delivery' | 'text'>, limits: AgentInputLimits, remaining: InputSpace,
) {
  if (!remaining.messages) return 'count'
  if (new TextEncoder().encode(message.text).length > Math.min(limits.max_message_bytes, remaining.bytes)) return 'bytes'
  if (message.delivery === 'next_turn' && Array.from(message.text).length > limits.max_followup_characters) return 'characters'
  return null
}

type TabStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>
export type InputScope = readonly [user: string, workspace: string, session: string]
const prefix = 'inqtrix-agent-input:'

export function tabStorage(): Storage | null {
  try { return globalThis.sessionStorage ?? null } catch { return null }
}

export function saveInput(storage: TabStorage | null, scope: InputScope, send: SendAgentInput | null) {
  if (!storage) return false
  try {
    const key = prefix + JSON.stringify(scope)
    if (send) storage.setItem(key, JSON.stringify(send))
    else storage.removeItem(key)
    return true
  } catch { return false }
}

export function restoreInput(storage: TabStorage | null, scope: InputScope): SendAgentInput | null {
  try {
    const raw = storage?.getItem(prefix + JSON.stringify(scope))
    if (!raw) return null
    const v = JSON.parse(raw) as SendAgentInput
    if (typeof v?.text !== 'string' || !v.text.trim() || typeof v.target_run_id !== 'string' || !v.target_run_id
      || typeof v.client_key !== 'string' || !/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(v.client_key)
      || !Array.isArray(v.source_refs) || !v.source_refs.every((ref) => ref?.kind === 'canvas'
        && typeof ref.id === 'string' && ref.id && Number.isSafeInteger(ref.revision) && ref.revision > 0)
      || (v.delivery === 'next_step' ? v.options !== undefined || v.replaces_input_id !== undefined
        : v.delivery !== 'next_turn' || !v.options || typeof v.options.autonomy !== 'string'
          || (v.options.knowledgeFilters && !Array.isArray(v.options.knowledgeFilters.collectionIds)))) return null
    return v
  } catch { return null }
}

/** Only unconfirmed sends are kept, isolated from other accounts and workspaces. */
export function clearPendingInputs(keepUser?: string, removeSession?: InputScope) {
  const storage = tabStorage()
  if (!storage) return
  try {
    if (removeSession) {
      saveInput(storage, removeSession, null)
      return
    }
    for (let i = storage.length - 1; i >= 0; i--) {
      const key = storage.key(i)
      if (!key?.startsWith(prefix)) continue
      if (keepUser && key.startsWith(prefix + '[' + JSON.stringify(keepUser) + ',')) continue
      storage.removeItem(key)
    }
  } catch { /* Blocked tab storage never prevents signing out. */ }
}

export function storageWritable() {
  const storage = tabStorage()
  if (!storage) return false
  try {
    storage.setItem(prefix + 'probe', '1')
    storage.removeItem(prefix + 'probe')
    return true
  } catch { return false }
}


/** The live tab owns the unconfirmed request while its workspace is unmounted. */
export type TabSends = Map<string, { message: SendAgentInput; version?: number }>

export function inputKey() {
  if (globalThis.crypto.randomUUID) return globalThis.crypto.randomUUID()
  // Browser deployments on a non-secure origin may only have getRandomValues.
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}
