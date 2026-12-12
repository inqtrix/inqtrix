import { Fragment, useEffect, useId, useState } from 'react'

import {
  adminAuditExportUrl,
  type AdminAuditEvent,
  type AdminAuditFilters,
} from '@/api/inqtrixClient'
import { ChevronDown, Download } from '@/components/icons'
import { Button } from '@/components/ui/button'
import {
  DataList,
  DataListBody,
  DataListCell,
  DataListChevron,
  DataListColumn,
  DataListDetail,
  DataListFact,
  DataListHead,
  DataListName,
  DataListRow,
} from '@/components/ui/data-list'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { Input } from '@/components/ui/input'
import { SearchField } from '@/components/ui/search-field'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { SheetBody, SheetHead, SheetTitle } from '@/components/ui/sheet'
import { Skeleton } from '@/components/ui/skeleton'
import { WindowSheet } from '@/components/ui/window'
import { SectionIntro, SectionNotice } from '@/components/ui/settings-list'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import {
  auditDateInputValue,
  auditEpochFromDateInput,
} from './adminModel'
import { AuditActor, AuditOutcome, formatAuditTime } from './auditParts'
import { AuditRun } from './AuditRunSheet'
import { auditActionWords } from './auditWords'
import type { useAdminAudit } from './useAdminAudit'

const ACTION_GROUPS = [
  { value: 'all', prefix: '' },
  { value: 'runs', prefix: 'run.' },
  { value: 'chat', prefix: 'chat.' },
  { value: 'indexing', prefix: 'indexing.' },
  { value: 'auth', prefix: 'auth.' },
  { value: 'deletion', prefix: 'asset.delete' },
  { value: 'files', prefix: 'file.' },
  { value: 'exports', prefix: 'export.' },
] as const

type ActionGroup = (typeof ACTION_GROUPS)[number]['value']

/** How long the typing of an actor rests before the trail is asked again. */
const ACTOR_PAUSE_MS = 300

/** The columns of the trail: a narrow place shows what happened and how it
 * ended, one with room the moment as well, a wide one who acted and on
 * what. */
const COLUMNS = {
  narrow: 'minmax(0, 1fr) auto',
  roomy: '8.5rem minmax(0, 1fr) 9rem',
  wide: '8.5rem minmax(0, 1.3fr) minmax(0, 1fr) minmax(0, 1.2fr) 9rem',
}

/** The pairs of one of an entry's records, as one line. */
function pairs(record: Record<string, unknown>): string {
  return Object.entries(record).map(([key, value]) => `${key}: ${String(value)}`).join(' · ')
}

/**
 * The audit trail of the installation as a list, newest first: when, what
 * happened (in words, with the action's name as the server writes it below),
 * who acted, on what, and how it ended. An entry is a few facts, so its row
 * opens in place; the run behind an entry opens in the sheet of the window.
 * Above the list stand the filters, at the section's start the export.
 */
export function AuditPanel({
  audit,
  demo,
  filters,
  onFiltersChange,
  traceUiConfigured,
}: {
  audit: ReturnType<typeof useAdminAudit>
  demo: boolean
  filters: AdminAuditFilters
  onFiltersChange: (filters: AdminAuditFilters) => void
  traceUiConfigured: boolean
}) {
  const { locale, t } = useLocale()
  const a = t.adminAudit
  const [openId, setOpenId] = useState<number | null>(null)
  const [sheetRunId, setSheetRunId] = useState<string | null>(null)
  const [actorDraft, setActorDraft] = useState(filters.actor ?? '')
  const detailId = useId()
  const sheetTitleId = useId()
  const activeGroup: ActionGroup =
    ACTION_GROUPS.find((group) => group.prefix === (filters.action ?? ''))?.value ?? 'all'

  // The trail is asked again once the typing of an actor has rested, not on
  // every key.
  useEffect(() => {
    const timer = window.setTimeout(() => {
      const actor = actorDraft.trim() || undefined
      if (actor !== filters.actor) onFiltersChange({ ...filters, actor })
    }, ACTOR_PAUSE_MS)
    return () => window.clearTimeout(timer)
  }, [actorDraft, filters, onFiltersChange])

  const rows = audit.events
  const busy = audit.status === 'loading' && rows.length === 0
  const sheetRow = sheetRunId ? rows.find((row) => row.correlation.run_id === sheetRunId) ?? null : null

  return (
    <div className="flex min-w-0 flex-col gap-4" data-admin-audit>
      <SectionIntro
        action={(
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button data-audit-export disabled={demo} type="button" variant="outline">
                <Download />
                {a.export}
                <ChevronDown className="text-muted-foreground" />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end">
              <DropdownMenuItem onSelect={() => window.open(adminAuditExportUrl('ndjson', filters), '_blank')}>
                {a.exportNdjson}
              </DropdownMenuItem>
              <DropdownMenuItem onSelect={() => window.open(adminAuditExportUrl('csv', filters), '_blank')}>
                {a.exportCsv}
              </DropdownMenuItem>
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      >
        {a.description}
      </SectionIntro>

      {audit.status === 'error' ? <SectionNotice>{audit.error ?? a.loadError}</SectionNotice> : null}

      <section className="flex min-w-0 flex-col gap-2" data-audit-trail>
        <div className="flex flex-wrap items-center gap-2" data-audit-filters>
          <Select
            onValueChange={(value) => {
              const group = ACTION_GROUPS.find((candidate) => candidate.value === value)
              onFiltersChange({ ...filters, action: group?.prefix || undefined })
            }}
            value={activeGroup}
          >
            <SelectTrigger aria-label={a.actionFilter} className="w-44" density="table">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {ACTION_GROUPS.map((group) => (
                <SelectItem key={group.value} value={group.value}>{a.actionGroups[group.value]}</SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Select
            onValueChange={(value) => onFiltersChange({
              ...filters,
              outcome: value === 'all' ? undefined : (value as AdminAuditFilters['outcome']),
            })}
            value={filters.outcome ?? 'all'}
          >
            <SelectTrigger aria-label={a.outcomeFilter} className="w-40" density="table">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="all">{a.outcomeAll}</SelectItem>
              <SelectItem value="success">{a.outcomes.success}</SelectItem>
              <SelectItem value="failure">{a.outcomes.failure}</SelectItem>
              <SelectItem value="denied">{a.outcomes.denied}</SelectItem>
            </SelectContent>
          </Select>
          <SearchField
            bordered
            className="min-w-40 flex-1"
            clearLabel={a.actorFilterClear}
            label={a.actorFilter}
            onChange={setActorDraft}
            placeholder={a.actorFilterPlaceholder}
            value={actorDraft}
          />
          <label className="flex items-center gap-1.5 t-meta text-muted-foreground">
            {a.from}
            <Input
              aria-label={a.fromLabel}
              className="h-control-sm w-36"
              onChange={(event) => onFiltersChange({ ...filters, from: auditEpochFromDateInput(event.target.value) })}
              type="date"
              value={auditDateInputValue(filters.from)}
            />
          </label>
          <label className="flex items-center gap-1.5 t-meta text-muted-foreground">
            {a.to}
            <Input
              aria-label={a.toLabel}
              className="h-control-sm w-36"
              onChange={(event) => onFiltersChange({
                // Exclusive upper bound: a picked day must INCLUDE that
                // day, so shift to the following midnight.
                ...filters,
                to: auditEpochFromDateInput(event.target.value, true),
              })}
              type="date"
              value={auditDateInputValue(filters.to)}
            />
          </label>
        </div>

        {busy ? (
          <div aria-busy="true" className="flex flex-col gap-2" data-admin-audit-loading>
            <Skeleton className="h-control-lg" />
            <Skeleton className="h-control-lg" />
            <Skeleton className="h-control-lg" />
          </div>
        ) : rows.length === 0 ? (
          // A failed load has said so above; an empty trail says so itself.
          audit.status === 'error' ? null : (
            <p className="py-6 text-center t-meta text-muted-foreground" data-admin-audit-empty>{a.empty}</p>
          )
        ) : (
          <>
            <p className="t-meta text-muted-foreground" data-audit-summary>
              {countLabel(rows.length, a.rowCountOne, a.rowCount)}
            </p>
            <DataList columns={COLUMNS} data-admin-audit-list label={t.adminSystem.auditNavLabel}>
              <DataListHead>
                <DataListColumn from="roomy">{a.colTime}</DataListColumn>
                <DataListColumn>{a.colAction}</DataListColumn>
                <DataListColumn from="wide">{a.colActor}</DataListColumn>
                <DataListColumn from="wide">{a.colResource}</DataListColumn>
                <DataListColumn>{a.colOutcome}</DataListColumn>
              </DataListHead>
              <DataListBody>
                {rows.map((row) => {
                  const open = openId === row.id
                  const runId = row.correlation.run_id
                  const words = auditActionWords(row.action, a.words)
                  const time = formatAuditTime(row.occurred_at, locale)
                  return (
                    <Fragment key={row.id}>
                      <DataListRow data-audit-entry={row.id} open={open}>
                        <DataListCell className="t-mono tabular-nums text-muted-foreground" from="roomy">
                          {time}
                        </DataListCell>
                        <DataListName
                          aria-controls={open ? `${detailId}-${row.id}` : undefined}
                          aria-expanded={open}
                          detail={words ? row.action : undefined}
                          onClick={() => setOpenId(open ? null : row.id)}
                          title={words ?? row.action}
                        />
                        <DataListCell from="wide">
                          <AuditActor row={row} />
                        </DataListCell>
                        <DataListCell className="t-list-regular text-muted-foreground" from="wide">
                          <span className="truncate">{row.resource_type} · {row.resource_id}</span>
                        </DataListCell>
                        <DataListCell className="justify-between">
                          <AuditOutcome outcome={row.outcome} />
                          <DataListChevron />
                        </DataListCell>
                      </DataListRow>
                      {open ? (
                        <DataListDetail aligned data-audit-detail={row.id} id={`${detailId}-${row.id}`}>
                          <AuditEntryDetail
                            onOpenRun={runId ? () => setSheetRunId(runId) : undefined}
                            row={row}
                            time={time}
                          />
                        </DataListDetail>
                      ) : null}
                    </Fragment>
                  )
                })}
              </DataListBody>
            </DataList>
          </>
        )}

        {audit.nextCursor ? (
          <div>
            <Button
              data-audit-more
              disabled={audit.status === 'loading'}
              onClick={audit.loadMore}
              size="sm"
              type="button"
              variant="outline"
            >
              {a.loadMore}
            </Button>
          </div>
        ) : null}
      </section>

      <WindowSheet
        labelledBy={sheetTitleId}
        name="audit-run"
        onClose={() => setSheetRunId(null)}
        open={sheetRunId !== null}
        resizeLabel={t.common.resizeSheet}
        subject={sheetRunId ?? undefined}
      >
        {sheetRunId ? (
          <>
            <SheetHead backLabel={t.common.back} closeLabel={t.common.close} onClose={() => setSheetRunId(null)}>
              <SheetTitle id={sheetTitleId}>{a.sheetTitle}</SheetTitle>
            </SheetHead>
            <SheetBody className="inqtrix-place flex flex-col gap-4" data-audit-run={sheetRunId}>
              <AuditRun demo={demo} row={sheetRow} runId={sheetRunId} traceUiConfigured={traceUiConfigured} />
            </SheetBody>
          </>
        ) : null}
      </WindowSheet>
    </div>
  )
}

/**
 * What the open row of an entry shows right under it, from where the
 * action's name begins: the facts the row has no column for at this width,
 * what the entry belongs to and what it holds, and at the end the way to
 * the run behind it, if it has one.
 */
export function AuditEntryDetail({
  onOpenRun,
  row,
  time,
}: {
  /** Absent where no run stands behind the entry. */
  onOpenRun: (() => void) | undefined
  row: AdminAuditEvent
  time: string
}) {
  const { t } = useLocale()
  const a = t.adminAudit
  // Where an entry came from (how the actor signed in, from which address)
  // is left to the export; the list does not show it.
  const records: Array<[string, Record<string, unknown>]> = [
    [a.factCorrelation, row.correlation],
    [a.factDetail, row.detail],
  ]
  return (
    <div className="inqtrix-audit-detail flex flex-wrap items-baseline gap-x-6 gap-y-1.5">
      <DataListFact data-audit-fact="time" label={a.colTime} until="roomy">
        <span className="tabular-nums">{time}</span>
      </DataListFact>
      <DataListFact data-audit-fact="actor" label={a.colActor} until="wide">
        <AuditActor row={row} />
      </DataListFact>
      <DataListFact data-audit-fact="resource" label={a.colResource} until="wide">
        {row.resource_type} · {row.resource_id}
      </DataListFact>
      {row.workspace_id ? (
        <DataListFact data-audit-fact="workspace" label={a.factWorkspace}>
          <span className="t-mono">{row.workspace_id}</span>
        </DataListFact>
      ) : null}
      {records.filter(([, record]) => Object.keys(record).length > 0).map(([label, record]) => (
        <DataListFact data-audit-fact={label} key={label} label={label}>
          <span className="break-words">{pairs(record)}</span>
        </DataListFact>
      ))}
      {onOpenRun ? (
        <span className="ml-auto flex items-center" data-audit-actions>
          <Button data-audit-open-run onClick={onOpenRun} size="sm" type="button" variant="ghost">
            {a.openRun}
          </Button>
        </span>
      ) : null}
    </div>
  )
}
