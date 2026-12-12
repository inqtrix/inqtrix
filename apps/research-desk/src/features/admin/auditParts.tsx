import type { AdminAuditEvent } from '@/api/inqtrixClient'
import { State } from '@/components/ui/state'
import { useLocale } from '@/i18n/LocaleProvider'
import { intlLocale } from '@/lib/time'

/** The moment of an entry, to the second: an audit trail is read in order. */
export function formatAuditTime(seconds: number, locale: string): string {
  return new Date(seconds * 1000).toLocaleString(intlLocale(locale), {
    day: '2-digit',
    month: '2-digit',
    year: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  })
}

/** How an action ended: a dot and a word. Green where it succeeded, yellow
 * where it failed or was denied; the word says which. */
export function AuditOutcome({ outcome }: { outcome: AdminAuditEvent['outcome'] }) {
  const { t } = useLocale()
  return (
    <State data-audit-outcome={outcome} tone={outcome === 'success' ? 'done' : 'attention'}>
      {t.adminAudit.outcomes[outcome]}
    </State>
  )
}

/** Who acted: the stable pseudonym in the font of names, or in words that
 * it was the identity provider or nobody known. */
export function AuditActor({ row }: { row: AdminAuditEvent }) {
  const { t } = useLocale()
  if (row.actor_type === 'provisioning') {
    return <span className="truncate t-list-regular text-muted-foreground">{t.adminAudit.provisioningActor}</span>
  }
  return row.actor_pseudonym ? (
    <span className="truncate t-mono text-muted-foreground" data-audit-actor>{row.actor_pseudonym}</span>
  ) : (
    <span className="truncate t-list-regular text-muted-foreground">{t.adminAudit.anonymous}</span>
  )
}
