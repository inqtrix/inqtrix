import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it, vi } from 'vitest'

import type { AdminErasurePreview, AdminUser } from '@/api/inqtrixClient'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { translations } from '@/i18n/translations'
import type { AccountErasureProgress } from './accountErasure'
import { ErasePreviewSummary, ErasureStatus, UserDetail, UserStatus, UsersPanel, enableWarningCopy } from './UsersPanel'

// Follows erasures through browser events, which this DOM-less lane has not.
vi.mock('./useAccountErasures', () => ({
  useAccountErasures: () => ({
    observationStopped: false,
    progress: {},
    retry: async () => undefined,
  }),
}))

function render(node: ReactNode): string {
  return renderToStaticMarkup(<LocaleProvider initialLocale="de">{node}</LocaleProvider>)
}

const running: AccountErasureProgress = {
  completed: 2,
  error: null,
  operationId: 'del_1',
  phase: 'aggregates_removed',
  state: 'running',
  total: 5,
}

describe('an account being erased shows how far it got', () => {
  it('names the step and the count while it runs', () => {
    const markup = render(<ErasureStatus onRetry={() => undefined} progress={running} />)

    expect(markup).toContain('Wird gelöscht')
    expect(markup).toContain('Inhalte entfernt (2/5)')
  })

  it('names the reason and offers to try again when it failed', () => {
    const markup = render(
      <ErasureStatus
        onRetry={() => undefined}
        progress={{ ...running, error: 'Der Dienst ist nicht erreichbar.', phase: null, state: 'failed' }}
      />,
    )

    expect(markup).toContain('Löschen fehlgeschlagen')
    expect(markup).toContain('Der Dienst ist nicht erreichbar.')
    expect(markup).toContain('Erneut versuchen')
  })

  it('offers to erase the account again when its erasure is not readable here', () => {
    // Never started, or held by another administrator: erasing the account
    // again resumes it or says who holds it. Without the button the row
    // stayed "being erased" for good.
    const markup = render(
      <ErasureStatus
        onRetry={() => undefined}
        progress={{ ...running, completed: 0, phase: null, state: 'unknown', total: 0 }}
      />,
    )

    expect(markup).toContain('Wird gelöscht')
    expect(markup).not.toContain('(0/0)')
    expect(markup).toContain('Erneut versuchen')
    expect(markup).not.toContain('Löschen fehlgeschlagen')
  })
})

describe('the confirmation names what goes with the account and what stays', () => {
  const preview: AdminErasurePreview = {
    blockers: [],
    cleared_rows: 1,
    delegated_rows: 0,
    deleted_rows: 3,
    foreign_rows: 0,
    lines: [],
    reassigned_rows: 0,
    user_id: 'user-1',
  }

  it('names the content deleted outside the database and the edits that stay', () => {
    const markup = render(
      <ErasePreviewSummary preview={{ ...preview, delegated_rows: 4, reassigned_rows: 2 }} />,
    )

    expect(markup).toContain('Dazu werden 4 Elemente samt ihren Daten außerhalb der Datenbank gelöscht')
    expect(markup).toContain('2 Bearbeitungen in Dokumenten anderer Personen bleiben erhalten')
    expect(markup).toContain('im Hintergrund')
  })

  it('leaves out the lines that would count nothing', () => {
    const markup = render(<ErasePreviewSummary preview={preview} />)

    expect(markup).not.toContain('data-testid="erase-delegated"')
    expect(markup).not.toContain('data-testid="erase-reassigned"')
  })
})

function listed(partial: Partial<AdminUser>): AdminUser {
  return {
    disabled: false,
    display_name: 'Ada',
    email: 'ada@example.com',
    erasure_operation_id: null,
    id: 'user-1',
    instance_role: 'user',
    last_login_at: null,
    ...partial,
  }
}

describe('the state of an account the identity system manages', () => {
  it('names a tombstone and an erasure that waits for somebody to start it', () => {
    const markup = render(
      <UserStatus user={listed({ deprovisioned: true, disabled: true, erasure_pending: true })} />,
    )

    expect(markup).toContain('Vom IdP gelöscht')
    expect(markup).toContain('Löschung ausstehend')
    expect(markup).not.toContain('Deaktiviert')
  })

  it('says in visible text how a pending erasure starts', () => {
    // A tooltip on a badge reaches neither the keyboard nor a touch screen.
    const hint = translations.de.adminUsers.erasurePendingHint
    const markup = render(
      <UserStatus user={listed({ deprovisioned: true, disabled: true, erasure_pending: true })} />,
    )

    expect(markup).toContain(`>${hint}<`)
    expect(markup).not.toContain('title=')
  })

  it('says who disabled an account', () => {
    expect(render(<UserStatus user={listed({ disabled: true, disabled_source: 'provisioning' })} />)).toContain(
      'durch den Identitätsanbieter',
    )
    expect(render(<UserStatus user={listed({ disabled: true, disabled_source: 'admin' })} />)).not.toContain(
      'durch den Identitätsanbieter',
    )
  })

  it('names the role a tombstone comes back with before it is enabled', () => {
    const copy = enableWarningCopy(
      listed({ deprovisioned: true, disabled: true, instance_role: 'admin' }),
      translations.de,
    )

    expect(copy?.title).toBe('Kennung möglicherweise neu vergeben')
    expect(copy?.description).toContain('„Administrator“')
  })

  it('says that the role stays when the identity provider binds the account again', () => {
    // The role is not held only until the next binding: provisioning never
    // changes a role, so whoever holds the identifier keeps it.
    const tombstone = listed({ deprovisioned: true, disabled: true, instance_role: 'admin' })
    const de = enableWarningCopy(tombstone, translations.de)?.description
    const en = enableWarningCopy(tombstone, translations.en)?.description

    expect(de).toContain('mit seinen Daten und der Rolle „Administrator“ zurück')
    expect(de).toContain('wer die Kennung jetzt trägt, meldet sich damit an.')
    expect(de).toContain('Die Rolle bleibt, auch wenn der Identitätsanbieter das Konto wieder bindet.')
    expect(de).not.toContain('bis der Identitätsanbieter')
    expect(en).toContain('The role stays, even when the identity provider binds the account again.')
    expect(en).not.toContain('until the identity provider')
  })

  it('warns that the next sync may lock an account again, and stays quiet otherwise', () => {
    expect(
      enableWarningCopy(listed({ disabled: true, disabled_source: 'provisioning' }), translations.de)?.description,
    ).toContain('nächste Abgleich')
    expect(enableWarningCopy(listed({ disabled: true, disabled_source: 'admin' }), translations.de)).toBeNull()
  })
})

describe('the list of accounts', () => {
  const admin = (users: AdminUser[]) => ({
    createUser: async () => undefined,
    reload: async () => undefined,
    resetPassword: async () => undefined,
    setDisabled: async () => undefined,
    setRole: async () => undefined,
    state: { available: true, demo: true, mutationError: null, status: 'ready', users },
  }) as unknown as Parameters<typeof UsersPanel>[0]['admin']

  it('shows one account per row: who, in which role, last signed in, in which state', () => {
    const markup = render(
      <UsersPanel
        admin={admin([listed({}), listed({ disabled: true, display_name: 'Ben', email: 'ben@example.com', id: 'usr_2', instance_role: 'admin' })])}
        mode="local"
        sessionUserId="usr_2"
      />,
    )
    // The app's list with a head row, not a table of its own.
    expect(markup).toContain('data-list="true"')
    expect(markup).not.toContain('<table')
    const columns = [...markup.matchAll(/role="columnheader"[^>]*>([^<]+)</g)].map((match) => match[1])
    expect(columns).toEqual(['Benutzer', 'Rolle', 'Letzte Anmeldung', 'Status'])
    // The state is a word, the role too.
    const ben = markup.slice(markup.indexOf('data-user="usr_2"'))
    expect(ben).toMatch(/data-list-name="true"[^>]*>.*Ben/s)
    expect(ben).toContain('data-user-self="true"')
    expect(ben).toContain('Administrator')
    expect(ben).toContain('data-user-state="disabled"')
    // A row opens in place: its name says that it is closed, and its end
    // carries the sign. Closed, it holds nothing to mis-click.
    expect(markup.match(/aria-expanded="false"/g)).toHaveLength(2)
    expect(markup.match(/data-list-chevron="true"/g)).toHaveLength(2)
    expect(markup).not.toContain('data-list-expansion')
    expect(markup).not.toContain('role="combobox"')
    expect(markup).not.toContain('role="switch"')
  })

  it('says so where there are no accounts, and draws no list', () => {
    const markup = render(<UsersPanel admin={admin([])} mode="local" sessionUserId={null} />)
    expect(markup).toContain('Noch keine Benutzer.')
    expect(markup).not.toContain('data-list="true"')
  })

  it('offers a new account only where the installation keeps the passwords itself', () => {
    const live = { ...admin([listed({})]), state: { available: true, demo: false, mutationError: null, status: 'ready', users: [listed({})] } } as unknown as Parameters<typeof UsersPanel>[0]['admin']
    expect(render(<UsersPanel admin={live} mode="local" sessionUserId={null} />)).toContain('Benutzer anlegen')
    expect(render(<UsersPanel admin={live} mode="oidc" sessionUserId={null} />)).not.toContain('Benutzer anlegen')
  })
})

describe('what the open row of an account shows', () => {
  const detail = (overrides: Partial<Parameters<typeof UserDetail>[0]> = {}) => render(
    <UserDetail
      erasing={false}
      lastLogin="Nie angemeldet"
      onErase={() => undefined}
      onResetPassword={() => undefined}
      onRetryErasure={() => undefined}
      onSetActive={() => undefined}
      onSetRole={() => undefined}
      progress={undefined}
      reasonAgainstDemoting={undefined}
      reasonAgainstDisabling={undefined}
      self={false}
      user={listed({})}
      {...overrides}
    />,
  )
  /** The button with these words, as the markup carries it. */
  const button = (markup: string, words: string) => new RegExp(`<button[^>]*>(?:(?!</button>).)*${words}`, 's').exec(markup)?.[0] ?? ''

  it('names its role picker after the account it changes', () => {
    // Without a name, a screen reader only announced the current value.
    expect(detail()).toMatch(/<button[^>]*role="combobox"[^>]*aria-label="Rolle: Ada"|<button[^>]*aria-label="Rolle: Ada"[^>]*role="combobox"/)
  })

  it('says in words why a role or a state cannot change, once where the reason is the same', () => {
    const t = translations.de.adminUsers
    const locked = detail({
      reasonAgainstDemoting: t.lockedLastAdmin,
      reasonAgainstDisabling: t.lockedLastAdmin,
      user: listed({ instance_role: 'admin' }),
    })
    expect(locked.match(/data-user-locked/g)).toHaveLength(1)
    expect(locked).toMatch(/data-user-locked="true"[^>]*>[^<]*letzte aktive Administrator/)
    expect(locked).toMatch(/role="combobox"[^>]* disabled=""| disabled=""[^>]*role="combobox"/)
    expect(locked).toMatch(/role="switch"[^>]* disabled=""| disabled=""[^>]*role="switch"/)
    expect(locked).not.toContain('title=')
    // A plain user can be changed: no reason shows, nothing is off.
    const free = detail()
    expect(free).not.toContain('data-user-locked')
    expect(free).not.toMatch(/role="combobox"[^>]* disabled=""| disabled=""[^>]*role="combobox"/)
  })

  it('offers a new password only where the installation keeps it, and never to erase the own account', () => {
    expect(button(detail(), 'Passwort zurücksetzen')).not.toBe('')
    expect(button(detail({ onResetPassword: undefined }), 'Passwort zurücksetzen')).toBe('')
    expect(button(detail(), 'Konto löschen')).not.toContain('disabled=""')
    expect(button(detail({ self: true }), 'Konto löschen')).toContain('disabled=""')
  })

  it('shows the erasure alone for an account that is being erased: how far it got, the way to try again, nothing to set', () => {
    const markup = detail({ erasing: true, progress: { completed: 0, error: 'Der Dienst ist nicht erreichbar.', operationId: 'del_1', phase: null, state: 'failed', total: 0 } })
    expect(markup).toContain('Löschen fehlgeschlagen')
    expect(markup).toContain('Der Dienst ist nicht erreichbar.')
    expect(markup).toContain('Erneut versuchen')
    expect(markup).not.toContain('role="switch"')
    expect(markup).not.toContain('role="combobox"')
    expect(button(markup, 'Konto löschen')).toBe('')
  })

  it('repeats the last sign-in for the places whose rows have no room for it', () => {
    expect(detail({ lastLogin: '21.12.2025' })).toMatch(/data-until="wide"[^>]*>(?:(?!<\/span><\/span>).)*Letzte Anmeldung(?:(?!<\/span><\/span>).)*21\.12\.2025/s)
  })

  it('says how an erasure that waits is started, and who locked an account', () => {
    const t = translations.de.adminUsers
    expect(detail({ user: listed({ deprovisioned: true, disabled: true, erasure_pending: true }) })).toContain(`>${t.erasurePendingHint}<`)
    expect(detail({ user: listed({ disabled: true, disabled_source: 'provisioning' }) })).toContain('durch den Identitätsanbieter')
    expect(detail({ user: listed({ disabled: true, disabled_source: 'admin' }) })).not.toContain('durch den Identitätsanbieter')
  })
})
