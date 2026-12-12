import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { ComposerGateTray, pendingGate, type AgentGateActions } from '@/features/agent/ComposerGateTray'
import { canEditAgentRun, type AgentRunRecord } from '@/features/agent/model'
import { useLocale } from '@/i18n/LocaleProvider'

/**
 * The gate a research waits at, on its page: the tray of the Agent Desk, and
 * under a question the field its hint names, which answers in free words as
 * the input of the Agent Desk does.
 */
export function ResearchGate({ actions, run }: { actions: AgentGateActions; run: AgentRunRecord }) {
  const { t } = useLocale()
  const d = t.deepResearch
  const gate = pendingGate(run)
  const [text, setText] = useState('')
  const [sending, setSending] = useState(false)
  const asks = gate?.kind === 'clarification' || gate?.kind === 'child_clarification'
  const send = () => {
    const answer = text.trim()
    if (!gate || answer === '' || sending) return
    setSending(true)
    const answered = gate.kind === 'clarification'
      ? actions.answerClarification(run.runId, gate.clarification.clarificationId, { answer })
      : gate.kind === 'child_clarification'
        ? actions.answerChildClarification(run.runId, gate.childRunId, gate.clarification.clarificationId, { answer })
        : Promise.resolve()
    void Promise.resolve(answered)
      .then(() => setText(''), () => undefined)
      .finally(() => setSending(false))
  }
  return (
    // The tray of the gate takes the page's width here, not the composer's.
    <div className="inqtrix-research-gate-body [&>div:first-child>div]:m-0 [&>div:first-child>div]:max-w-none">
      <ComposerGateTray actions={actions} run={run} />
      {asks && canEditAgentRun(run) ? (
        <form
          className="flex items-center gap-2"
          data-research-gate-answer
          onSubmit={(event) => {
            event.preventDefault()
            send()
          }}
        >
          <Input
            aria-label={d.answerFree}
            className="min-w-0 flex-1"
            disabled={sending}
            onChange={(event) => setText(event.target.value)}
            placeholder={d.answerFree}
            value={text}
          />
          <Button disabled={sending || text.trim() === ''} size="sm" type="submit" variant="outline">
            {t.agent.tray.clarifySubmit}
          </Button>
        </form>
      ) : null}
    </div>
  )
}
