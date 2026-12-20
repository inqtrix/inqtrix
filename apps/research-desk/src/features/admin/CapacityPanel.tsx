import { Fragment, useId, useState } from 'react'

import type { AdminCapacityEvent } from '@/api/inqtrixClient'
import {
  DataList, DataListBody, DataListCell, DataListChevron, DataListColumn, DataListDetail,
  DataListFact, DataListHead, DataListName, DataListRow,
} from '@/components/ui/data-list'
import { SectionIntro, SectionNotice } from '@/components/ui/settings-list'
import { State } from '@/components/ui/state'
import { useLocale } from '@/i18n/LocaleProvider'
import { intlLocale } from '@/lib/time'
import { formatAuditTime } from './auditParts'

const settings = {
  provider_throttled: '',
  provider_quota: '',
  provider_pause: '',
  provider_rate: 'INQTRIX_PROVIDER_LIMITS · requests_per_minute',
  provider_wait: 'INQTRIX_PROVIDER_LIMITS',
  queue_wait: 'INQTRIX_WORKER_CONCURRENCY',
  queue_full: 'RUN_QUEUE_MAX_SIZE',
  chat_full: 'MAX_CONCURRENT',
  pool_budget: 'INQTRIX_DATABASE_POOL_SIZE · INQTRIX_REINDEX_MAX_CONCURRENT · INQTRIX_DELETION_MAX_CONCURRENT'
}

const columns = {
  narrow: 'minmax(0, 1fr) auto',
  roomy: '9rem minmax(0, 1fr) 8rem',
  wide: '9rem minmax(0, 1fr) 9rem 9rem',
}

export function CapacityPanel({ events, loading }: { events?: AdminCapacityEvent[] | null; loading: boolean }) {
  const { t, locale } = useLocale()
  const labels = t.adminSystem.capacity
  const [expanded, setExpanded] = useState<string | null>(null)
  const id = useId()
  const number = new Intl.NumberFormat(intlLocale(locale), { maximumFractionDigits: 2 })
  if (!events) return <SectionNotice>{loading ? labels.loading : labels.unavailable}</SectionNotice>
  return (
    <>
      <SectionIntro>{labels.description}</SectionIntro>
      {events.length === 0 ? <p className="py-6 text-center t-meta text-muted-foreground">{labels.empty}</p> : (
        <DataList columns={columns} data-capacity-history label={labels.operations}>
          <DataListHead>
            <DataListColumn from="roomy">{t.adminAudit.colTime}</DataListColumn>
            <DataListColumn>{labels.event}</DataListColumn>
            <DataListColumn from="wide">{labels.source}</DataListColumn>
            <DataListColumn>{t.adminUsers.colStatus}</DataListColumn>
          </DataListHead>
          <DataListBody>
            {events.map((item, index) => {
              const key = [item.source, item.at, item.reason, item.target, item.state].join('-')
              const detail = id + '-' + index
              const open = expanded === key
              const recovered = item.state === 'recovered'
              const cause = labels.reasons[item.reason]
              return (
                <Fragment key={key}>
                  <DataListRow open={open}>
                    <DataListCell className="t-mono tabular-nums text-muted-foreground" from="roomy">
                      {formatAuditTime(item.at, locale)}
                    </DataListCell>
                    <DataListName
                      aria-controls={open ? detail : undefined}
                      aria-expanded={open}
                      onClick={() => setExpanded(open ? null : key)}
                      title={item.provider ? cause.title + ' · ' + item.provider : cause.title}
                    />
                    <DataListCell className="t-meta text-muted-foreground" from="wide">{item.source}</DataListCell>
                    <DataListCell className="justify-between">
                      <State tone={recovered ? 'done' : 'attention'}>{labels.states[item.state]}</State>
                      <DataListChevron />
                    </DataListCell>
                  </DataListRow>
                  {open ? (
                    <DataListDetail aligned id={detail}>
                      <div className="inqtrix-audit-detail flex min-w-0 max-w-2xl flex-col gap-2">
                        <p className="t-list-regular text-foreground">{recovered ? labels.recovered : cause.hint}</p>
                        <div className="flex flex-wrap gap-x-5 gap-y-1">
                          <DataListFact label={t.adminAudit.colTime} until="roomy">{formatAuditTime(item.at, locale)}</DataListFact>
                          <DataListFact label={labels.source} until="wide">{item.source}</DataListFact>
                          {item.target ? <DataListFact label={labels.target}>{item.target}</DataListFact> : null}
                          <DataListFact label={labels.count}>{number.format(item.count)}</DataListFact>
                          {item.limit != null ? <DataListFact label={labels.limit}>{number.format(item.limit)}</DataListFact> : null}
                          {item.wait_seconds > 0 ? <DataListFact label={labels.wait}>{number.format(item.wait_seconds)} s</DataListFact> : null}
                          {item.seconds > 0 ? <DataListFact label={labels.duration}>{number.format(item.seconds)} s</DataListFact> : null}
                        </div>
                        {!recovered && settings[item.reason] ? (
                          <code className="break-all t-mono text-muted-foreground">{settings[item.reason]}</code>
                        ) : null}
                      </div>
                    </DataListDetail>
                  ) : null}
                </Fragment>
              )
            })}
          </DataListBody>
        </DataList>
      )}
    </>
  )
}
