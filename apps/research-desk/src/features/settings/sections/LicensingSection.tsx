import { BookOpen, ExternalLink, Github, Scale, type LucideIcon } from '@/components/icons'
import { Button } from '@/components/ui/button'
import type { InqtrixHealth } from '@/features/researchRuns/types'
import { useLocale } from '@/i18n/LocaleProvider'

import { SettingsRow, SettingsRowBlock, SettingsSection, States } from '@/components/ui/settings-list'
import type { SettingsContext } from '../settingsSections'

/** The licence, the version and where the source, the documentation and the
 * licence text are. */
export function LicensingSection({ settings }: { settings: SettingsContext }) {
  const { t } = useLocale()
  const legal = settings.apiHealth?.legal
  return (
    <LicensingPanel
      // The server's build once it answers; the app's own build without one.
      appVersion={settings.apiHealth?.version ?? __APP_VERSION__}
      legal={legal}
      projectSourceUrl={legal?.source_url ?? t.authLock.repositoryUrl}
    />
  )
}

export function LicensingPanel({
  appVersion,
  legal,
  projectSourceUrl,
}: {
  appVersion: string
  legal: InqtrixHealth['legal'] | undefined
  projectSourceUrl: string
}) {
  const { t } = useLocale()

  return (
    <div className="flex flex-col gap-6">
      <SettingsSection>
        <SettingsRow title={legal?.project ?? t.appName}>
          <States>
            <span className="t-list-regular text-foreground" data-license>{legal?.license ?? t.authLock.licenseLabel}</span>
            <span className="t-mono text-muted-foreground" data-app-version>{`v${appVersion}`}</span>
          </States>
        </SettingsRow>
        <SettingsRowBlock description={t.settings.legalResourcesDescription} title={t.settings.legalResources}>
          <div className="flex flex-wrap gap-2">
            <ResourceLink href={projectSourceUrl} icon={Github} label={t.authLock.repositoryLabel} />
            <ResourceLink href={t.authLock.documentationUrl} icon={BookOpen} label={t.authLock.documentationLabel} />
            <ResourceLink href={t.authLock.licenseUrl} icon={Scale} label={t.authLock.licenseLabel} />
          </div>
        </SettingsRowBlock>
      </SettingsSection>
      <SettingsSection title={t.authLock.noticeTitle}>
        <ul className="list-disc space-y-1.5 py-3 pl-4 t-meta text-muted-foreground marker:text-muted-foreground/60">
          {t.authLock.notices.map((notice) => <li key={notice}>{notice}</li>)}
        </ul>
      </SettingsSection>
    </div>
  )
}

function ResourceLink({ href, icon: Icon, label }: { href: string; icon: LucideIcon; label: string }) {
  return (
    <Button asChild size="sm" variant="outline">
      <a href={href} rel="noreferrer" target="_blank">
        <Icon />
        {label}
        <ExternalLink className="text-muted-foreground" />
      </a>
    </Button>
  )
}
