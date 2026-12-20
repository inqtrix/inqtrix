import type { RunBudget } from '@/features/researchRuns'
import { useLocale } from '@/i18n/LocaleProvider'
import { formatCount, formatDuration } from '@/lib/time'
import { Meter } from '@/components/ui/meter'
import { thresholdFor } from '@/features/quota'
import { formatCost, meterNames } from './labels'
import { AgentDisclosure } from '../AgentDisclosure'
import type { AgentRunRecord } from '../model'

type Reading = RunBudget['meters'][string]

function measured(item?: Reading) {
  return item ? Math.max(0, item.committed - item.held) : 0
}

function tokens(account: RunBudget) {
  return measured(account.meters.input_tokens) + measured(account.meters.output_tokens)
}

/** Concurrent scopes report absolute account totals, never amounts to add. */
function currentAccounts(run: AgentRunRecord) {
  const accounts = new Map<string, RunBudget>()
  if (run.snapshot?.budget) accounts.set(run.runId, run.snapshot.budget)
  for (const child of Object.values(run.children)) {
    if (child.snapshot?.budget) accounts.set(child.childRunId, child.snapshot.budget)
  }
  for (const entry of Object.values(run.progress ?? {})) {
    const live = entry.budget
    if (!live) continue
    const stored = accounts.get(entry.runId)
    if (!stored || (tokens(live) >= tokens(stored) && Object.entries(live.meters).some(([name, value]) =>
      value.committed > (stored.meters[name]?.committed ?? 0)))) {
      accounts.set(entry.runId, live)
    }
  }
  return accounts
}

function fraction(item: Reading) {
  return item.limit ? item.committed / item.limit : 0
}

export function BudgetMeter({ run }: { run: AgentRunRecord }) {
  const { t, locale } = useLocale()
  const labels = t.agent.overview
  const accounts = currentAccounts(run)
  const root = accounts.get(run.runId)
  if (!root) return null
  const names = meterNames(labels)
  const money = (amount: number) => formatCost(amount, locale)
  const format = (key: string, value: number) =>
    key === 'wall_seconds' ? formatDuration(value) : key === 'cost_micros' ? money(value) : formatCount(value, locale)
  const rows = (account: RunBudget) => {
    const meters = { ...account.meters }
    if (account.run_token_ceiling) {
      meters.tokens = { committed: tokens(account), limit: account.run_token_ceiling, held: 0, leased: 0 }
    }
    return Object.entries(meters)
      .filter(([key, item]) => names[key] && (item.limit || item.committed) && (key !== 'cost_micros' || account.cost_known))
  }
  const nearest = rows(root).filter(([, item]) => item.limit).sort((a, b) => fraction(b[1]) - fraction(a[1]))[0]
  const cost = root.meters.cost_micros
  const summary = [
    labels.usageTitle,
    (root.unknown_calls || root.unknown_leases) && !tokens(root)
      ? `${labels.rowTokens} ${labels.usageUnknown}`
      : `${formatCount(tokens(root), locale)} ${labels.rowTokens}`,
    root.cost_known && cost && nearest?.[0] !== 'cost_micros' && money(cost.committed),
    nearest && nearest[0] !== 'tokens' && `${names[nearest[0]]} ${format(nearest[0], nearest[1].committed)} / ${format(nearest[0], nearest[1].limit!)}`,
  ].filter(Boolean).join(' · ')
  return (
    <AgentDisclosure className="max-w-lg tabular-nums" summary={summary} testId="agent-budget">
      <div className="grid grid-cols-[auto_minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1 pb-2 pt-1 t-meta text-muted-foreground">
        {[...accounts].map(([id, account], index) => (
          <section className="col-span-full grid min-w-0 grid-cols-subgrid items-center gap-y-1 not-first:mt-2" key={id}>
            {accounts.size > 1 && <span className="col-span-full font-medium text-foreground">
              {id === run.runId ? labels.usageRoot : `${labels.usageChild} ${index}`}
            </span>}
            {rows(account).filter(([, item]) => item.limit !== null).map(([key, item]) => {
              const value = format(key, item.committed)
              const text = item.limit === null ? value : `${value} / ${format(key, item.limit)}`
              return (
                <div className="col-span-full grid grid-cols-subgrid items-center" key={key}>
                  <span>{names[key]}</span>
                  {item.limit !== null && item.limit > 0 && (
                    <Meter aria-hidden={false} aria-label={names[key]} aria-valuemax={item.limit} aria-valuemin={0}
                      aria-valuenow={Math.min(item.committed, item.limit)} aria-valuetext={text} role="meter"
                      share={fraction(item)} tone={thresholdFor(item.committed ? fraction(item) : null)} />
                  )}
                  <span className="col-start-3 text-right">{text}</span>
                </div>
              )
            })}
            <div className="col-span-full flex flex-wrap gap-x-3 gap-y-1">
              {rows(account).filter(([, item]) => item.limit === null).map(([key, item]) => (
                <span key={key}>{names[key]} {format(key, measured(item))}</span>
              ))}
              {!account.cost_known && (
                <span>
                  {labels.usageCost} {labels.usageUnknown}
                  {account.meters.cost_micros?.limit ? ' / ' + money(account.meters.cost_micros.limit) : ''}
                </span>
              )}
            </div>
            {(account.unknown_calls > 0 || account.unknown_leases > 0) && <p className="col-span-full">{labels.usageHeld}</p>}
          </section>
        ))}
        {root.run_token_ceiling && <p className="col-span-full">{labels.usageCeiling}</p>}
        {root.children.active > 0 && <p className="col-span-full">{labels.usageFold}</p>}
      </div>
    </AgentDisclosure>
  )
}
