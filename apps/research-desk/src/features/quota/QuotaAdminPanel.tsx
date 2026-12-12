import { Fragment, type ReactNode, useEffect, useId, useRef, useState } from 'react'

import type { AdminUser } from '@/api/inqtrixClient'
import { Plus, RotateCcw, Users, X } from '@/components/icons'
import { InitialsAvatar } from '@/components/ui/avatar'
import { Button } from '@/components/ui/button'
import {
  DataList,
  DataListBody,
  DataListCell,
  DataListChevron,
  DataListColumn,
  DataListDetail,
  DataListHead,
  DataListName,
  DataListRow,
} from '@/components/ui/data-list'
import { Dialog } from '@/components/ui/dialog'
import { IconTile } from '@/components/ui/icon-tile'
import { Input } from '@/components/ui/input'
import { Meter } from '@/components/ui/meter'
import { SearchField } from '@/components/ui/search-field'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { Skeleton } from '@/components/ui/skeleton'
import { State } from '@/components/ui/state'
import { candidateUsers } from '@/features/admin/workspaceModel'
import { SectionIntro, SectionNotice } from '@/components/ui/settings-list'
import { personLabel } from '@/features/sharing/shareModel'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import {
  bytesToGbField,
  cellFraction,
  effectiveLimit,
  filterAdminSubjects,
  parseStorageGb,
  QUOTA_DEFAULT_USER_ID,
  quotaPeriodReset,
  quotaPeriodStart,
  scarcestDimension,
  sortAdminSubjects,
  storageDraftAction,
  subjectStatus,
  type QuotaAdminCell,
  type QuotaAdminPerson,
  type QuotaAdminSnapshot,
  type QuotaAdminSortKey,
  type QuotaAdminSubject,
} from './admin'
import {
  formatQuotaAmount,
  limitDraftAction,
  parseLimitValue,
  thresholdFor,
  type QuotaDimensionKey,
} from './model'
import type { useQuotaAdmin } from './useQuotaAdmin'
import { intlLocale } from '@/lib/time'

const SEARCH_DEBOUNCE_MS = 200
const MIN_QUERY_LENGTH = 2
const MAX_RESULTS = 8

/** The columns of the list: a narrow place shows who and in which state, one
 * with room the value closest to its limit as well, a wide one a column per
 * value, under which the field of its limit stands in an open row. */
function columnsFor(values: number) {
  return {
    narrow: 'minmax(0, 1fr) auto',
    roomy: 'minmax(0, 1.4fr) minmax(0, 1fr) 9rem',
    wide: `minmax(0, 1.8fr) ${'minmax(0, 1fr) '.repeat(values)}9rem`,
  }
}

const MATCH_COLUMNS = { narrow: 'minmax(0, 1fr)', roomy: 'minmax(0, 1fr)', wide: 'minmax(0, 1fr)' }

/** Storage is the one value whose fields read in whole GB; every other one
 * is a count. */
const isStorage = (dimension: QuotaDimensionKey): boolean => dimension === 'stored_bytes'

/** A limit as its field shows it: storage in GB, a count in its short form
 * where that says the same number, in digits where it would round. */
function limitFieldText(dimension: QuotaDimensionKey, value: number | null): string {
  if (value == null) return ''
  if (isStorage(dimension)) return bytesToGbField(value)
  const short = formatQuotaAmount(dimension, value)
  return parseLimitValue(short) === value ? short : String(value)
}

/** The name of a value as its field is called; storage says the unit the
 * field reads in. */
function fieldLabel(dimension: QuotaDimensionKey, labels: Labels, storageUnit: string): string {
  return isStorage(dimension) ? `${labels[dimension]} (${storageUnit})` : labels[dimension]
}

/** A limit in words: its amount, or that there is none. */
function formatLimit(dimension: QuotaDimensionKey, limit: number, unlimited: string): string {
  return limit > 0 ? formatQuotaAmount(dimension, limit) : unlimited
}

/** The limit that holds for everyone without one of their own, in words:
 * what is set for all or the installation's value, capped by the
 * installation's ceiling as every limit is. */
function standardText(snapshot: QuotaAdminSnapshot, dimension: QuotaDimensionKey, unlimited: string): string {
  return formatLimit(dimension, effectiveLimit(snapshot, dimension, null) ?? 0, unlimited)
}

type Labels = Record<QuotaDimensionKey, string>

/**
 * The quotas of this installation as a list: who, how much of each limit is
 * used, and in which state. A quota is a few numbers, so its row opens in
 * place: right under it stand the person's own limits. The first row is the
 * limit that holds for everyone without one of their own; it opens the same
 * way.
 */
export function QuotaAdminPanel({
  admin,
  users,
}: {
  admin: ReturnType<typeof useQuotaAdmin>
  /** The accounts of the installation: who a limit can be set for before
   * they have used anything. */
  users: ReadonlyArray<AdminUser>
}) {
  const { locale, t } = useLocale()
  const q = t.quotaAdmin
  const { state } = admin
  const [query, setQuery] = useState('')
  const [sortKey, setSortKey] = useState<QuotaAdminSortKey>('name')
  const [openId, setOpenId] = useState<string | null>(null)
  const [adding, setAdding] = useState(false)
  const [resetTarget, setResetTarget] = useState<QuotaAdminSubject | null>(null)
  const addRef = useRef<HTMLButtonElement>(null)
  const detailId = useId()

  if (!state.available) {
    return <p className="t-meta text-muted-foreground">{q.notAdmin}</p>
  }

  const snapshot = state.snapshot
  const dims = (snapshot?.dimensions ?? []) as QuotaDimensionKey[]
  const labels: Labels = {
    embedding_tokens: t.quota.dimEmbeddingTokens,
    llm_tokens: t.quota.dimLlmTokens,
    runs: t.quota.dimRuns,
    stored_bytes: t.quota.dimStoredBytes,
  }
  const visible = snapshot
    ? sortAdminSubjects(filterAdminSubjects(snapshot.subjects, query), {
        dir: sortKey === 'name' ? 'asc' : 'desc',
        key: sortKey,
      })
    : []
  const nameOf = (person: QuotaAdminPerson) => personLabel(person.display_name, person.email, person.user_id)
  const flowDims = snapshot ? dims.filter((dimension) => !snapshot.stock_dimensions.includes(dimension)) : []
  const standardOpen = openId === QUOTA_DEFAULT_USER_ID

  return (
    <div className="flex min-w-0 flex-col gap-4" data-admin-quotas>
      <SectionIntro
        action={snapshot ? (
          <Button onClick={() => setAdding(true)} ref={addRef} type="button">
            <Plus />
            {q.setLimit}
          </Button>
        ) : undefined}
      >
        {q.description}
      </SectionIntro>

      {state.status === 'error' ? <SectionNotice>{q.loadFailed}</SectionNotice> : null}
      {state.mutationError ? <SectionNotice>{q.saveFailed}</SectionNotice> : null}

      {!snapshot ? (
        // A failed load has said so above; nothing stands in for the list.
        state.status === 'error' ? null : (
          <div aria-busy="true" className="flex flex-col gap-2" data-admin-quotas-loading>
            <Skeleton className="h-control-lg" />
            <Skeleton className="h-control-lg" />
            <Skeleton className="h-control-lg" />
          </div>
        )
      ) : (
        <section className="flex min-w-0 flex-col gap-2" data-quota-members>
          <div className="flex flex-col gap-2 roomy-place:flex-row roomy-place:items-center">
            <SearchField
              bordered
              className="min-w-0 roomy-place:flex-1"
              clearLabel={q.searchClear}
              label={q.searchUser}
              onChange={setQuery}
              placeholder={q.searchUser}
              value={query}
            />
            <Select onValueChange={(value) => setSortKey(value as QuotaAdminSortKey)} value={sortKey}>
              <SelectTrigger aria-label={q.sortLabel} className="w-full shrink-0 roomy-place:w-52" density="table">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="name">{q.sortName}</SelectItem>
                {dims.map((dimension) => (
                  <SelectItem key={dimension} value={dimension}>{q.sortUsage(labels[dimension])}</SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>
          <p className="t-meta text-muted-foreground" data-quota-summary>
            {countLabel(visible.length, q.memberCountOne, q.memberCount)}
            {' · '}
            {periodText(snapshot, locale, q.period)}
          </p>

          <DataList columns={columnsFor(dims.length)} data-admin-quotas-list label={q.navLabel}>
            <DataListHead>
              <DataListColumn>{q.colMember}</DataListColumn>
              {dims.map((dimension) => (
                <DataListColumn from="wide" key={dimension}>{labels[dimension]}</DataListColumn>
              ))}
              <DataListColumn until="wide">{q.colScarcest}</DataListColumn>
              <DataListColumn>{q.colStatus}</DataListColumn>
            </DataListHead>
            <DataListBody>
              {/* What holds for everyone stands first, whatever the list is
                  filtered and sorted by: every other row reads against it. */}
              <DataListRow data-quota-standard open={standardOpen}>
                <DataListName
                  aria-controls={standardOpen ? `${detailId}-standard` : undefined}
                  aria-expanded={standardOpen}
                  leading={<IconTile icon={Users} size="sm" tone="quiet" />}
                  onClick={() => setOpenId(standardOpen ? null : QUOTA_DEFAULT_USER_ID)}
                  title={q.defaultTitle}
                />
                {dims.map((dimension) => (
                  <DataListCell className="t-list-regular tabular-nums text-muted-foreground" from="wide" key={dimension}>
                    <span className="truncate" data-quota-standard-value={dimension}>
                      {standardText(snapshot, dimension, t.quota.unlimited)}
                    </span>
                  </DataListCell>
                ))}
                <DataListCell until="wide" />
                <DataListCell className="justify-end">
                  <DataListChevron />
                </DataListCell>
              </DataListRow>
              {standardOpen ? (
                <DataListDetail aligned data-quota-detail="standard" id={`${detailId}-standard`}>
                  <StandardDetail
                    dims={dims}
                    labels={labels}
                    onClear={(dimension) => void admin.clearLimit(QUOTA_DEFAULT_USER_ID, dimension)}
                    onSet={(dimension, value) => void admin.setLimit(QUOTA_DEFAULT_USER_ID, dimension, value)}
                    snapshot={snapshot}
                  />
                </DataListDetail>
              ) : null}
              {visible.map((subject) => {
                const open = openId === subject.user_id
                const name = nameOf(subject)
                const scarcest = scarcestDimension(subject, dims) as QuotaDimensionKey | null
                return (
                  <Fragment key={subject.user_id}>
                    <DataListRow data-quota-subject={subject.user_id} open={open}>
                      <DataListName
                        aria-controls={open ? `${detailId}-${subject.user_id}` : undefined}
                        aria-expanded={open}
                        detail={subject.email && subject.email !== name ? subject.email : undefined}
                        leading={(
                          <InitialsAvatar
                            className="size-6"
                            displayName={subject.display_name ?? null}
                            email={subject.email ?? null}
                          />
                        )}
                        onClick={() => setOpenId(open ? null : subject.user_id)}
                        title={name}
                      />
                      {dims.map((dimension) => (
                        <DataListCell from="wide" key={dimension}>
                          <QuotaShare cell={subject.dimensions[dimension]} dimension={dimension} />
                        </DataListCell>
                      ))}
                      <DataListCell until="wide">
                        {scarcest ? (
                          <QuotaShare cell={subject.dimensions[scarcest]} dimension={scarcest} label={labels[scarcest]} />
                        ) : (
                          <span className="t-list-regular text-muted-foreground">{t.quota.unlimited}</span>
                        )}
                      </DataListCell>
                      <DataListCell className="justify-between">
                        <SubjectState status={subjectStatus(subject, snapshot)} />
                        <DataListChevron />
                      </DataListCell>
                    </DataListRow>
                    {open ? (
                      <DataListDetail aligned data-quota-detail={subject.user_id} id={`${detailId}-${subject.user_id}`}>
                        <QuotaDetail
                          dims={dims}
                          labels={labels}
                          name={name}
                          onClearLimit={(dimension) => void admin.clearLimit(subject.user_id, dimension)}
                          onResetToStandard={() => void admin.applyOverrides(
                            subject.user_id,
                            dims
                              .filter((dimension) => subject.dimensions[dimension]?.override != null)
                              .map((dimension) => ({ dimension, value: null })),
                          )}
                          onResetUsage={flowDims.length > 0 ? () => setResetTarget(subject) : undefined}
                          onSetLimit={(dimension, value) => void admin.setLimit(subject.user_id, dimension, value)}
                          snapshot={snapshot}
                          subject={subject}
                        />
                      </DataListDetail>
                    ) : null}
                  </Fragment>
                )
              })}
            </DataListBody>
          </DataList>
          {visible.length === 0 ? (
            <p className="py-4 text-center t-meta text-muted-foreground" data-admin-quotas-empty>
              {query.trim() ? q.noMatches : q.noSubjects}
            </p>
          ) : null}
        </section>
      )}

      {adding && snapshot ? (
        <AddLimitDialog
          dims={dims}
          labels={labels}
          listedIds={new Set(snapshot.subjects.map((subject) => subject.user_id))}
          onClose={() => setAdding(false)}
          onSet={(person, dimension, value) => {
            void admin.setLimit(person.id, dimension, value, {
              display_name: person.display_name,
              email: person.email,
              user_id: person.id,
            })
            setAdding(false)
            setQuery('')
            setOpenId(person.id)
          }}
          returnFocusTarget={addRef.current}
          users={users}
        />
      ) : null}

      {resetTarget ? (
        <Dialog
          closeLabel={t.common.close}
          description={q.resetUsageDescription}
          footer={(
            <>
              <Button onClick={() => setResetTarget(null)} size="sm" type="button" variant="ghost">
                {t.common.cancel}
              </Button>
              <Button
                data-quota-reset-confirm
                onClick={() => {
                  void admin.resetUsage(resetTarget.user_id, flowDims)
                  setResetTarget(null)
                }}
                size="sm"
                type="button"
              >
                {q.resetUsageConfirm}
              </Button>
            </>
          )}
          onClose={() => setResetTarget(null)}
          open
          title={q.resetUsageTitle(nameOf(resetTarget))}
        />
      ) : null}
    </div>
  )
}

/** The month the usage counts for and the day it starts again. Both are
 * month boundaries in UTC and are said in UTC, so that west of it nobody
 * reads the month before or the wrong day. */
function periodText(
  snapshot: QuotaAdminSnapshot,
  locale: string,
  say: (month: string, reset: string) => string,
): string {
  const start = quotaPeriodStart(snapshot)
  const month = new Date(start * 1000).toLocaleDateString(intlLocale(locale), { month: 'long', timeZone: 'UTC', year: 'numeric' })
  const reset = new Date(quotaPeriodReset(start) * 1000).toLocaleDateString(intlLocale(locale), {
    day: 'numeric',
    month: 'long',
    timeZone: 'UTC',
  })
  return say(month, reset)
}

/** One limit of an open row: its field, and for a person how much of it is
 * used. */
type LimitEntry = {
  ariaLabel: string
  cell?: QuotaAdminCell
  dimension: QuotaDimensionKey
  /** What holds without this limit and what caps it, said below the field. */
  hint: ReadonlyArray<string | null>
  label: string
  onClear: () => void
  onCommit: (value: number) => void
  unit?: string
  value: number | null
}

/**
 * What an open row of the list shows right under it: a field per limit. In
 * a wide place each field stands under the column of its value and `lead`
 * says under the name what the fields are; below that width every value
 * stands with its name, and for a person with how much is used. At the foot
 * a sentence on how the fields read, and what else one does.
 */
function LimitDetail({
  actions,
  entries,
  lead,
  note,
}: {
  actions?: ReactNode
  entries: ReadonlyArray<LimitEntry>
  lead: string
  note: string
}) {
  const { t } = useLocale()
  const q = t.quotaAdmin
  return (
    <div className="inqtrix-quota-detail">
      <span className="inqtrix-quota-detail-lead t-meta text-muted-foreground" data-quota-lead>{lead}</span>
      {entries.map((entry) => (
        <div className="inqtrix-quota-value" data-quota-value={entry.dimension} key={entry.dimension}>
          <span className="inqtrix-quota-value-head" data-quota-value-head>
            <span className="t-meta text-muted-foreground">{entry.label}</span>
            {entry.cell ? <QuotaShare cell={entry.cell} dimension={entry.dimension} /> : null}
          </span>
          <LimitField
            ariaLabel={entry.ariaLabel}
            clearLabel={q.clearLimit(entry.ariaLabel)}
            dimension={entry.dimension}
            hint={entry.hint}
            onClear={entry.onClear}
            onCommit={entry.onCommit}
            placeholder={lead}
            unit={entry.unit}
            value={entry.value}
          />
        </div>
      ))}
      <div className="inqtrix-quota-detail-foot">
        <p className="t-meta text-muted-foreground" data-quota-note>{note}</p>
        {actions ? <span className="ml-auto flex flex-wrap items-center gap-1" data-quota-actions>{actions}</span> : null}
      </div>
    </div>
  )
}

/**
 * The limits that hold for everyone who has none of their own. An empty
 * field takes the installation's value; what the installation lets nobody
 * exceed stands below it.
 */
export function StandardDetail({
  dims,
  labels,
  onClear,
  onSet,
  snapshot,
}: {
  dims: ReadonlyArray<QuotaDimensionKey>
  labels: Labels
  onClear: (dimension: QuotaDimensionKey) => void
  onSet: (dimension: QuotaDimensionKey, value: number) => void
  snapshot: QuotaAdminSnapshot
}) {
  const { t } = useLocale()
  const q = t.quotaAdmin
  return (
    <LimitDetail
      entries={dims.map((dimension) => {
        const ceiling = snapshot.ceilings[dimension] ?? 0
        return {
          ariaLabel: q.limitForAllField(fieldLabel(dimension, labels, q.storageUnit)),
          dimension,
          hint: [
            q.installationValue(formatLimit(dimension, snapshot.env_defaults[dimension] ?? 0, t.quota.unlimited)),
            ceiling > 0 ? q.atMost(formatQuotaAmount(dimension, ceiling)) : null,
          ],
          label: labels[dimension],
          onClear: () => onClear(dimension),
          onCommit: (value: number) => onSet(dimension, value),
          unit: isStorage(dimension) ? q.storageUnit : undefined,
          value: snapshot.tenant_default[dimension] ?? null,
        }
      })}
      lead={q.limitForAll}
      note={q.defaultDescription}
    />
  )
}

/**
 * The limits of one person: for each value how much is used and the
 * person's own limit, and at the end what else one does: drop the own
 * limits, or start the month's count again.
 */
export function QuotaDetail({
  dims,
  labels,
  name,
  onClearLimit,
  onResetToStandard,
  onResetUsage,
  onSetLimit,
  snapshot,
  subject,
}: {
  dims: ReadonlyArray<QuotaDimensionKey>
  labels: Labels
  name: string
  onClearLimit: (dimension: QuotaDimensionKey) => void
  onResetToStandard: () => void
  /** Absent where nothing counts per month. */
  onResetUsage: (() => void) | undefined
  onSetLimit: (dimension: QuotaDimensionKey, value: number) => void
  snapshot: QuotaAdminSnapshot
  subject: QuotaAdminSubject
}) {
  const { t } = useLocale()
  const q = t.quotaAdmin
  const hasOwn = dims.some((dimension) => subject.dimensions[dimension]?.override != null)
  return (
    <LimitDetail
      actions={hasOwn || onResetUsage ? (
        <>
          {hasOwn ? (
            <Button onClick={onResetToStandard} size="sm" type="button" variant="ghost">
              {q.resetToDefault}
            </Button>
          ) : null}
          {onResetUsage ? (
            <Button onClick={onResetUsage} size="sm" type="button" variant="ghost">
              <RotateCcw />
              {q.resetUsage}
            </Button>
          ) : null}
        </>
      ) : undefined}
      entries={dims.map((dimension) => {
        const ceiling = snapshot.ceilings[dimension] ?? 0
        return {
          ariaLabel: q.ownLimitField(fieldLabel(dimension, labels, q.storageUnit), name),
          cell: subject.dimensions[dimension] ?? { limit: null, override: null, period_start: 0, used: 0 },
          dimension,
          hint: [
            q.standardValue(standardText(snapshot, dimension, t.quota.unlimited)),
            ceiling > 0 ? q.atMost(formatQuotaAmount(dimension, ceiling)) : null,
          ],
          label: labels[dimension],
          onClear: () => onClearLimit(dimension),
          onCommit: (value: number) => onSetLimit(dimension, value),
          unit: isStorage(dimension) ? q.storageUnit : undefined,
          value: subject.dimensions[dimension]?.override ?? null,
        }
      })}
      lead={q.ownLimit}
      note={q.ownLimitNote}
    />
  )
}

/** How much of a limit is used: the amounts in words and the share as a
 * line. With a `label` it names its value first, where no column does. */
export function QuotaShare({
  cell,
  dimension,
  label,
}: {
  cell: QuotaAdminCell | undefined
  dimension: QuotaDimensionKey
  label?: string
}) {
  const { t } = useLocale()
  const used = cell?.used ?? 0
  const limit = cell?.limit != null && cell.limit > 0 ? cell.limit : null
  const fraction = cellFraction(cell)
  return (
    <span className="flex min-w-0 flex-1 flex-col gap-1" data-quota-share={dimension}>
      <span className="truncate t-list-regular tabular-nums">
        {label ? <span className="text-muted-foreground">{label} </span> : null}
        {formatQuotaAmount(dimension, used)}
        <span className="text-muted-foreground">
          {limit == null ? ` · ${t.quota.unlimited}` : ` / ${formatQuotaAmount(dimension, limit)}`}
        </span>
      </span>
      <Meter share={fraction ?? 0} tone={thresholdFor(fraction)} />
    </span>
  )
}

/** The state of a person's quota: a limit is reached, they have limits of
 * their own, or the limits for everyone hold. */
export function SubjectState({ status }: { status: { custom: boolean; exhausted: boolean } }) {
  const { t } = useLocale()
  const q = t.quotaAdmin
  if (status.exhausted) {
    return (
      <State data-quota-state="exhausted" tone="attention">
        {q.stateExhausted}
      </State>
    )
  }
  return status.custom ? (
    <State data-quota-state="custom">{q.stateCustom}</State>
  ) : (
    <State data-quota-state="standard">{q.stateStandard}</State>
  )
}

/**
 * The field of one limit. Leaving it or Enter takes over what stands in it:
 * a number sets the limit (0 means unlimited), an empty field drops it, and
 * what is no number brings back what stood there. A set limit has a cross
 * that drops it.
 */
function LimitField({
  ariaLabel,
  clearLabel,
  dimension,
  hint,
  onClear,
  onCommit,
  placeholder,
  unit,
  value,
}: {
  ariaLabel: string
  clearLabel: string
  dimension: QuotaDimensionKey
  hint: ReadonlyArray<string | null>
  onClear: () => void
  onCommit: (value: number) => void
  placeholder: string
  /** What the field counts in, where its number alone does not say. */
  unit?: string
  value: number | null
}) {
  const shown = limitFieldText(dimension, value)
  const [draft, setDraft] = useState(shown)
  useEffect(() => {
    setDraft(shown)
  }, [shown])

  const takeOver = () => {
    const action = isStorage(dimension) ? storageDraftAction(draft, value) : limitDraftAction(draft, value)
    if (action.kind === 'clear') onClear()
    else if (action.kind === 'commit') onCommit(action.value)
    else setDraft(shown)
  }

  return (
    <div className="flex min-w-0 flex-col gap-1">
      <div className="flex items-center gap-1">
        {/* Under a column the lead says what the fields are, so a field
            there stays empty until a limit stands in it; where there is no
            lead, each field says it itself. */}
        <Input
          aria-label={ariaLabel}
          className="h-control-sm min-w-0 flex-1 tabular-nums placeholder:text-transparent midsize-place:placeholder:text-muted-foreground narrow-place:placeholder:text-muted-foreground"
          inputMode="decimal"
          onBlur={takeOver}
          onChange={(event) => setDraft(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter') event.currentTarget.blur()
          }}
          placeholder={placeholder}
          value={draft}
        />
        {unit ? <span className="t-meta text-muted-foreground" data-quota-unit>{unit}</span> : null}
        {value != null ? (
          <Button aria-label={clearLabel} onClick={onClear} size="icon" type="button" variant="ghost">
            <X />
          </Button>
        ) : null}
      </div>
      <p className="inqtrix-quota-hint t-meta text-muted-foreground" data-quota-hint>
        {hint.filter((part): part is string => part !== null).map((part) => (
          <span key={part}>{part}</span>
        ))}
      </p>
    </div>
  )
}

/**
 * The dialog that sets a first limit for somebody the list does not hold
 * yet: it looks through the accounts of the installation, and for the chosen
 * person takes one value and its limit. The person then stands in the list.
 */
function AddLimitDialog({
  dims,
  labels,
  listedIds,
  onClose,
  onSet,
  returnFocusTarget,
  users,
}: {
  dims: ReadonlyArray<QuotaDimensionKey>
  labels: Labels
  listedIds: ReadonlySet<string>
  onClose: () => void
  onSet: (person: AdminUser, dimension: QuotaDimensionKey, value: number) => void
  returnFocusTarget: HTMLElement | null
  users: ReadonlyArray<AdminUser>
}) {
  const { t } = useLocale()
  const q = t.quotaAdmin
  const [query, setQuery] = useState('')
  const [settled, setSettled] = useState('')
  const [picked, setPicked] = useState<AdminUser | null>(null)
  const [dimension, setDimension] = useState<QuotaDimensionKey>(dims[0])
  const [value, setValue] = useState('')
  const searchRef = useRef<HTMLElement | null>(null)
  const valueRef = useRef<HTMLInputElement>(null)
  const fieldId = useId()

  // The matches follow the typing after a short pause, so a long list of
  // accounts is not searched on every key.
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(query), SEARCH_DEBOUNCE_MS)
    return () => window.clearTimeout(timer)
  }, [query])

  // With a person chosen the keyboard stands in the field of the limit.
  useEffect(() => {
    if (picked) valueRef.current?.focus()
  }, [picked])

  const matches = candidateUsers(users, listedIds, settled).slice(0, MAX_RESULTS)
  const searching = query.trim().length >= MIN_QUERY_LENGTH && settled.trim().length >= MIN_QUERY_LENGTH
  const limit = isStorage(dimension) ? parseStorageGb(value) : parseLimitValue(value)
  const nameOf = (user: AdminUser) => personLabel(user.display_name, user.email, user.id)

  return (
    <Dialog
      closeLabel={t.common.close}
      description={q.addDescription}
      footer={(
        <>
          <Button onClick={onClose} size="sm" type="button" variant="ghost">
            {t.common.cancel}
          </Button>
          <Button
            data-quota-add-confirm
            disabled={!picked || limit == null}
            onClick={() => {
              if (picked && limit != null) onSet(picked, dimension, limit)
            }}
            size="sm"
            type="button"
          >
            {q.addOverride}
          </Button>
        </>
      )}
      initialFocusRef={searchRef}
      onClose={onClose}
      open
      returnFocusTarget={returnFocusTarget}
      title={q.addTitle}
    >
      {picked ? (
        <div className="flex flex-col gap-3" data-quota-add-form>
          <div className="flex items-center gap-2" data-quota-add-person>
            <InitialsAvatar className="size-6" displayName={picked.display_name} email={picked.email} />
            <span className="flex min-w-0 flex-1 flex-col">
              <span className="truncate t-list-regular text-foreground">{nameOf(picked)}</span>
              {picked.email ? <span className="truncate t-mono text-muted-foreground">{picked.email}</span> : null}
            </span>
            <Button onClick={() => setPicked(null)} size="sm" type="button" variant="ghost">
              {q.otherPerson}
            </Button>
          </div>
          <div className="flex items-end gap-2">
            <div className="flex min-w-0 flex-1 flex-col gap-1.5">
              <label className="t-label text-foreground" htmlFor={`${fieldId}-dimension`}>{q.dimension}</label>
              <Select onValueChange={(next) => setDimension(next as QuotaDimensionKey)} value={dimension}>
                <SelectTrigger className="w-full" id={`${fieldId}-dimension`}>
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {dims.map((entry) => (
                    <SelectItem key={entry} value={entry}>{fieldLabel(entry, labels, q.storageUnit)}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            <div className="flex w-32 flex-col gap-1.5">
              <label className="t-label text-foreground" htmlFor={`${fieldId}-limit`}>{q.limitValue}</label>
              <Input
                className="tabular-nums"
                id={`${fieldId}-limit`}
                inputMode="decimal"
                onChange={(event) => setValue(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key === 'Enter' && limit != null) onSet(picked, dimension, limit)
                }}
                ref={valueRef}
                value={value}
              />
            </div>
          </div>
        </div>
      ) : (
        <div
          className="flex flex-col gap-2"
          data-quota-add-search
          onKeyDown={(event) => {
            // Arrow down leads from the field into its matches.
            const target = event.target
            if (event.key !== 'ArrowDown' || !(target instanceof HTMLElement) || target.getAttribute('role') !== 'searchbox') return
            const first = event.currentTarget.querySelector<HTMLElement>('[data-list-name]')
            if (!first) return
            event.preventDefault()
            first.focus()
          }}
          ref={(node) => {
            searchRef.current = node?.querySelector<HTMLElement>('[role="searchbox"]') ?? null
          }}
        >
          <SearchField
            bordered
            clearLabel={t.common.clearSearch}
            label={q.searchPerson}
            onChange={setQuery}
            placeholder={q.searchPerson}
            value={query}
          />
          {!searching ? null : matches.length === 0 ? (
            <p className="t-meta text-muted-foreground" data-quota-add-empty>{q.searchEmpty}</p>
          ) : (
            <DataList columns={MATCH_COLUMNS} data-quota-add-matches label={q.searchResults}>
              <DataListBody>
                {matches.map((candidate) => (
                  <DataListRow data-candidate={candidate.id} key={candidate.id}>
                    <DataListName
                      aria-label={q.pickPerson(nameOf(candidate))}
                      detail={candidate.email}
                      leading={(
                        <InitialsAvatar className="size-6" displayName={candidate.display_name} email={candidate.email} />
                      )}
                      onClick={() => setPicked(candidate)}
                      title={nameOf(candidate)}
                    />
                  </DataListRow>
                ))}
              </DataListBody>
            </DataList>
          )}
        </div>
      )}
    </Dialog>
  )
}
