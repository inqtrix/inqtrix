import { useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Dialog } from '@/components/ui/dialog'
import { State } from '@/components/ui/state'
import { SettingsFact, SettingsSection } from '@/components/ui/settings-list'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import type { TranslationDictionary } from '@/i18n/translations'
import {
  type RunBindingGroup,
  runBindingGroups,
  serverContracts,
} from './runBindingsModel'
import { useAdminRunBindings } from './useAdminRunBindings'
import { fill } from '@/i18n/fill'

type Notice = { tone: 'success' | 'error'; text: string }

function messageOf(error: unknown): string {
  return error instanceof Error ? error.message : String(error)
}

function statusLabel(status: string, t: TranslationDictionary): string {
  return (t.adminSystem.runBindingStatus as Record<string, string>)[status] ?? status
}

/**
 * Open runs per mode, status and workflow version, and the cancel of the runs
 * this server cannot run.
 *
 * Only counts reach this view: the run list of the endpoint stays unread, so
 * no question, title, owner or run id appears. The cancel is the operator's
 * way out after a rollback, when runs bound to a newer version stop every
 * worker that takes them over. It renders on the System page, which only an
 * instance admin reaches; the endpoints check the role again.
 */
export function RunBindingsPanel({ demo }: { demo: boolean }) {
  const { t } = useLocale()
  const s = t.adminSystem
  const { cancel, reload, state } = useAdminRunBindings({ demo, enabled: true })
  const [confirming, setConfirming] = useState<RunBindingGroup | null>(null)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState<Notice | null>(null)
  // The cancel button may be gone once the counts reload (nothing left to
  // end), so the dialog hands the focus back to the section's heading.
  const headingRef = useRef<HTMLHeadingElement>(null)

  const groups = state.bindings ? runBindingGroups(state.bindings) : []

  const confirm = async (group: RunBindingGroup) => {
    setBusy(true)
    try {
      const outcome = await cancel(group.mode)
      setNotice({
        tone: 'success',
        text: s.runBindingsResult(outcome.cancelled, outcome.cancel_requested),
      })
    } catch (error) {
      setNotice({ tone: 'error', text: s.runBindingsCancelFailed(messageOf(error)) })
    } finally {
      setBusy(false)
      setConfirming(null)
    }
  }

  return (
    <div className="min-w-0" data-testid="admin-run-bindings">
      <SettingsSection
        action={demo ? undefined : (
          <Button
            data-testid="admin-run-bindings-reload"
            disabled={busy || state.status === 'loading'}
            onClick={() => void reload()}
            size="sm"
            type="button"
            variant="ghost"
          >
            {s.runBindingsReload}
          </Button>
        )}
        description={s.runBindingsIntro}
        title={s.runBindingsTitle}
        titleRef={headingRef}
      >
        {state.bindings ? (
          <>
            <SettingsFact label={s.runBindingsServerVersions}>
              <span className="inline-flex max-w-full flex-wrap items-center gap-x-3 gap-y-0.5" data-run-binding-contracts>
                {serverContracts(state.bindings).map(([mode, contract]) => (
                  <span key={mode}>{s.runBindingsModeVersion(mode, contract)}</span>
                ))}
              </span>
            </SettingsFact>
            {groups.length === 0 ? (
              <p className="py-2 t-meta text-muted-foreground">{s.runBindingsNone}</p>
            ) : (
              groups.map((group) => (
                <RunBindingGroupRow
                  busy={busy}
                  group={group}
                  key={group.mode}
                  onCancel={() => setConfirming(group)}
                  showCancel={!demo}
                />
              ))
            )}
          </>
        ) : (
          <p className="py-2 t-meta text-muted-foreground">
            {state.status === 'loading' || state.status === 'idle'
              ? s.runBindingsLoading
              : state.error ?? s.runBindingsUnavailable}
          </p>
        )}
      </SettingsSection>
      {notice ? (
        <p
          className={notice.tone === 'error' ? 'pt-2 t-meta text-destructive' : 'pt-2 t-meta text-muted-foreground'}
          role="status"
        >
          {notice.text}
        </p>
      ) : null}
      {confirming ? (
        <Dialog
          closeLabel={t.common.back}
          description={confirming.mode}
          footer={(
            <>
              <Button onClick={() => setConfirming(null)} size="sm" type="button" variant="ghost">
                {t.common.back}
              </Button>
              <Button
                data-testid="admin-run-bindings-confirm"
                disabled={busy}
                onClick={() => void confirm(confirming)}
                size="sm"
                type="button"
                variant="destructive"
              >
                {s.runBindingsConfirmAction}
              </Button>
            </>
          )}
          onClose={() => setConfirming(null)}
          open
          returnFocusTarget={headingRef.current}
          title={countLabel(
            confirming.outsideRuns,
            s.runBindingsConfirmTitleOne,
            s.runBindingsConfirmTitle,
          )}
        >
          <div className="flex flex-col gap-2">
            <p className="t-body text-foreground">
              {fill(countLabel(
                confirming.outsideRuns,
                s.runBindingsConfirmBodyOne,
                s.runBindingsConfirmBody,
              ), { mode: confirming.mode })}
            </p>
            <p className="t-meta text-muted-foreground">{s.runBindingsConfirmNote}</p>
          </div>
        </Dialog>
      ) : null}
    </div>
  )
}

/**
 * One mode's counts and its cancel: the mode as the server calls it and the
 * version this server runs, then a line per version and status with how many
 * runs stand there. Runs no worker of this server will run are marked as
 * needing attention. While a cancel runs, the button stays in place,
 * disabled, instead of leaving the layout.
 */
export function RunBindingGroupRow({
  busy,
  group,
  onCancel,
  showCancel,
}: {
  busy: boolean
  group: RunBindingGroup
  onCancel: () => void
  showCancel: boolean
}) {
  const { t } = useLocale()
  const s = t.adminSystem
  const outsideShown = group.rows.some((row) => row.outside && !row.asked)

  return (
    <div className="flex flex-col gap-1.5 py-2" data-run-binding-group={group.mode}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <span className="t-mono text-foreground">{group.mode}</span>
          <span className="t-meta text-muted-foreground">
            {s.runBindingsServerContract(group.serverContract)}
          </span>
        </div>
        {group.outsideRuns > 0 && showCancel ? (
          <Button
            aria-label={fill(countLabel(
              group.outsideRuns,
              s.runBindingsCancelAriaOne,
              s.runBindingsCancelAria,
            ), { mode: group.mode })}
            data-testid={`admin-run-bindings-cancel-${group.mode}`}
            disabled={busy}
            onClick={onCancel}
            size="sm"
            type="button"
            variant="outline"
          >
            {countLabel(
              group.outsideRuns,
              s.runBindingsCancelOne,
              s.runBindingsCancel,
            )}
          </Button>
        ) : null}
      </div>
      <ul className="flex flex-col gap-0.5">
        {group.rows.map((row) => (
          <li
            className="grid grid-cols-[6rem_minmax(0,1fr)_auto] items-center gap-2 t-list-regular"
            data-run-binding-row
            key={`${row.contract}:${row.status}`}
          >
            <span className="text-foreground">{s.runBindingsVersion(row.contract)}</span>
            <span className="text-muted-foreground">{statusLabel(row.status, t)}</span>
            <span className="flex items-center justify-end gap-3 tabular-nums text-foreground">
              {row.outside && !row.asked ? (
                <State data-run-binding-outside tone="attention">
                  {s.runBindingsOutside}
                </State>
              ) : null}
              {countLabel(row.runs, s.runBindingsRunsOne, s.runBindingsRuns)}
            </span>
          </li>
        ))}
      </ul>
      {outsideShown ? (
        <p className="t-meta text-muted-foreground">{s.runBindingsOutsideHint}</p>
      ) : null}
    </div>
  )
}
