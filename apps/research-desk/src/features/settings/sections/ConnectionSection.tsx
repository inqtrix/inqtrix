import { isCookieSessionMode } from '@/features/auth/authMode'
import { useLocale } from '@/i18n/LocaleProvider'

import { State } from '@/components/ui/state'
import { SettingsFact, SettingsRow, SettingsSection, States } from '@/components/ui/settings-list'
import type { SettingsContext } from '../settingsSections'

/** The server this browser talks to: its state, its providers and the
 * models of a research. The model provider is chosen under General. */
export function ConnectionSection({ settings }: { settings: SettingsContext }) {
  const { t } = useLocale()
  const { apiError, apiHealth, authMode, stackModels } = settings
  const baseUrl = import.meta.env.VITE_INQTRIX_API_BASE_URL || t.settings.sameOriginApi
  // The models of the chosen stack come from its one source, `GET /v1/stacks`;
  // the report profile and the tier of a research from /health.
  const models = [
    { label: t.settings.classifyModel, value: stackModels?.classify_model },
    { label: t.settings.evaluateModel, value: stackModels?.evaluate_model },
    { label: t.settings.searchModel, value: stackModels?.search_model },
    { label: t.settings.reasoningModel, value: stackModels?.reasoning_model },
    { label: t.settings.reportProfile, value: apiHealth?.report_profile },
    { label: t.settings.modelTier, value: apiHealth?.model_tier },
  ].filter((row) => Boolean(row.value))

  return (
    <div className="flex flex-col gap-6">
      <SettingsSection>
        <SettingsRow description={apiError ?? t.settings.apiStatusDescription} title={t.settings.apiConnection}>
          <States>
            <State data-connection-state="server" tone={!apiHealth ? undefined : apiHealth.status === 'ok' ? 'done' : 'attention'}>
              {apiHealth?.status ?? t.settings.notConnected}
            </State>
            {apiHealth?.auth_required ? (
              <State data-connection-state="auth" tone={isCookieSessionMode(authMode) ? undefined : 'attention'}>
                {authMode === 'apikey'
                  ? t.settings.authRequired
                  : isCookieSessionMode(authMode)
                    ? t.settings.sessionAuthEnabled
                    : t.settings.authenticationRequired}
              </State>
            ) : null}
            {apiHealth?.testing_mode ? <State data-connection-state="testing" tone="attention">{t.settings.testingMode}</State> : null}
          </States>
        </SettingsRow>
        <SettingsFact label={t.settings.baseUrl}>{baseUrl}</SettingsFact>
        {apiHealth ? (
          <>
            <SettingsFact label={t.settings.llmProvider}>{apiHealth.llm.provider}</SettingsFact>
            <SettingsFact label={t.settings.searchProvider}>{apiHealth.search.provider}</SettingsFact>
          </>
        ) : null}
      </SettingsSection>
      {models.length > 0 ? (
        <SettingsSection description={t.settings.activeModelsDescription} title={t.settings.activeModels}>
          {models.map((row) => <SettingsFact key={row.label} label={row.label}>{row.value}</SettingsFact>)}
        </SettingsSection>
      ) : null}
    </div>
  )
}
