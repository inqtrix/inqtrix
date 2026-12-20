import { useId, useState } from 'react'

import { Button } from '@/components/ui/button'
import { Segmented, type SegmentedOption } from '@/components/ui/segmented'
import { Switch } from '@/components/ui/switch'
import type { ModelTierPreference } from '@/features/researchRuns/types'
import { QuotaMeter } from '@/features/quota'
import { useLocale } from '@/i18n/LocaleProvider'
import type { Locale } from '@/i18n/translations'
import { useTheme } from '@/theme/ThemeProvider'

import { SettingsRow, SettingsSection } from '@/components/ui/settings-list'
import type { SettingsContext } from '../settingsSections'

const LANGUAGES: ReadonlyArray<SegmentedOption<Locale>> = [
  { label: 'Deutsch', value: 'de' },
  { label: 'English', value: 'en' },
]

/** Language, the model provider and tiers a person starts on, and the demo. */
export function GeneralSection({ settings }: { settings: SettingsContext }) {
  const { locale, setLocale, t } = useLocale()
  const { agentModelTier, chatModelTier, setAgentModelTier, setChatModelTier } = useTheme()
  const languageId = useId()
  const agentId = useId()
  const assistantId = useId()
  const providerId = useId()
  // Only where the server serves several stacks; one provider leaves nothing to choose.
  const providers = settings.stackDiscoveryStatus === 'available' && settings.stackOptions.length > 1
    ? settings.stackOptions.map((stack) => ({ label: stack, value: stack }))
    : []
  // Two rows, never one: an agent run spans several thinking steps while the
  // assistant answers in one call, so a pick for one must not raise the
  // other's spend.
  const tiers: ReadonlyArray<SegmentedOption<ModelTierPreference>> = [
    { label: t.settings.modelTierServer, value: '' },
    { label: t.settings.modelTierHigh, value: 'high' },
    { label: t.settings.modelTierMid, value: 'mid' },
    { label: t.settings.modelTierFast, value: 'fast' },
  ]

  return (
    <SettingsSection>
      <SettingsRow description={t.settings.languageDescription} descriptionId={languageId} title={t.common.language}>
        <Segmented label={t.common.language} onChange={setLocale} options={LANGUAGES} value={locale} />
      </SettingsRow>
      {providers.length > 0 ? (
        <SettingsRow description={t.settings.modelProviderDescription} descriptionId={providerId} title={t.settings.modelProvider}>
          <Segmented label={t.settings.modelProvider} onChange={settings.onStackChange} options={providers} value={settings.selectedStack} />
        </SettingsRow>
      ) : null}
      <SettingsRow description={t.settings.agentModelTierDescription} descriptionId={agentId} title={t.settings.agentModelTier}>
        <Segmented label={t.settings.agentModelTier} onChange={setAgentModelTier} options={tiers} value={agentModelTier} />
      </SettingsRow>
      <SettingsRow description={t.settings.chatModelTierDescription} descriptionId={assistantId} title={t.settings.chatModelTier}>
        <Segmented label={t.settings.chatModelTier} onChange={setChatModelTier} options={tiers} value={chatModelTier} />
      </SettingsRow>
      <QuotaMeter placement="settings" />
      <DemoRow settings={settings} />
    </SettingsSection>
  )
}

/** The demo replaces the working state of this browser. Turning it on over
 * unsaved work asks first, in the row itself. */
function DemoRow({ settings }: { settings: SettingsContext }) {
  const { t } = useLocale()
  const descriptionId = useId()
  const [asking, setAsking] = useState(false)

  const change = (enabled: boolean) => {
    if (enabled && settings.unsavedWork) setAsking(true)
    else settings.onDemoModeChange(enabled)
  }

  return (
    <SettingsRow description={t.settings.demoModeDescription} descriptionId={descriptionId} title={t.settings.demoMode}>
      {asking ? (
        <div className="flex flex-wrap items-center gap-2 sm:justify-end" data-demo-question role="group">
          <p className="t-meta text-foreground">{t.settings.demoModeQuestion}</p>
          <Button onClick={() => setAsking(false)} size="sm" variant="outline">
            {t.common.cancel}
          </Button>
          <Button
            onClick={() => {
              setAsking(false)
              settings.onDemoModeChange(true)
            }}
            size="sm"
          >
            {t.settings.demoModeConfirm}
          </Button>
        </div>
      ) : (
        <Switch
          aria-describedby={descriptionId}
          aria-label={t.settings.demoMode}
          checked={settings.isDemoMode}
          onCheckedChange={change}
        />
      )}
    </SettingsRow>
  )
}
