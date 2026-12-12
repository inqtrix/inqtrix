import { useState, type FormEvent } from 'react'

import { changePassword, hasHttpStatus } from '@/api/inqtrixClient'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { isCookieSessionMode } from '@/features/auth/authMode'
import { isPasswordAcceptable } from '@/features/auth/passwordPolicy'
import { useLocale } from '@/i18n/LocaleProvider'

import { State } from '@/components/ui/state'
import { SettingsRow, SettingsSection } from '@/components/ui/settings-list'
import type { SettingsContext } from '../settingsSections'
import { fill } from '@/i18n/fill'

/** How the person is signed in: the session and its sign-out, or the token a
 * protected server asks for. */
export function SecuritySection({ settings }: { settings: SettingsContext }) {
  const { t } = useLocale()
  const { apiHealth, apiKey, authMode, authSession, logoutError } = settings

  // A cookie session shows who is signed in and the way out, not the token
  // field: the cookie carries the sign-in there, a token would do nothing.
  if (isCookieSessionMode(authMode)) {
    const signedIn = authSession?.status === 'authenticated'
    return (
      <div className="flex flex-col gap-6">
        <SettingsSection>
          <SettingsRow
            description={
              signedIn
                ? authSession?.user?.email ?? t.settings.ssoSignedInDescription
                : t.settings.ssoSignedOutDescription
            }
            title={
              signedIn
                ? fill(t.settings.ssoSignedInAs, { name: authSession?.user?.displayName ?? authSession?.user?.email ?? '?' })
                : t.settings.ssoTitle
            }
          >
            {signedIn ? (
              <Button onClick={settings.onSsoLogout} variant="outline">
                {t.settings.ssoLogout}
              </Button>
            ) : (
              <Button onClick={settings.onSsoLogin}>{t.settings.ssoLogin}</Button>
            )}
          </SettingsRow>
          {logoutError ? (
            <p className="py-3 t-meta text-destructive" role="alert">
              {t.settings.ssoLogoutFailed}: {logoutError}
            </p>
          ) : null}
        </SettingsSection>
        {/* Only a local account has a password that is kept here; with single
            sign-on it lives at the identity provider. */}
        {authMode === 'local' && signedIn ? <ChangePassword /> : null}
      </div>
    )
  }

  return (
    <SettingsSection>
      {apiHealth?.auth_required || apiKey ? (
        <SettingsRow description={t.settings.runtimeTokenDescription} title={t.settings.apiToken}>
          <Input
            aria-label={t.settings.apiToken}
            autoComplete="off"
            className="sm:w-72"
            onChange={(event) => settings.onApiKeyChange(event.target.value)}
            placeholder={t.settings.apiTokenPlaceholder}
            type="password"
            value={apiKey}
          />
        </SettingsRow>
      ) : (
        <SettingsRow description={t.settings.noBearerRequiredDescription} title={t.settings.noBearerRequired}>
          <State data-security-token="none">{t.settings.notConnected}</State>
        </SettingsRow>
      )}
    </SettingsSection>
  )
}

function ChangePassword() {
  const { t } = useLocale()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [status, setStatus] = useState<'idle' | 'saving' | 'done'>('idle')
  const [error, setError] = useState<string | null>(null)

  const canSubmit =
    current.length > 0
    && isPasswordAcceptable(next)
    && next === confirm
    && status !== 'saving'

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setError(null)
    if (next !== confirm) {
      setError(t.changePassword.mismatch)
      return
    }
    setStatus('saving')
    try {
      await changePassword({ currentPassword: current, newPassword: next })
      setStatus('done')
      setCurrent('')
      setNext('')
      setConfirm('')
    } catch (caught) {
      setError(hasHttpStatus(caught, 401) ? t.changePassword.wrongCurrent : t.changePassword.failed)
      setStatus('idle')
    }
  }

  return (
    <SettingsSection description={t.changePassword.description} title={t.changePassword.title}>
      <form className="flex flex-col gap-3 py-3" onSubmit={handleSubmit}>
        <PasswordField
          autoComplete="current-password"
          id="cp-current"
          label={t.changePassword.current}
          onChange={(value) => {
            setCurrent(value)
            setStatus('idle')
          }}
          value={current}
        />
        <PasswordField
          autoComplete="new-password"
          id="cp-next"
          label={t.changePassword.next}
          onChange={setNext}
          value={next}
        />
        <PasswordField
          autoComplete="new-password"
          id="cp-confirm"
          label={t.changePassword.confirm}
          onChange={setConfirm}
          value={confirm}
        />
        {error ? (
          <p className="t-meta text-destructive" role="alert">
            {error}
          </p>
        ) : null}
        {status === 'done' ? (
          <p className="t-meta text-success" role="status">
            {t.changePassword.success}
          </p>
        ) : null}
        <div>
          <Button disabled={!canSubmit} type="submit">
            {status === 'saving' ? t.changePassword.submitting : t.changePassword.submit}
          </Button>
        </div>
      </form>
    </SettingsSection>
  )
}

function PasswordField({
  autoComplete,
  id,
  label,
  onChange,
  value,
}: {
  autoComplete: string
  id: string
  label: string
  onChange: (value: string) => void
  value: string
}) {
  return (
    <div>
      <label className="mb-1 block t-label text-foreground" htmlFor={id}>
        {label}
      </label>
      <Input
        autoComplete={autoComplete}
        className="sm:max-w-sm"
        id={id}
        onChange={(event) => onChange(event.target.value)}
        type="password"
        value={value}
      />
    </div>
  )
}
