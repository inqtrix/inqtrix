import { useState } from 'react'

import { X } from '@/components/icons'
import { useLocale } from '@/i18n/LocaleProvider'

/** A failure the person has to see above the workspace, such as a failed
 * project action (load, save, export, move to server), shown until it is
 * dismissed: never silent. */
export function ActionErrorBand({ message, onDismiss }: { message: string; onDismiss: () => void }) {
  const { t } = useLocale()
  return (
    <div
      className="flex items-center gap-2 border-b border-border bg-destructive-subtle px-4 py-2 text-destructive"
      role="alert"
    >
      <span className="min-w-0 flex-1 truncate t-body" title={message}>
        {message}
      </span>
      <button
        aria-label={t.common.close}
        className="shrink-0 rounded-md p-1 hover:bg-destructive/15"
        onClick={onDismiss}
        type="button"
      >
        <X className="icon-md" />
      </button>
    </div>
  )
}

/**
 * A failed background sync: something the person changed has not reached the
 * server. It stands above the workspace while the failure lasts; dismissed,
 * it stays away until the sync recovers and fails again or fails differently.
 */
export function SyncErrorBand({ error }: { error: string | null }) {
  const { t } = useLocale()
  const [dismissed, setDismissed] = useState<string | null>(null)
  // A recovered sync forgets the dismissal, so its next failure shows again.
  if (error === null && dismissed !== null) setDismissed(null)
  if (error === null || error === dismissed) return null
  return <ActionErrorBand message={`${t.topbar.serverSyncError}: ${error}`} onDismiss={() => setDismissed(error)} />
}
