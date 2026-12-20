import { Fragment, type ReactNode, useId, useState } from 'react'

import type { AdminSystemRuntime } from '@/api/inqtrixClient'
import { SlidersHorizontal } from '@/components/icons'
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
import { IconTile } from '@/components/ui/icon-tile'
import type {
  InqtrixCapabilities,
  InqtrixHealth,
} from '@/features/researchRuns/types'
import { State as StateMark } from '@/components/ui/state'
import { SectionIntro, SettingsFact, SettingsSection } from '@/components/ui/settings-list'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import type { TranslationDictionary } from '@/i18n/translations'
import { formatAuditTime } from './auditParts'
import { deriveSystemFeatureRows } from './adminModel'
import { intlLocale } from '@/lib/time'

type FeatureDetail = {
  description: string
  disabled: string
  enabled: string
  label: string
}

type FeatureState = 'degraded' | 'disabled' | 'enabled'

type RuntimeStatus = 'idle' | 'loading' | 'ready' | 'error'

/** The columns of the list of functions: what it is, and whether it is on. */
const FEATURE_COLUMNS = {
  narrow: 'minmax(0, 1fr) auto',
  roomy: 'minmax(0, 1fr) 9rem',
  wide: 'minmax(0, 1fr) 9rem',
}

/** "knowledge" -> "Knowledge", "hybrid_retrieval" -> "Hybrid Retrieval". */
function humanizeFeature(key: string): string {
  return key
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (character) => character.toUpperCase())
}

function featureDetailFor(
  key: string,
  t: TranslationDictionary,
): FeatureDetail {
  const details = t.adminSystem.featureDetails as Record<string, FeatureDetail>
  const known = details[key]
  if (known) return known

  const label = humanizeFeature(key)
  return {
    description: t.adminSystem.unknownFeatureDescription(label),
    disabled: t.adminSystem.unknownFeatureDisabled,
    enabled: t.adminSystem.unknownFeatureEnabled,
    label,
  }
}

/**
 * What this installation runs on, to read and not to set: groups of facts,
 * each with its name at the start of the line and what the server says at
 * the end, and the functions as a list whose rows open in place. A state is
 * a dot and a word: green where something works, yellow where it needs
 * attention; what merely is so stands as a word.
 *
 * Health and capabilities stay the public discovery surfaces; runtime details
 * come from the admin-gated system endpoint so the UI does not infer
 * infrastructure from feature flags.
 */
export function SystemStatusPanel({
  capabilities,
  health,
  modelCount,
  runtime,
  runtimeError,
  runtimeStatus,
}: {
  capabilities: InqtrixCapabilities | null
  health: InqtrixHealth | null
  /** Models the picker of the chosen stack offers, from `GET /v1/stacks`. */
  modelCount: number
  runtime: AdminSystemRuntime | null
  runtimeError: string | null
  runtimeStatus: RuntimeStatus
}) {
  const { locale, t } = useLocale()
  const s = t.adminSystem
  const features = deriveSystemFeatureRows(capabilities?.features, runtime).filter(
    (feature) => feature.key !== 'openapi',
  )
  const latest = runtime?.capacity_events?.[0]
  const openapiOn = runtime?.api.openapi ?? capabilities?.features.openapi ?? false
  const unavailable = <RuntimeUnavailable error={runtimeError} status={runtimeStatus} />

  return (
    <div className="flex min-w-0 flex-col gap-6" data-admin-system>
      <SectionIntro>{s.description}</SectionIntro>

      <SettingsSection title={s.identityTitle}>
        <SettingsFact label={s.authMode}>
          <Code raw value={health?.auth_mode} />
        </SettingsFact>
        <SettingsFact label={s.llmProvider}>
          <Code value={health?.llm?.provider} />
        </SettingsFact>
        <SettingsFact label={s.searchProvider}>
          <Code value={health?.search?.provider} />
        </SettingsFact>
        <SettingsFact label={s.modelPicker}>
          {countLabel(modelCount, s.modelPickerCountOne, s.modelPickerCount)}
        </SettingsFact>
      </SettingsSection>

      <SettingsSection title={s.runtimeTitle}>
        {runtime ? (
          <>
            <SettingsFact label={s.storageBackend}>
              <Parts>
                <Code value={runtime.storage.backend} />
                {/* What does not outlive a restart is worth a second look. */}
                <State tone={runtime.storage.durable ? 'done' : 'attention'}>
                  {runtime.storage.durable ? s.durableStorage : s.volatileStorage}
                </State>
              </Parts>
            </SettingsFact>
            <SettingsFact label={s.runStore}>
              <Code value={runtime.runs.store} />
            </SettingsFact>
            {runtime.capacity_events !== undefined ? (
              <SettingsFact label={s.capacity.label}>
                {latest ? (
                  <Parts>
                    <State tone={latest.state === 'recovered' ? 'done' : 'attention'}>
                      {s.capacity.reasons[latest.reason].title}
                    </State>
                    <Note>{s.capacity.states[latest.state]} · {formatAuditTime(latest.at, locale)}</Note>
                  </Parts>
                ) : runtime.capacity_events === null ? s.capacity.unavailable : s.capacity.empty}
              </SettingsFact>
            ) : null}
            <SettingsFact label={s.runQueue}>
              <Parts>
                <Code value={runtime.runs.queue} />
                <Availability available={runtime.runs.queue_available} />
                <Note>{runtime.runs.worker_dispatch ? s.workerDispatch : s.inProcessExecution}</Note>
                {runtime.runs.worker_dispatch && runtime.runs.queue_consumers === 0 ? (
                  <State tone="attention">{s.queueNoConsumers}</State>
                ) : null}
                {runtime.runs.worker_dispatch && runtime.runs.queue_consumers != null ? (
                  <Note>
                    {countLabel(runtime.runs.queue_consumers, s.queueConsumersOne, s.queueConsumers)}
                    {runtime.runs.queue_depth == null
                      ? ''
                      : ` · ${countLabel(runtime.runs.queue_depth, s.queueMessagesOne, s.queueMessages)}`}
                  </Note>
                ) : null}
              </Parts>
            </SettingsFact>
            {/* Effective concurrency of THIS api process, read from the
                admin-gated runtime endpoint -- the panel's answer to "which
                value actually governs here". The wording names the scope:
                admission vs. execution is decided by the dispatch word
                above, and the worker fleet's total capacity is unknown to
                the api and deliberately not claimed. */}
            {/* Version-skew guard, same idiom as queue_consumers above: an
                older api image does not publish these fields, and a row
                that would read "undefined" is worse than no row. */}
            {runtime.runs.admission_max_concurrent != null ? (
              <SettingsFact label={s.runAdmissionLimit}>
                <Parts>
                  <Count value={runtime.runs.admission_max_concurrent} />
                  {runtime.runs.queue_max_size != null ? <Note>{s.runQueueSize(runtime.runs.queue_max_size)}</Note> : null}
                </Parts>
              </SettingsFact>
            ) : null}
            {runtime.api.chat_max_concurrent != null ? (
              <SettingsFact label={s.chatConcurrencyLimit}>
                <Count value={runtime.api.chat_max_concurrent} />
              </SettingsFact>
            ) : null}
            {runtime.api.stream_reader_workers != null ? (
              <SettingsFact label={s.streamReaderWorkers}>
                <Count value={runtime.api.stream_reader_workers} />
              </SettingsFact>
            ) : null}
            {runtime.agents?.checkpointer_pool_size != null ? (
              <SettingsFact label={s.agentCheckpointerPool}>
                <Count value={runtime.agents.checkpointer_pool_size} />
              </SettingsFact>
            ) : null}
          </>
        ) : unavailable}
      </SettingsSection>

      <SettingsSection title={s.filesKnowledgeTitle}>
        {runtime ? (
          <>
            <SettingsFact label={s.fileStorage}>
              <Parts>
                <Code value={runtime.files.object_store} />
                <Availability available={runtime.files.object_store_available} />
                <Note>
                  {runtime.files.enabled
                    ? s.fileStorageDetail(
                        runtimeLabel(runtime.files.blob_storage, t),
                        formatBytes(runtime.files.max_file_bytes, locale),
                      )
                    : s.notConfigured}
                </Note>
              </Parts>
            </SettingsFact>
            <SettingsFact label={s.documentParser}>
              <Code value={runtime.files.document_parser} />
            </SettingsFact>
            <SettingsFact label={s.embeddingProvider}>
              <Parts>
                <Code value={runtime.knowledge.embedding_provider} />
                <Note>{runtime.knowledge.embedding_model ?? s.notConfigured}</Note>
              </Parts>
            </SettingsFact>
            <SettingsFact label={s.vectorStore}>
              <Parts>
                <Code value={runtime.knowledge.vector_store} />
                <Availability available={runtime.knowledge.vector_store_available} />
                <Note>{runtime.knowledge.hybrid_retrieval ? s.hybridOn : s.hybridOff}</Note>
                {runtime.knowledge.sparse ? <Note>{runtimeLabel(runtime.knowledge.sparse, t)}</Note> : null}
              </Parts>
            </SettingsFact>
            <SettingsFact label={s.reranker}>
              <Code value={runtime.knowledge.reranker} />
            </SettingsFact>
          </>
        ) : unavailable}
      </SettingsSection>

      <SettingsSection title={s.observabilityTitle}>
        {runtime?.observability ? (
          <>
            <SettingsFact label={s.tracingMode}>
              <Parts>
                {/* The mode as the server spells it: the labels of the
                    runtime map "local" to a storage of another context. */}
                <Code raw value={runtime.observability.tracing} />
                {runtime.observability.tracing !== 'off' ? (
                  <State tone={runtime.observability.tracing_active ? 'done' : 'attention'}>
                    {runtime.observability.tracing_active ? s.tracingActive : s.tracingInactive}
                  </State>
                ) : null}
                {runtime.observability.tracing_active && runtime.observability.sample_rate < 1 ? (
                  <Note>{s.tracingSampleRate(runtime.observability.sample_rate)}</Note>
                ) : null}
              </Parts>
            </SettingsFact>
            <SettingsFact label={s.traceContent}>
              {/* Recorded content is what an administrator must not miss. */}
              {runtime.observability.content_capture ? (
                <State tone="attention">{s.traceContentOn}</State>
              ) : s.traceContentOff}
            </SettingsFact>
            <SettingsFact label={s.traceRetention}>
              <Parts>
                <span>
                  {runtime.observability.retention_days != null
                    ? countLabel(runtime.observability.retention_days, s.traceRetentionDaysOne, s.traceRetentionDays)
                    : runtime.observability.spool
                      ? s.traceRetentionSpool
                      : s.none}
                </span>
                {/* All three prune jobs (trace/audit/ledger) live in the
                    worker; with durable storage but no worker the configured
                    days describe an intent, not an enforced policy. */}
                {!runtime.observability.retention_enforced
                  && (runtime.observability.retention_days != null || runtime.storage.durable) ? (
                  <State tone="attention">{s.retentionNotEnforced}</State>
                ) : null}
              </Parts>
            </SettingsFact>
          </>
        ) : unavailable}
      </SettingsSection>

      <FeatureList
        features={[
          { key: 'openapi', on: openapiOn, reasonCode: null, state: openapiOn ? 'enabled' : 'disabled' },
          ...features.map((feature) => ({
            key: feature.key,
            on: feature.on,
            reasonCode: capabilities?.feature_status?.[feature.key]?.reason_code ?? null,
            state: (capabilities?.feature_status?.[feature.key]?.state
              ?? (feature.on ? 'enabled' : 'disabled')) as FeatureState,
          })),
        ]}
        known={features.length > 0}
      />
    </div>
  )
}

type FeatureRow = { key: string; on: boolean; reasonCode: string | null; state: FeatureState }

/**
 * The functions of the installation as a list: what it is and whether it is
 * on. A function is a few sentences, so its row opens in place: right under
 * it stand what it does, what its state means here, why it is disturbed if
 * it is, and how the server's manifest calls it.
 */
function FeatureList({ features, known }: { features: ReadonlyArray<FeatureRow>; known: boolean }) {
  const { t } = useLocale()
  const s = t.adminSystem
  const [openKey, setOpenKey] = useState<string | null>(null)
  const detailId = useId()

  return (
    <section className="flex min-w-0 flex-col gap-1" data-system-features>
      <h3 className="t-caption text-muted-foreground">{s.featuresTitle}</h3>
      <DataList columns={FEATURE_COLUMNS} data-system-feature-list label={s.featuresTitle}>
        <DataListHead>
          <DataListColumn>{s.colFeature}</DataListColumn>
          <DataListColumn>{t.adminUsers.colStatus}</DataListColumn>
        </DataListHead>
        <DataListBody>
          {features.map((feature) => {
            const detail = featureDetailFor(feature.key, t)
            const open = openKey === feature.key
            const reason = feature.reasonCode
              ? (s.featureReasons as Record<string, string>)[feature.reasonCode]
              : null
            return (
              <Fragment key={feature.key}>
                <DataListRow data-system-feature={feature.key} open={open}>
                  <DataListName
                    aria-controls={open ? `${detailId}-${feature.key}` : undefined}
                    aria-expanded={open}
                    leading={<IconTile icon={SlidersHorizontal} size="sm" tone="quiet" />}
                    onClick={() => setOpenKey(open ? null : feature.key)}
                    title={detail.label}
                  />
                  <DataListCell className="justify-between">
                    <FeatureStateWord on={feature.on} state={feature.state} />
                    <DataListChevron />
                  </DataListCell>
                </DataListRow>
                {open ? (
                  <DataListDetail data-system-feature-detail={feature.key} id={`${detailId}-${feature.key}`}>
                    <div className="flex max-w-2xl flex-col gap-1.5">
                      <p className="t-list-regular text-foreground">{detail.description}</p>
                      <p className="t-meta text-muted-foreground">{feature.on ? detail.enabled : detail.disabled}</p>
                      {reason ? <p className="t-meta text-warning" data-system-feature-reason>{reason}</p> : null}
                      <p className="break-all t-mono text-muted-foreground">{s.featureManifestKey(feature.key)}</p>
                    </div>
                  </DataListDetail>
                ) : null}
              </Fragment>
            )
          })}
        </DataListBody>
      </DataList>
      {known ? null : (
        <p className="py-4 text-center t-meta text-muted-foreground" data-system-features-unavailable>
          {s.unavailable}
        </p>
      )}
    </section>
  )
}

/** Whether a function is on: green when it is, yellow when it is disturbed,
 * grey and quiet when it is off. */
function FeatureStateWord({ on, state }: { on: boolean; state: FeatureState }) {
  const { t } = useLocale()
  const s = t.adminSystem
  if (state === 'degraded') return <State tone="attention">{s.featureDegraded}</State>
  return on ? <State tone="done">{s.featureOn}</State> : <State>{s.featureOff}</State>
}

/** What a fact says, part by part: a name as the server spells it, a state,
 * a note. Parts that do not fit one line go on below. */
function Parts({ children }: { children: ReactNode }) {
  return <span className="inline-flex max-w-full flex-wrap items-center gap-x-2 gap-y-0.5">{children}</span>
}

/** A name the server reports, in the font of names: translated to how it is
 * usually written, or `raw` as the server spells it. */
function Code({ raw = false, value }: { raw?: boolean; value: string | null | undefined }) {
  const { t } = useLocale()
  const shown = value && value.trim() ? (raw ? value : runtimeLabel(value, t)) : t.adminSystem.none
  return <span className="t-mono text-foreground" data-system-code>{shown}</span>
}

/** A number the server reports. */
function Count({ value }: { value: number }) {
  return <span className="tabular-nums" data-system-count>{value}</span>
}

/** A state the server reports: a dot and a word. */
function State({ children, tone }: { children: ReactNode; tone?: 'attention' | 'done' }) {
  return <StateMark data-system-state={tone ?? 'rest'} tone={tone}>{children}</StateMark>
}

/** What merely is so, beside a name or a state. */
function Note({ children }: { children: ReactNode }) {
  return <span className="text-muted-foreground">{children}</span>
}

function Availability({ available }: { available: boolean }) {
  const { t } = useLocale()
  return (
    <State tone={available ? 'done' : 'attention'}>
      {available ? t.adminSystem.reachable : t.adminSystem.unreachable}
    </State>
  )
}

function RuntimeUnavailable({
  error,
  status,
}: {
  error: string | null
  status: RuntimeStatus
}) {
  const { t } = useLocale()
  const message =
    status === 'loading'
      ? t.adminSystem.runtimeLoading
      : error ?? t.adminSystem.runtimeUnavailable

  return <p className="py-2 t-meta text-muted-foreground" data-system-unavailable>{message}</p>
}

function runtimeLabel(value: string, t: TranslationDictionary): string {
  const labels = t.adminSystem.runtimeLabels as Record<string, string>
  return labels[value] ?? value
}

function formatBytes(bytes: number | null, locale: string): string | null {
  if (bytes == null) return null
  if (bytes >= 1_048_576) {
    const mb = bytes / 1_048_576
    return `${new Intl.NumberFormat(intlLocale(locale), { maximumFractionDigits: 1 }).format(mb)} MB`
  }
  return `${new Intl.NumberFormat(intlLocale(locale)).format(bytes)} B`
}
