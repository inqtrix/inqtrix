import { useEffect, useState } from 'react'

import {
  fetchAdminRunTraceExport,
  listAdminRunEvents,
  type AdminAuditEvent,
} from '@/api/inqtrixClient'
import { Button } from '@/components/ui/button'
import { SectionNotice, SettingsFact, SettingsSection } from '@/components/ui/settings-list'
import { useLocale } from '@/i18n/LocaleProvider'
import { AuditActor, AuditOutcome } from './auditParts'
import { seedAdminRunEvents } from './demo'
import { intlLocale } from '@/lib/time'

type StepEvent = {
  type: string
  sequence: number
  created_at: number
  data: Record<string, unknown>
}

function downloadJson(document_: Record<string, unknown>, name: string) {
  const blob = new Blob([JSON.stringify(document_, null, 2)], {
    type: 'application/json',
  })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = name
  anchor.click()
  URL.revokeObjectURL(url)
}

/**
 * The run behind an entry of the audit trail, as the sheet of the window
 * shows it: what the entry says about the run, the trace actions (JSON
 * export; deep link when a trace UI is configured) and the durable steps.
 * Works WITHOUT Langfuse: the steps come from the durable run events.
 */
export function AuditRun({
  demo,
  row,
  runId,
  traceUiConfigured,
}: {
  demo: boolean
  row: AdminAuditEvent | null
  runId: string
  traceUiConfigured: boolean
}) {
  const { locale, t } = useLocale()
  const a = t.adminAudit
  const [steps, setSteps] = useState<StepEvent[] | null>(null)
  const [stepsError, setStepsError] = useState<string | null>(null)
  const [traceBusy, setTraceBusy] = useState(false)
  const [traceMessage, setTraceMessage] = useState<string | null>(null)
  const [traceUiUrl, setTraceUiUrl] = useState<string | null>(null)

  useEffect(() => {
    let cancelled = false
    // Another run may take the sheet over: nothing of the last one stays.
    setSteps(null)
    setStepsError(null)
    setTraceMessage(null)
    setTraceUiUrl(null)
    if (demo) {
      setSteps(seedAdminRunEvents(runId))
      return () => {
        cancelled = true
      }
    }
    void listAdminRunEvents(runId)
      .then((page) => {
        if (!cancelled) setSteps(page.data)
      })
      .catch((error: unknown) => {
        if (!cancelled) setStepsError(error instanceof Error ? error.message : String(error))
      })
    return () => {
      cancelled = true
    }
  }, [demo, runId])

  const exportTrace = () => {
    setTraceBusy(true)
    setTraceMessage(null)
    void fetchAdminRunTraceExport(runId)
      .then((exported) => {
        downloadJson(exported, `trace-${runId}.json`)
        if (exported.ui_url) setTraceUiUrl(exported.ui_url)
        setTraceMessage(a.traceExported(exported.source))
      })
      .catch((error: unknown) => {
        setTraceMessage(error instanceof Error ? error.message : String(error))
      })
      .finally(() => setTraceBusy(false))
  }

  // The deep link is INDEPENDENT of the export: requiring a download
  // first made "open the trace" a two-step detour. The audit row
  // already tells us whether a trace exists; the URL itself comes from
  // the backend (it carries the Langfuse htmlPath, so the UI needs no
  // project id of its own).
  const openTraceUi = () => {
    if (traceUiUrl) {
      window.open(traceUiUrl, '_blank')
      return
    }
    setTraceBusy(true)
    void fetchAdminRunTraceExport(runId)
      .then((exported) => {
        if (exported.ui_url) {
          setTraceUiUrl(exported.ui_url)
          window.open(exported.ui_url, '_blank')
        } else {
          setTraceMessage(a.traceNoUiUrl)
        }
      })
      .catch((error: unknown) => {
        setTraceMessage(error instanceof Error ? error.message : String(error))
      })
      .finally(() => setTraceBusy(false))
  }

  return (
    <>
      <SettingsSection>
        <SettingsFact label={a.runFact}>
          <span className="break-all t-mono" data-audit-run-id>{runId}</span>
        </SettingsFact>
        {row ? (
          <>
            <SettingsFact label={a.colOutcome}>
              <AuditOutcome outcome={row.outcome} />
            </SettingsFact>
            <SettingsFact label={a.colActor}>
              <AuditActor row={row} />
            </SettingsFact>
            {Object.entries(row.detail).map(([key, value]) => (
              <SettingsFact key={key} label={key}>{String(value)}</SettingsFact>
            ))}
          </>
        ) : null}
      </SettingsSection>

      <div className="flex flex-wrap items-center gap-2" data-audit-run-actions>
        <Button disabled={traceBusy || demo} onClick={exportTrace} size="sm" type="button" variant="outline">
          {a.exportTrace}
        </Button>
        {traceUiConfigured && row?.correlation?.trace_id ? (
          <Button disabled={traceBusy} onClick={openTraceUi} size="sm" type="button" variant="ghost">
            {a.openInLangfuse}
          </Button>
        ) : null}
        {traceMessage ? <span className="t-meta text-muted-foreground" role="status">{traceMessage}</span> : null}
      </div>

      <section className="flex min-w-0 flex-col gap-1" data-audit-steps>
        <h3 className="t-caption text-muted-foreground">{a.stepsTitle}</h3>
        {stepsError ? (
          <SectionNotice>{stepsError}</SectionNotice>
        ) : steps === null ? (
          <p className="t-meta text-muted-foreground">{a.stepsLoading}</p>
        ) : steps.length === 0 ? (
          <p className="t-meta text-muted-foreground" data-audit-steps-empty>{a.stepsEmpty}</p>
        ) : (
          <ol className="divide-y divide-border/70">
            {steps.map((step) => (
              <li
                className="grid grid-cols-[5.5rem_minmax(0,1fr)] items-baseline gap-3 py-1.5"
                data-audit-step
                key={step.sequence}
              >
                <span className="t-mono tabular-nums text-muted-foreground">
                  {new Date(step.created_at * 1000).toLocaleTimeString(intlLocale(locale))}
                </span>
                <span className="min-w-0">
                  <span className="block t-list-regular text-foreground">{step.type}</span>
                  <span className="block truncate t-meta text-muted-foreground">{summarizeStep(step.data)}</span>
                </span>
              </li>
            ))}
          </ol>
        )}
      </section>
    </>
  )
}

function summarizeStep(data: Record<string, unknown>): string {
  const parts: string[] = []
  for (const [key, value] of Object.entries(data)) {
    if (value == null || typeof value === 'object') continue
    parts.push(`${key}=${String(value)}`)
    if (parts.length >= 4) break
  }
  return parts.join(' · ')
}
