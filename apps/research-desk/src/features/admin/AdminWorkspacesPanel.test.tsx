import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { AdminUser, AdminWorkspace, WorkspaceMember } from '@/api/inqtrixClient'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { AdminWorkspacesPanel, MemberDetail, WorkspaceMembers } from './AdminWorkspacesPanel'
import type { AdminWorkspacesState } from './useAdminWorkspaces'

function render(node: ReactNode): string {
  return renderToStaticMarkup(<LocaleProvider initialLocale="de">{node}</LocaleProvider>)
}

const workspace = (id: string, name: string, count: number): AdminWorkspace => ({
  created_by_user_id: 'usr_1',
  member_count: count,
  name,
  workspace_id: id,
})

const member = (id: string, name: string | null, role: WorkspaceMember['role']): WorkspaceMember => ({
  display_name: name,
  email: `${id}@example.com`,
  role,
  user_id: id,
})

const admin = (state: Partial<AdminWorkspacesState>) => ({
  addMember: async () => undefined,
  createWorkspace: async () => undefined,
  deleteWorkspace: async () => undefined,
  loadMembers: async () => undefined,
  reload: async () => undefined,
  removeMember: async () => undefined,
  renameWorkspace: async () => undefined,
  setMemberRole: async () => undefined,
  state: {
    available: true,
    demo: true,
    error: null,
    members: {},
    mutationError: null,
    status: 'ready',
    workspaces: [],
    ...state,
  },
}) as unknown as Parameters<typeof AdminWorkspacesPanel>[0]['admin']

const panel = (state: Partial<AdminWorkspacesState>) => render(
  <AdminWorkspacesPanel admin={admin(state)} sessionUserId={null} users={[]} />,
)

describe('the list of workspaces', () => {
  it('shows one workspace per row: its name and how many people work in it', () => {
    const markup = panel({ workspaces: [workspace('ws_1', 'Recht', 2), workspace('ws_2', 'Vertrieb', 14)] })
    // The app's list with a head row, not a rail and a pane of its own.
    expect(markup).toContain('data-list="true"')
    expect(markup).not.toContain('<table')
    const columns = [...markup.matchAll(/role="columnheader"[^>]*>([^<]+)</g)].map((match) => match[1])
    expect(columns).toEqual(['Arbeitsbereich', 'Mitglieder'])
    const counts = [...markup.matchAll(/data-workspace-count="true"[^>]*>([^<]+)</g)].map((match) => match[1])
    expect(counts).toEqual(['2', '14'])
    expect(markup.slice(markup.indexOf('data-workspace="ws_2"'))).toMatch(/data-list-title="true"[^>]*>Vertrieb</)
    // A workspace opens in a sheet, not in place: its row carries no sign
    // of opening, and closed nothing of a workspace is in reach.
    expect(markup).not.toContain('data-list-chevron')
    expect(markup).not.toContain('aria-expanded')
    expect(markup).not.toContain('role="combobox"')
    expect(markup).not.toContain('role="searchbox"')
    expect(markup).toContain('Arbeitsbereich anlegen')
  })

  it('says so where there are no workspaces, and draws no list', () => {
    const markup = panel({})
    expect(markup).toContain('Noch keine Arbeitsbereiche.')
    expect(markup).not.toContain('data-list="true"')
  })

  it('says that loading failed instead of claiming there are no workspaces', () => {
    const markup = panel({ error: 'boom', status: 'error' })
    expect(markup).toMatch(/role="alert"[^>]*>.*Die Arbeitsbereiche konnten nicht geladen werden\./s)
    expect(markup).not.toContain('Noch keine Arbeitsbereiche.')
    // The server's own words are not shown.
    expect(markup).not.toContain('boom')
  })

  it('shows that it loads while the first answer is on its way', () => {
    const markup = panel({ status: 'loading' })
    expect(markup).toContain('aria-busy="true"')
    expect(markup).not.toContain('Noch keine Arbeitsbereiche.')
    // A later refresh keeps the rows it has.
    const refreshing = panel({ status: 'loading', workspaces: [workspace('ws_1', 'Recht', 2)] })
    expect(refreshing).not.toContain('aria-busy="true"')
    expect(refreshing).toContain('data-workspace="ws_1"')
  })

  it('says in words what went wrong with a change', () => {
    const rows = [workspace('ws_1', 'Recht', 2)]
    expect(panel({ mutationError: 'last_owner', workspaces: rows }))
      .toMatch(/role="alert"[^>]*>.*Der letzte Eigentümer kann nicht entfernt oder herabgestuft werden\./s)
    expect(panel({ mutationError: 'HTTP 500', workspaces: rows }))
      .toMatch(/role="alert"[^>]*>.*Die Änderung ist fehlgeschlagen\./s)
    expect(panel({ workspaces: rows })).not.toContain('role="alert"')
  })

  it('offers nothing to someone who does not administer', () => {
    const markup = panel({ available: false })
    expect(markup).toContain('Nur Administratoren dieser Installation können Arbeitsbereiche verwalten.')
    expect(markup).not.toContain('Arbeitsbereich anlegen')
  })
})

describe('the members of a workspace', () => {
  const nothing = () => undefined
  const members = (rows: WorkspaceMember[] | undefined, sessionUserId: string | null = null, users: AdminUser[] = []) => render(
    <WorkspaceMembers
      members={rows}
      name="Recht"
      onAdd={nothing}
      onRemove={nothing}
      onSetRole={nothing}
      sessionUserId={sessionUserId}
      users={users}
    />,
  )

  it('lists them by name, each with its role, and marks the own account', () => {
    const markup = members([member('usr_2', 'Zoe', 'viewer'), member('usr_1', 'Anna', 'owner'), member('usr_3', null, 'editor')], 'usr_1')
    expect(markup).toContain('aria-label="Mitglieder von „Recht“"')
    const columns = [...markup.matchAll(/role="columnheader"[^>]*>([^<]+)</g)].map((match) => match[1])
    expect(columns).toEqual(['Mitglied', 'Rolle'])
    // Without a name the address stands in.
    const ids = [...markup.matchAll(/data-member="([^"]+)"/g)].map((match) => match[1])
    expect(ids).toEqual(['usr_1', 'usr_3', 'usr_2'])
    const roles = [...markup.matchAll(/data-member-role="true"[^>]*>([^<]+)</g)].map((match) => match[1])
    expect(roles).toEqual(['Eigentümer', 'Bearbeiter', 'Betrachter'])
    expect(markup.match(/data-member-self="true"/g)).toHaveLength(1)
    expect(markup.slice(markup.indexOf('data-member="usr_1"'), markup.indexOf('data-member="usr_3"'))).toContain('data-member-self="true"')
    // A member's row opens in place: closed, it holds nothing to mis-click.
    expect(markup.match(/data-list-name="true"[^>]*aria-expanded="false"/g)).toHaveLength(3)
    expect(markup.match(/data-list-chevron="true"/g)).toHaveLength(3)
    expect(markup).not.toContain('data-list-expansion')
    // The one picker is the role of the person to add, beside the search.
    expect(markup.match(/role="combobox"/g)).toHaveLength(1)
    expect(markup).toContain('aria-label="Rolle der neuen Person"')
    expect(markup).toContain('role="searchbox"')
  })

  it('shows that the members load, and says so where there are none', () => {
    const loading = members(undefined)
    expect(loading).toContain('aria-busy="true"')
    expect(loading).not.toContain('Noch keine Mitglieder.')
    const none = members([])
    expect(none).toContain('Noch keine Mitglieder.')
    expect(none).not.toContain('aria-busy="true"')
    expect(none).not.toContain('data-workspace-members="true"')
  })
})

describe('what the open row of a member shows', () => {
  const detail = (lastOwner: boolean) => render(
    <MemberDetail
      lastOwner={lastOwner}
      member={member('usr_1', 'Anna', 'owner')}
      onRemove={() => undefined}
      onSetRole={() => undefined}
    />,
  )

  it('names its role picker after the member it changes, and offers the way out', () => {
    const markup = detail(false)
    expect(markup).toContain('aria-label="Rolle: Anna"')
    expect(markup).toContain('Entfernen')
    expect(markup).not.toContain(' disabled=""')
    expect(markup).not.toContain('data-member-locked')
  })

  it('locks both for the last owner and says why in words', () => {
    const markup = detail(true)
    // The picker and the button, both out of reach.
    const picker = markup.match(/<button[^>]*role="combobox"[^>]*>/)?.[0] ?? ''
    expect(picker).toContain(' disabled=""')
    const button = markup.match(/<button(?:(?!<button)[^>])*>(?:(?!<\/button>).)*Entfernen/s)?.[0] ?? ''
    expect(button).toContain(' disabled=""')
    expect(markup).toMatch(/data-member-locked="true"[^>]*>Der letzte Eigentümer kann nicht entfernt oder herabgestuft werden\./)
  })
})
