import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  cancelAgentInput, readAgentInputs, sendAgentInput, type ClientOptions, type InqtrixRequestError,
} from '@/api/inqtrixClient'
import type { AgentDemoActions } from './demo'
import { restoreInput, saveInput, storageWritable, tabStorage, type InputScope, type TabSends } from './sessionInputs'
import type { AgentInputReceipt, SendAgentInput } from './types'

type View = {
  scope: InputScope | null
  rows: AgentInputReceipt[]
  pending: SendAgentInput | null
  ready: boolean
  error?: string
}

export function useSessionInputs(
  tabSends: TabSends,
  session: string | undefined, user: string | null, client: ClientOptions | null,
  demo: AgentDemoActions | null, refresh: number, runVersion: string,
) {
  const scope = useMemo<InputScope | null>(() =>
    session && (demo || user) ? [user ?? 'demo', client?.workspaceId ?? '', session] : null,
  [session, user, client?.workspaceId, demo])
  const [view, setView] = useState<View>({ scope: null, rows: [], pending: null, ready: false })
  const [busy, setBusy] = useState(false)
  const [writable, setWritable] = useState(storageWritable)
  const serial = useRef(0)
  const active = useRef(scope)
  const sending = useRef<string | null>(null)
  active.current = scope
  const current = view.scope === scope
  const rows = current ? view.rows : []
  const pending = current ? view.pending : null

  // A sequence is an insertion cursor. An existing receipt can change below it.
  const read = useCallback(async () => {
    if (!scope) return
    const attempt = ++serial.current
    try {
      const data = demo ? demo.inputs.list(scope[2]) : (await readAgentInputs(scope[2], undefined, client!)).data
      if (attempt !== serial.current || active.current !== scope) return
      const saved = tabSends.get(scope[2])?.message ?? (demo ? null : restoreInput(tabStorage(), scope))
      const found = saved && data.some((row) => row.client_key === saved.client_key)
      if (found) saveInput(tabStorage(), scope, null)
      setView((last) => {
        const recovered = saved?.client_key === sending.current ? null : saved
        const waiting = last.scope === scope ? last.pending ?? recovered : recovered
        // A read begun before POST may still be missing its newly acknowledged row.
        const seen = new Set(data.map((row) => row.input_id))
        const extra = last.scope === scope ? last.rows.filter((row) => !seen.has(row.input_id)) : []
        const merged = extra.length ? [...data, ...extra].sort((a, b) => a.sequence - b.sequence) : data
        return { scope, rows: merged, ready: true, pending: waiting && !merged.some(
          (row) => row.client_key === waiting.client_key,
        ) ? waiting : null }
      })
    } catch (error) {
      if (attempt === serial.current && active.current === scope) {
        setView((last) => ({
          scope, ready: false, error: String(error),
          rows: last.scope === scope ? last.rows : [],
          pending: last.scope === scope ? last.pending : restoreInput(tabStorage(), scope),
        }))
      }
    }
  }, [scope, client, demo, tabSends])

  useEffect(() => {
    if (!scope) return
    void read()
    const unsubscribe = demo?.inputs.subscribe(() => void read())
    return () => { serial.current++; unsubscribe?.() }
  }, [scope, demo, read, refresh, runVersion])

  async function send(message: SendAgentInput, version?: number) {
    if (!scope || busy || (pending && pending.client_key !== message.client_key)) return false
    if (!demo && !saveInput(tabStorage(), scope, message) && writable) {
      setWritable(false)
      return false
    }
    if (!pending) tabSends.set(scope[2], { message, version })
    sending.current = message.client_key
    setBusy(true)
    try {
      const receipt = demo ? demo.inputs.send(scope[2], message) : await sendAgentInput(scope[2], message, client!)
      if (receipt.client_key !== message.client_key || receipt.session_id !== scope[2]) {
        throw new Error('Unexpected input receipt.')
      }
      if (!demo && restoreInput(tabStorage(), scope)?.client_key === message.client_key) {
        saveInput(tabStorage(), scope, null)
      }
      if (active.current !== scope) return false
      setView((last) => {
        // An invalidation can deliver the newer receipt before POST returns.
        const existing = last.scope === scope ? last.rows : []
        const known = existing.some((row) => row.input_id === receipt.input_id)
        return {
          scope, pending: null, ready: true,
          rows: known ? existing : [...existing, receipt].sort((a, b) => a.sequence - b.sequence),
        }
      })
      if (message.replaces_input_id) void read()
      return true
    } catch (error) {
      const status = (error as InqtrixRequestError).status
      const refused = status && status >= 400 && status < 500 && status !== 408
      if (refused && !pending && active.current === scope && !demo
        && restoreInput(tabStorage(), scope)?.client_key === message.client_key) {
        tabSends.delete(scope[2])
        saveInput(tabStorage(), scope, null)
      }
      if (active.current === scope) {
        setView((last) => last.rows.some((row) => row.client_key === message.client_key) ? last : {
          ...last, pending: refused && !pending ? null : message, error: refused ? String(error) : undefined,
        })
      }
      return false
    } finally { sending.current = null; setBusy(false) }
  }

  async function cancel(row: AgentInputReceipt) {
    if (!scope || busy || row.state !== 'pending') return
    setBusy(true)
    try {
      if (demo) demo.inputs.cancel(row.input_id)
      else await cancelAgentInput(scope[2], row.input_id, client!)
      if (active.current === scope) await read()
    } catch (error) {
      if (active.current === scope) {
        await read()
        setView((last) => ({ ...last, error: String(error) }))
      }
    } finally { setBusy(false) }
  }

  function discard() {
    if (!scope) return
    tabSends.delete(scope[2])
    saveInput(tabStorage(), scope, null)
    setView((last) => ({ ...last, pending: null, error: undefined }))
  }

  return { rows, pending, busy, writable: !!demo || writable, ready: current && view.ready,
    error: current ? view.error : undefined, cancel, discard, read, send }
}
