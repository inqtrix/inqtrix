import { useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import type { BudgetCheckpoint } from '@/features/researchRuns'
import { useLocale } from '@/i18n/LocaleProvider'
import { formatCost } from './labels'

type Meter = BudgetCheckpoint['meter']
export type CheckpointDraft = { meter: Meter; amount: string }

export function checkpointValue(draft: CheckpointDraft | undefined, maximum: number | undefined): BudgetCheckpoint | undefined {
  if (!draft || !maximum) return
  const { meter, amount } = draft
  const usd = meter === 'cost_micros'
  if (!(usd ? /^\d+(?:[.,]\d{1,6})?$/ : /^\d+$/).test(amount)) return
  const value = Number(amount.replace(',', '.')) * (usd ? 1_000_000 : 1)
  const units = Math.round(value)
  if (Number.isSafeInteger(units) && units > 0 && units < maximum) return { meter, value: units }
}

export function Checkpoint({ draft: selected, limits, priced, onChange, onClose }: {
  draft?: CheckpointDraft
  limits: Partial<Record<Meter, number>>
  onClose: () => void
  priced: boolean
  onChange: (choice?: CheckpointDraft) => void
}) {
  const { t, locale } = useLocale()
  const o = t.agent.overview
  const [draft, setDraft] = useState(selected)
  const maximum = draft?.meter === 'cost_micros' && !priced ? undefined : draft && limits[draft.meter]
  const cost = draft?.meter === 'cost_micros'
  const allowed = draft && checkpointValue(draft, maximum)
  return (
    <Dialog
      open
      title={o.checkpoint}
      closeLabel={t.common.close}
      onClose={onClose}
      contentClassName="max-w-sm"
      footer={(
        <>
          <Button type="button" variant="outline" onClick={onClose}>{t.common.cancel}</Button>
          <Button type="button" disabled={!!draft && !allowed} onClick={() => {
            onChange(draft)
            onClose()
          }}>{o.checkpointApply}</Button>
        </>
      )}
    >
      <div className="flex items-center gap-2">
        <Select value={draft?.meter ?? 'default'} onValueChange={value =>
          setDraft(value === 'default' ? undefined : { meter: value as Meter, amount: '' })}>
          <SelectTrigger aria-label={o.checkpoint}><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="default">{o.checkpointDefault}</SelectItem>
            <SelectItem value="model_calls">{o.usageModel}</SelectItem>
            <SelectItem value="tool_calls">{o.rowToolCalls}</SelectItem>
            <SelectItem value="cost_micros" disabled={!priced}>{o.usageCost} (USD)</SelectItem>
          </SelectContent>
        </Select>
        {draft && <Input
          aria-label={o.checkpointAmount}
          aria-invalid={!allowed}
          className="w-24 shrink-0 tabular-nums"
          inputMode={cost ? 'decimal' : 'numeric'}
          value={draft.amount}
          onChange={event => setDraft({ ...draft, amount: event.currentTarget.value })}
        />}
      </div>
      {draft && maximum && <p className="mt-2 t-meta-sm text-muted-foreground">
        {o.checkpointHint.replace('{max}', () => cost ? formatCost(maximum, locale) : String(maximum))}
      </p>}
      {!priced && <p className="mt-2 t-meta-sm text-muted-foreground">{o.checkpointUnpriced}</p>}
    </Dialog>
  )
}
