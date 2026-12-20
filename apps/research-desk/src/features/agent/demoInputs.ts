import type { ResearchRunEvent } from '@/features/researchRuns'
import type { AgentInputLimits, AgentInputReceipt, SendAgentInput } from './types'

/** Fixture values from the agent input manifest. */
export const demoInputLimits: AgentInputLimits = {
  max_messages: 16, max_message_bytes: 16_384, max_total_bytes: 65_536,
  max_followup_characters: 60_000, max_sources: 1,
}

export function demoInputs(start: (session: string, message: SendAgentInput) => void) {
  const sessions = new Map<string, string>()
  const rows: AgentInputReceipt[] = []
  const orders = new Map<string, SendAgentInput>()
  const listeners = new Set<() => void>()
  const publish = () => listeners.forEach((notify) => notify())
  let opening: AgentInputReceipt | undefined

  return {
    subscribe(notify: () => void) {
      listeners.add(notify)
      return () => { listeners.delete(notify) }
    },
    list(session: string) {
      return rows.filter((row) => row.session_id === session).map((row) => ({ ...row }))
    },
    started(run: string, session: string) {
      sessions.set(run, session)
      const continuing = !!opening
      if (opening) {
        opening.followup_run_id = run
        opening.state = 'consumed'
        opening = undefined
        publish()
      }
      return continuing
    },
    event(event: ResearchRunEvent) {
      const session = sessions.get(event.run_id)
      if (!session) return
      const ended = event.type === 'inqtrix.run.completed'
      const stopped = event.type === 'inqtrix.run.cancelled' || event.type === 'inqtrix.run.failed'
      const turn = event.type === 'inqtrix.agent.tool.finished'
        || (event.type === 'inqtrix.answer.delta' && event.data.ordinal === 0)
      if (!ended && !stopped && !turn) return
      let changed = false
      for (const row of rows) {
        if (row.session_id !== session || row.state !== 'pending' || row.hold_reason) continue
        if (stopped) row.hold_reason = 'stopped'
        else if (row.delivery === 'next_step' && row.target_run_id === event.run_id) {
          if (turn) row.state = 'consumed'
          else row.hold_reason = 'too_late'
        } else continue
        changed = true
      }
      if (ended) {
        opening = rows.find((row) => row.session_id === session && row.state === 'pending'
          && row.delivery === 'next_turn' && !row.hold_reason)
        if (opening) start(session, orders.get(opening.client_key)!)
      }
      if (changed) publish()
    },
    send(session: string, message: SendAgentInput) {
      const previous = rows.find((r) => r.session_id === session && r.client_key === message.client_key)
      if (previous) return previous
      const row: AgentInputReceipt = {
        input_id: 'inp_' + message.client_key, client_key: message.client_key, sequence: rows.length + 1,
        text: message.text, target_run_id: message.target_run_id, session_id: session, delivery: message.delivery,
        source_refs: message.source_refs.map(({ id, revision }) => ({ artifact_id: id, revision })),
        state: 'pending', followup_run_id: null, hold_reason: null,
      }
      if (message.replaces_input_id) {
        const old = rows.find((item) => item.session_id === session && item.input_id === message.replaces_input_id)
        if (!old || old.state !== 'pending' || !old.hold_reason) throw new Error('Already taken.')
        old.state = 'cancelled'
      }
      orders.set(message.client_key, message)
      rows.push(row)
      if (message.replaces_input_id) {
        opening = row
        start(session, message)
      }
      publish()
      return row
    },
    cancel(id: string) {
      const row = rows.find((item) => item.input_id === id)
      if (!row || row.state !== 'pending') throw new Error('Already taken.')
      row.state = 'cancelled'
      publish()
    },
  }
}
