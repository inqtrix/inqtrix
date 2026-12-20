import { motion, useReducedMotion } from 'motion/react'
import { Check, Clock3, CirclePause } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { countLabel } from '@/i18n/plural'
import { useLocale } from '@/i18n/LocaleProvider'
import type { AgentInputReceipt } from './types'
import type { useSessionInputs } from './useSessionInputs'

type Inbox = ReturnType<typeof useSessionInputs>

export function InputRecovery({ inbox }: { inbox: Inbox }) {
  const { t: { agent: { inputs: labels } } } = useLocale()
  const { pending, busy, ready, error } = inbox
  if (!pending && !error) return null
  return (
    <div className="mx-auto mb-2 max-w-5xl rounded-lg bg-muted px-3 py-2 t-meta" role="alert">
      {pending && !error ? labels.unresolved : ready ? labels.sendError : labels.readError}
      {pending && <p className="my-1 max-h-24 overflow-y-auto whitespace-pre-wrap break-words">{pending.text}</p>}
      <div className="flex items-center gap-1">
        {!ready && <Button size="sm" type="button" variant="outline" onClick={() => void inbox.read()}>{labels.retry}</Button>}
        {pending && ready && <Button size="sm" type="button" variant="outline" disabled={busy}
          onClick={() => void inbox.send(pending)}>{labels.retry}</Button>}
        {pending && <Button size="sm" type="button" variant="ghost" disabled={busy}
          onClick={inbox.discard}>{labels.discard}</Button>}
      </div>
    </div>
  )
}

export function InputReceipt({ row, inbox, waiting, replace, replaceLimit }: {
  row: AgentInputReceipt
  inbox: Inbox
  waiting?: string
  replaceLimit?: number
  replace?: () => void
}) {
  const { t: { agent: { inputs: labels } } } = useLocale()
  const reduced = useReducedMotion()
  const exceeds = replace && replaceLimit !== undefined && Array.from(row.text).length > replaceLimit
  const held: Record<string, string> = {
    too_late: labels.late, stopped: labels.stopped, failed: labels.failed, quota_exceeded: labels.quota,
    settings_unavailable: labels.settings, authorization_revoked: labels.access,
    capacity: labels.capacity, unconfirmed: labels.unconfirmed,
  }
  const status = row.hold_reason ? held[row.hold_reason] ?? labels.held
    : row.state === 'consumed' ? labels.taken : row.state === 'claimed' ? labels.taking : labels.saved
  const Icon = row.hold_reason ? CirclePause : row.state === 'consumed' ? Check : Clock3
  return (
    <motion.div className="ms-auto flex w-fit max-w-[88%] flex-col items-end gap-0.5"
      initial={reduced ? false : { opacity: 0 }} animate={{ opacity: 1 }} data-testid="agent-input-receipt">
      <div className="flex flex-wrap items-center justify-end gap-x-1.5 t-hint text-muted-foreground">
        <span>{labels[row.delivery]}</span>
        <span className="inline-flex items-center gap-1" role="status"><Icon aria-hidden className="icon-sm" />{status}</span>
        {waiting && !row.hold_reason && row.state === 'pending' && <span>· {waiting}</span>}
      </div>
      <p className="inqtrix-user-bubble min-w-0 max-w-full whitespace-pre-wrap break-words rounded-lg px-3 py-1.5 t-body">
        {row.text}
      </p>
      {row.state === 'pending' && (
        <div className="flex flex-wrap justify-end gap-x-3 t-hint"
          onMouseDown={(event) => {
            // Keep the focused composer from collapsing and moving this target
            // between mouse-down and click. Tab and Enter still use the button.
            if (event.button === 0 && document.activeElement?.closest('.agent-composer-container')) event.preventDefault()
          }}>
          {exceeds && <span className="text-warning">{countLabel(replaceLimit, labels.charactersOne, labels.characters)}</span>}
          {replace && <button className="inqtrix-focus min-h-control-sm text-brand hover:underline" type="button"
            disabled={exceeds || inbox.busy || !!inbox.pending} onClick={replace}>{labels.asOrder}</button>}
          <button type="button" className="inqtrix-focus min-h-control-sm text-muted-foreground hover:text-foreground"
            disabled={inbox.busy} onClick={() => void inbox.cancel(row)}>{labels.withdraw}</button>
        </div>
      )}
    </motion.div>
  )
}
