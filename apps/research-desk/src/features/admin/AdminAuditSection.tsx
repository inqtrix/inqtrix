import { useState } from 'react'

import type { AdminAuditFilters } from '@/api/inqtrixClient'
import { Button } from '@/components/ui/button'
import { Segmented } from '@/components/ui/segmented'
import { useLocale } from '@/i18n/LocaleProvider'
import { CapacityPanel } from './CapacityPanel'
import type { useAdminSystemRuntime } from './useAdminSystemRuntime'
import { AuditPanel } from './AuditPanel'
import { useAdminAudit } from './useAdminAudit'

/**
 * Self-contained admin-audit section: owns the filter state and the
 * cursor-paginated hook so SettingsWorkspace only mounts it (the panel
 * switch stays hook-free per section).
 */
export function AdminAuditSection({
  demo,
  enabled,
  runtime,
}: {
  demo: boolean
  enabled: boolean
  runtime: ReturnType<typeof useAdminSystemRuntime>
}) {
  const { t } = useLocale()
  const labels = t.adminSystem.capacity
  const [view, setView] = useState<'audit' | 'operations'>('audit')
  const [filters, setFilters] = useState<AdminAuditFilters>({ limit: 50 })
  const audit = useAdminAudit({ demo, enabled, filters })
  return (
    <div className="flex min-w-0 flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <Segmented
          label={t.adminSystem.auditNavLabel}
          onChange={setView}
          options={[{ value: 'audit', label: labels.actions }, { value: 'operations', label: labels.operations }]}
          value={view}
        />
        {view === 'operations' && !demo ? (
          <Button disabled={runtime.state.status === 'loading'} onClick={() => void runtime.reload()} size="sm" type="button" variant="ghost">
            {t.adminSystem.runBindingsReload}
          </Button>
        ) : null}
      </div>
      {view === 'operations' ? (
        <CapacityPanel events={runtime.state.runtime?.capacity_events} loading={runtime.state.status === 'loading'} />
      ) : (
        <AuditPanel
          audit={audit}
          demo={demo}
          filters={filters}
          onFiltersChange={setFilters}
          traceUiConfigured={runtime.state.runtime?.observability?.ui_link_configured ?? false}
        />
      )}
    </div>
  )
}
