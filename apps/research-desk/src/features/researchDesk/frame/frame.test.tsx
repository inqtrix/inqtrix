import type { CSSProperties, ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { Database, Library } from '@/components/icons'
import { TooltipProvider } from '@/components/ui/tooltip'
import type { AuthMode } from '@/features/auth/authMode'
import type { AuthSessionState } from '@/features/auth/useAuthSession'
import type { ResourceActivity } from '@/features/fileLibrary/resourcesModel'
import type { ProjectConnection } from '@/features/project/types'
import { DEMO_OWNER } from '@/features/sharing/demoShares'
import { translations } from '@/i18n/translations'
import { fromWidth } from '@/styles/breakpoints'
import type { ThemeMode } from '@/theme/ThemeProvider'
import { FRAME_VIEWS, type AppView } from '../types'
import { AccountMenu, type AccountMenuProps } from './AccountMenu'
import { SyncErrorBand } from './ActionErrorBand'
import { AppFrame, type FrameList } from './AppFrame'
import { ModeSwitch } from './ModeSwitch'

const t = translations.de

const mockTheme = vi.hoisted(() => ({ value: 'light' as ThemeMode }))
// The window has room for sidebar and view side by side unless a test
// narrows it; the pointer can rest on things.
const mockWindow = vi.hoisted(() => ({ roomBeside: true }))

vi.mock('../hooks/useMediaQuery', () => ({
  useMediaQuery: (query: string) => (query === fromWidth('beside') ? mockWindow.roomBeside : true),
}))

vi.mock('@/i18n/LocaleProvider', () => ({
  useLocale: () => ({ locale: 'de', setLocale: () => undefined, t: translations.de }),
}))

vi.mock('@/theme/ThemeProvider', () => ({
  useTheme: () => ({ setTheme: () => undefined, theme: mockTheme.value }),
}))

// The menu body renders into a portal only while open; inline it, marked, so
// the static markup shows what the menu offers and in which order.
vi.mock('@/components/ui/dropdown-menu', () => {
  const Passthrough = ({ children }: { children?: ReactNode }) => <>{children}</>
  return {
    DropdownMenu: Passthrough,
    DropdownMenuContent: ({ children }: { children?: ReactNode }) => <div data-menu-content>{children}</div>,
    DropdownMenuItem: ({ children, ...props }: { 'aria-current'?: 'page'; 'aria-label'?: string; children?: ReactNode }) => (
      <span aria-current={props['aria-current']} aria-label={props['aria-label']} data-menu-item>{children}</span>
    ),
    DropdownMenuLabel: ({ children }: { children?: ReactNode }) => <span data-menu-label>{children}</span>,
    DropdownMenuRadioGroup: ({ children, style }: { children?: ReactNode; style?: CSSProperties }) => (
      <span data-menu-switch style={style}>{children}</span>
    ),
    DropdownMenuSegmentItem: ({ children, value, ...props }: { 'aria-label'?: string; children?: ReactNode; value: string }) => (
      <span aria-label={props['aria-label']} data-menu-choice={value}>{children}</span>
    ),
    DropdownMenuSeparator: () => <hr data-menu-separator />,
    DropdownMenuTrigger: Passthrough,
  }
})

afterEach(() => {
  vi.unstubAllGlobals()
  mockTheme.value = 'light'
  mockWindow.roomBeside = true
})

const local: ProjectConnection = { kind: 'local', writable: true }
const unknownSession: AuthSessionState = { projectNamespace: null, status: 'unknown', user: null }
const anonymous: AuthSessionState = { projectNamespace: null, status: 'anonymous', user: null }

function accountProps(overrides: Partial<AccountMenuProps> = {}): AccountMenuProps {
  return {
    authMode: 'none' as AuthMode,
    canPersistProject: false,
    dirty: false,
    importPending: false,
    isDemo: false,
    isProjectActionPending: false,
    onExportProject: () => undefined,
    onImportProjectToServer: () => undefined,
    onLoadProject: () => undefined,
    onLogin: () => undefined,
    onLogout: () => undefined,
    onOpenQuota: () => undefined,
    onOpenSettings: () => undefined,
    onSaveProject: () => undefined,
    pendingShares: 0,
    places: [],
    projectConnection: local,
    serverSyncEnabled: false,
    session: unknownSession,
    ...overrides,
  }
}

/** The paths of an icon as the markup draws it. */
function drawnIcon(markup: string, icon: string): string[] {
  const svg = markup.match(new RegExp(`<svg[^>]*data-icon="${icon}"[^>]*>[\\s\\S]*?</svg>`))?.[0] ?? ''
  return [...svg.matchAll(/ d="([^"]+)"/g)].map((match) => match[1])
}

/** One icon alone, in the weight an icon of the sidebar has unless it is chosen. */
function iconAlone(icon: 'Database' | 'Library', chosen = false): string[] {
  const Icon = icon === 'Database' ? Database : Library
  return drawnIcon(renderToStaticMarkup(<Icon weight={chosen ? 'fill' : undefined} />), icon)
}

function account(overrides: Partial<AccountMenuProps> = {}) {
  const markup = renderToStaticMarkup(<AccountMenu {...accountProps(overrides)} />)
  const menuStart = markup.indexOf('data-menu-content')
  return { menu: markup.slice(menuStart), trigger: markup.slice(0, menuStart) }
}

/** The account's button as the markup carries it. */
function triggerOf(markup: string): string {
  return /<button[^>]*data-account-trigger[^>]*>/.exec(markup)?.[0] ?? ''
}

/** Where a name stands in the menu: the text of an entry or a switch's row. */
function entryAt(menu: string, name: string): number {
  return menu.indexOf(`>${name}</span>`)
}

function frame({
  activeView = 'agent',
  activity,
  isDesktop = true,
  lists = {},
  pendingShares = 0,
}: {
  activeView?: AppView
  activity?: ResourceActivity
  isDesktop?: boolean
  lists?: Partial<Record<'agent' | 'editor', FrameList>>
  pendingShares?: number
} = {}) {
  return renderToStaticMarkup(
    <TooltipProvider>
      <AppFrame
        account={accountProps({ pendingShares })}
        activity={activity}
        activeView={activeView}
        isDesktop={isDesktop}
        lists={lists}
        onSearch={() => undefined}
        onViewChange={() => undefined}
        searchShortcut={{ keys: 'Control+K', label: 'Strg K' }}
      >
        <main data-workspace>Arbeitsfläche</main>
      </AppFrame>
    </TooltipProvider>,
  )
}

/** The sidebar starts hidden: the browser kept it so. */
function hideSidebar() {
  vi.stubGlobal('window', { localStorage: { getItem: () => 'false', setItem: () => undefined } })
}

/** The browser kept this width for the sidebar, in rem. */
function keptWidth(rem: string) {
  vi.stubGlobal('window', {
    localStorage: {
      getItem: (key: string) => (key === 'inqtrix.researchDesk.sidebarWidth' ? rem : null),
      setItem: () => undefined,
    },
  })
}

/** The sidebar's edge as the markup carries it. */
function edgeOf(markup: string): string {
  return /<div[^>]*role="separator"[^>]*>/.exec(markup)?.[0] ?? ''
}

// The question each test answers: does the frame carry what the old rail and
// top bar carried (Agent Desk, Editor, resources, templates, project, theme,
// language, settings, sign-in), each in its place in the sidebar, and does it
// leave the old areas out?
describe('ModeSwitch', () => {
  it('presses the chosen surface and moves the thumb there', () => {
    const editor = renderToStaticMarkup(
      <TooltipProvider>
        <ModeSwitch mode="editor" onSelect={() => undefined} />
      </TooltipProvider>,
    )
    expect(editor).toContain('style="--segment-count:2;--segment-index:1"')
    expect(editor).toMatch(new RegExp(`aria-label="${t.navigation.editor}" aria-pressed="true"`))
    expect(editor).toMatch(new RegExp(`aria-label="${t.navigation.agent}" aria-pressed="false"`))
  })
})

describe('AccountMenu', () => {
  it('names a local user and puts the settings, theme and language first, then the project', () => {
    const { menu, trigger } = account()
    expect(trigger).toContain(`aria-label="${t.frame.account}: ${t.frame.localUser}"`)
    const order = [
      t.navigation.settings, t.common.theme, t.common.language,
      t.topbar.loadProject, t.topbar.exportProject, t.topbar.saveProject,
    ].map((name) => entryAt(menu, name))
    expect(order.every((at) => at > 0)).toBe(true)
    expect([...order].sort((a, b) => a - b)).toEqual(order)
    // One line between the preferences and the project, none before them: a
    // local user has no name of their own to head the menu.
    expect(menu.slice(entryAt(menu, t.common.language), entryAt(menu, t.topbar.loadProject))).toContain('data-menu-separator')
    expect(menu.slice(0, entryAt(menu, t.navigation.settings))).not.toContain('data-menu-separator')
    for (const absent of [t.topbar.importToServer, t.profile.signIn, t.profile.signOut]) {
      expect(menu).not.toContain(absent)
    }
  })

  it('offers theme and language as switches whose thumb stands on the current choice', () => {
    mockTheme.value = 'system'
    const { menu } = account()
    const theme = menu.slice(menu.indexOf('data-account-switch="theme"'), menu.indexOf('data-account-switch="language"'))
    expect(theme).toContain('style="--segment-count:3;--segment-index:2"')
    for (const [value, name] of [['light', t.common.light], ['dark', t.common.dark], ['system', t.common.system]]) {
      expect(theme).toContain(`aria-label="${name}" data-menu-choice="${value}"`)
    }
    const language = menu.slice(menu.indexOf('data-account-switch="language"'))
    expect(language).toContain('style="--segment-count:2;--segment-index:0"')
    expect(language).toContain('aria-label="Deutsch" data-menu-choice="de"')
    expect(language).toContain('aria-label="English" data-menu-choice="en"')
  })

  it('tells no status in the menu: unsaved changes show as a dot, not as a line', () => {
    const { menu } = account({ dirty: true })
    expect(menu).not.toContain(t.topbar.unsavedProject)
    expect(menu).not.toContain(t.topbar.serverSyncError)
    expect(menu).not.toContain(t.common.demoMode)
  })

  it('marks unsaved changes of a local project on the account and on "Save project", none while the server saves', () => {
    const { menu, trigger } = account({ dirty: true })
    expect(triggerOf(trigger)).toContain(`aria-label="${t.frame.account}: ${t.frame.localUser}, ${t.topbar.unsavedProject}"`)
    expect(trigger).toContain('data-account-unsaved')
    expect(menu).toMatch(new RegExp(`>${t.topbar.saveProject}</span><span aria-hidden="true"[^>]*data-account-unsaved`))
    expect(account().trigger).not.toContain('data-account-unsaved')
    const synced = account({ dirty: true, serverSyncEnabled: true })
    expect(synced.trigger).not.toContain('data-account-unsaved')
    expect(synced.menu).not.toContain('data-account-unsaved')
  })

  it('counts waiting share invitations on the account and on Settings, from ten on as "9+"', () => {
    const { menu, trigger } = account({ pendingShares: 3 })
    expect(triggerOf(trigger)).toContain(`aria-label="${t.frame.account}: ${t.frame.localUser}, 3 Einladungen warten"`)
    expect(trigger).toContain('data-account-badge="true">3<')
    expect(menu).toContain(`aria-label="${t.navigation.settings}, 3 Einladungen warten"`)
    expect(menu).toContain('data-account-badge="true">3<')
    expect(account({ pendingShares: 12 }).trigger).toContain('data-account-badge="true">9+<')
    expect(account().trigger).not.toContain('data-account-badge')
    expect(triggerOf(account({ pendingShares: 1 }).trigger)).toContain(', 1 Einladung wartet"')
  })

  it('is no place of its own: the settings open as a window, and the account never shows as chosen', () => {
    const { menu, trigger } = account()
    expect(triggerOf(trigger)).not.toContain('data-current')
    expect(triggerOf(trigger)).not.toMatch(/class="[^"]*(?:^|\s)bg-accent(?:\s|")/)
    // Without a place of the library open, no entry of the menu is the current one.
    expect(menu).toContain(`>${t.navigation.settings}</span>`)
    expect(menu).not.toContain('aria-current')
  })

  it('heads the menu with the demo owner and ends it with sign-out', () => {
    const { menu, trigger } = account({ isDemo: true })
    expect(trigger).toContain(`aria-label="${t.frame.account}: ${DEMO_OWNER.displayName}"`)
    const identity = menu.indexOf('data-account-identity')
    expect(identity).toBeGreaterThan(0)
    expect(menu.indexOf(DEMO_OWNER.email)).toBeGreaterThan(identity)
    expect(menu.indexOf(DEMO_OWNER.email)).toBeLessThan(entryAt(menu, t.navigation.settings))
    expect(entryAt(menu, t.profile.signOut)).toBeGreaterThan(entryAt(menu, t.topbar.saveProject))
  })

  it('offers sign-in to an anonymous cookie session', () => {
    expect(account({ authMode: 'oidc', session: anonymous }).menu).toContain(`>${t.profile.signIn}</span>`)
  })

  it('offers the administration right below the settings, and only to those who administer', () => {
    const { menu } = account({ onOpenAdmin: () => undefined })
    const order = [t.navigation.settings, t.settings.admin, t.common.theme].map((name) => entryAt(menu, name))
    expect(order.every((at) => at > 0)).toBe(true)
    expect([...order].sort((a, b) => a - b)).toEqual(order)
    // Settings and administration stand together: no line between them.
    expect(menu.slice(order[0], order[1])).not.toContain('data-menu-separator')
    expect(account().menu).not.toContain('data-account-admin')
    expect(account().menu).not.toContain(`>${t.settings.admin}</span>`)
  })

  it('shows the places of the library as tiles below the settings and the switches, and marks the open one', () => {
    const { menu } = account({
      places: [
        { current: false, icon: Database, label: t.navigation.database, onSelect: () => undefined },
        { current: true, icon: Library, label: t.navigation.promptLibrary, onSelect: () => undefined },
      ],
    })
    const order = [
      t.navigation.settings, t.common.theme, t.common.language,
      t.navigation.database, t.navigation.promptLibrary, t.topbar.loadProject,
    ].map((name) => entryAt(menu, name))
    expect(order.every((at) => at > 0)).toBe(true)
    expect([...order].sort((a, b) => a - b)).toEqual(order)
    // A person looks for the settings first: nothing stands before them.
    expect(menu.indexOf('data-account-places')).toBeGreaterThan(order[2])
    // One line parts the places from the switches above and one from the project below.
    expect(menu.slice(order[2], order[3])).toContain('data-menu-separator')
    expect(menu.slice(order[4], order[5])).toContain('data-menu-separator')
    // The open place is the current page and draws its icon filled.
    const tiles = menu.slice(menu.indexOf('data-account-places'), order[5])
    expect(tiles.match(/aria-current="page"/g)).toHaveLength(1)
    expect(tiles).toMatch(new RegExp(`aria-current="page" data-menu-item="true">(?:<svg[\\s\\S]*?</svg>)<span[^>]*>${t.navigation.promptLibrary}</span>`))
    expect(drawnIcon(tiles, 'Library')).toEqual(iconAlone('Library', true))
    expect(drawnIcon(tiles, 'Database')).toEqual(iconAlone('Database'))
    expect(iconAlone('Library', true)).not.toEqual(iconAlone('Library'))
  })

  it('shows no tiles and no line for them without places', () => {
    const { menu } = account()
    expect(menu).not.toContain('data-account-places')
    const between = menu.slice(entryAt(menu, t.common.language), entryAt(menu, t.topbar.loadProject))
    expect(between.match(/data-menu-separator/g)).toHaveLength(1)
  })
})

describe('SyncErrorBand', () => {
  it('shows a failed sync above the workspace with its reason, and nothing while the sync works', () => {
    const band = renderToStaticMarkup(<SyncErrorBand error="Netz weg" />)
    expect(band).toContain('role="alert"')
    expect(band).toContain(`>${t.topbar.serverSyncError}: Netz weg</span>`)
    expect(band).toContain(`aria-label="${t.common.close}"`)
    expect(renderToStaticMarkup(<SyncErrorBand error={null} />)).toBe('')
  })
})

describe('AppFrame', () => {
  it('puts the corner above the sidebar and fills the sidebar: switch, new, resources, templates, list, account', () => {
    const markup = frame()
    expect(markup).toMatch(/data-frame-corner[\s\S]*inqtrix-brand-glyph/)
    expect(markup).toContain(`aria-label="${t.frame.collapse}"`)
    expect(markup).toContain(`aria-label="${t.frame.search}"`)
    expect(markup).toMatch(/data-frame-sidebar[\s\S]*inqtrix-segmented[\s\S]*data-frame-areas[\s\S]*data-frame-slot[\s\S]*data-account-trigger/)
    for (const name of [t.frame.newSession, t.navigation.database, t.navigation.promptLibrary]) {
      expect(markup).toContain(`>${name}</span>`)
    }
  })

  it('names Resources and Templates on their pages and in the composer as the sidebar does', () => {
    for (const copy of [translations.de, translations.en]) {
      expect(copy.fileLibrary.title).toBe(copy.navigation.database)
      expect(copy.promptLibrary.title).toBe(copy.navigation.promptLibrary)
      expect(copy.chat.manageRules).toContain(copy.navigation.promptLibrary)
      for (const hint of [copy.agent.composer.ruleAllAttachedHint, copy.agent.composer.mentionNothingHint, copy.agent.composer.mentionNoRulesHint]) {
        expect(hint).not.toMatch(/Prompt.Bibliothek|prompt library|Research Desk/i)
      }
    }
    expect(translations.de.navigation.database).toBe('Ressourcen')
    expect(translations.de.navigation.promptLibrary).toBe('Vorlagen')
  })

  it('leaves Research Desk, Knowledge Desk and Chat out', () => {
    const markup = frame()
    for (const name of ['Research Desk', 'Knowledge Desk', 'Chat']) {
      expect(markup).not.toContain(`>${name}<`)
    }
    expect([...FRAME_VIEWS].sort()).toEqual(['agent', 'database', 'deep-research', 'editor', 'prompt-library'])
  })

  it('gives the sidebar to the file area in the Editor: no rows for a new document, resources and templates', () => {
    const editor = frame({ activeView: 'editor', lists: { editor: () => <div data-document-list>Dokumente</div> } })
    const sidebar = editor.slice(editor.indexOf('data-frame-sidebar'), editor.indexOf('data-account-trigger'))
    expect(sidebar).not.toContain('data-frame-areas')
    for (const name of [t.frame.newDocument, t.navigation.database, t.navigation.deepResearch, t.navigation.promptLibrary]) {
      expect(sidebar).not.toContain(`>${name}</span>`)
    }
    // The list starts under the switch, where the first row would stand.
    expect(sidebar).toMatch(/inqtrix-segmented[\s\S]*class="[^"]*inqtrix-frame-actions[^"]*" data-frame-slot[^>]*><div data-document-list/)
  })

  it('offers the places of the library in the menu of the account on either surface', () => {
    for (const activeView of ['agent', 'editor'] as const) {
      const markup = frame({ activeView })
      const menu = markup.slice(markup.indexOf('data-menu-content'))
      const places = menu.slice(menu.indexOf('data-account-places'), entryAt(menu, t.topbar.loadProject))
      expect(places, activeView).toContain(`>${t.navigation.database}</span>`)
      expect(places, activeView).toContain(`>${t.navigation.deepResearch}</span>`)
      expect(places, activeView).toContain(`>${t.navigation.promptLibrary}</span>`)
      expect(places, activeView).not.toContain('aria-current')
    }
    const templates = frame({ activeView: 'prompt-library' })
    expect(templates.slice(templates.indexOf('data-account-places'))).toMatch(
      new RegExp(`aria-current="page" data-menu-item="true">(?:<svg[\\s\\S]*?</svg>)<span[^>]*>${t.navigation.promptLibrary}</span>`),
    )
  })

  it('keeps the surface while a page is open', () => {
    const resources = frame({ activeView: 'database' })
    expect(resources).toMatch(new RegExp(`aria-current="page"[^>]*>(?:<svg[\\s\\S]*?</svg>)<span class="truncate">${t.navigation.database}</span>`))
    expect(resources).toMatch(new RegExp(`aria-label="${t.navigation.agent}" aria-pressed="true"`))
    expect(resources).toContain(`>${t.frame.newSession}</span>`)
  })

  it('draws the icon of the open page filled and leaves the other pages in outline', () => {
    const resources = frame({ activeView: 'database' })
    const rows = resources.slice(resources.indexOf('data-frame-areas'), resources.indexOf('data-frame-slot'))
    expect(drawnIcon(rows, 'Database')).toEqual(iconAlone('Database', true))
    expect(drawnIcon(rows, 'Library')).toEqual(iconAlone('Library'))
    expect(iconAlone('Database', true)).not.toEqual(iconAlone('Database'))
  })

  it('keeps the settings in the menu of the account, with no button of their own at the foot', () => {
    const markup = frame({ pendingShares: 3 })
    const foot = markup.slice(markup.indexOf('data-frame-account'))
    expect(foot.match(/<button/g)).toHaveLength(1)
    expect(triggerOf(foot)).toContain('3 Einladungen warten')
    expect(markup).not.toContain(`aria-label="${t.navigation.settings}"`)
    expect(foot).toContain(`>${t.navigation.settings}</span>`)
    expect(triggerOf(markup)).not.toContain('data-current')
  })

  it('draws the list the shell hands over for the surface last opened, on every page, and only that one', () => {
    const lists = { agent: () => <div data-shell-list>Sitzungen</div> }
    for (const activeView of ['agent', 'database', 'prompt-library'] as const) {
      expect(frame({ activeView, lists })).toMatch(/data-frame-slot="true"[^>]*><div data-shell-list="true">Sitzungen<\/div><\/div>/)
    }
    expect(frame({ activeView: 'editor', lists })).not.toContain('data-shell-list')
  })

  it('offers the search on every page, and names the key that opens it too', () => {
    const lens = (markup: string) => /<button[^>]*data-frame-search="true"[^>]*>/.exec(markup)?.[0] ?? ''
    for (const activeView of ['agent', 'editor', 'database', 'deep-research', 'prompt-library'] as const) {
      const button = lens(frame({ activeView }))
      expect(button, activeView).toContain(`aria-label="${t.frame.search}"`)
      expect(button, activeView).toContain('aria-keyshortcuts="Control+K"')
      expect(button, activeView).not.toContain('disabled=""')
    }
  })

  it('names the open view on the frame and puts no landmark around the list', () => {
    // The list in the sidebar is the workspace's own complementary region; a
    // second one around it would nest landmarks and count it twice for readers.
    const markup = frame({ activeView: 'editor' })
    expect(markup).toMatch(/data-frame="true"[^>]*data-view="editor"/)
    expect(markup).not.toContain('<aside')
  })

  it('keeps the sidebar hidden and inert under the corner, which then offers "+ New"', () => {
    hideSidebar()
    const markup = frame()
    expect(markup).toContain('data-sidebar="closed"')
    expect(markup).toMatch(/data-frame-sidebar="true"[^>]*inert=""/)
    expect(markup).toContain(`aria-label="${t.frame.expand}"`)
    expect(markup).toMatch(new RegExp(`data-frame-corner[\\s\\S]*aria-label="${t.frame.newSession}"[\\s\\S]*data-frame-sidebar`))
  })

  it('hides the sidebar by itself where the window has no room for sidebar and view', () => {
    // The person left the sidebar shown; a narrow window hides it all the
    // same, with its edge out of reach, and the corner's button shows it.
    mockWindow.roomBeside = false
    const markup = frame()
    expect(markup).toContain('data-sidebar="closed"')
    expect(markup).toMatch(/data-frame-sidebar="true"[^>]*inert=""/)
    expect(markup).toMatch(new RegExp(`aria-expanded="false"[^>]*aria-label="${t.frame.expand}"`))
    expect(edgeOf(markup)).toContain('inert=""')
    expect(markup).toMatch(new RegExp(`data-frame-corner[\\s\\S]*aria-label="${t.frame.newSession}"[\\s\\S]*data-frame-sidebar`))
  })

  it('shows the open sidebar without "+ New" in the corner', () => {
    const markup = frame()
    expect(markup).toContain('data-sidebar="open"')
    expect(markup).not.toMatch(new RegExp(`data-frame-corner[\\s\\S]*aria-label="${t.frame.newSession}"[\\s\\S]*data-frame-sidebar`))
    expect(markup).not.toMatch(/data-frame-sidebar="true"[^>]*inert/)
  })

  it('gives the sidebar an edge that is the app\'s split handle, with the limits of its width', () => {
    const edge = edgeOf(frame())
    expect(edge).toContain(`aria-label="${t.frame.resize}"`)
    expect(edge).toContain('aria-controls="frame-sidebar"')
    expect(edge).toContain('aria-valuemin="14"')
    expect(edge).toContain('aria-valuemax="28"')
    expect(edge).toContain('cursor-col-resize')
    expect(edge).toContain('tabindex="0"')
    expect(edge).not.toContain('inert')
  })

  it('takes the width the browser kept, within the limits, and the default otherwise', () => {
    keptWidth('18')
    let markup = frame()
    expect(markup).toMatch(/data-frame="true"[^>]*style="[^"]*--sidebar-w:18rem/)
    expect(edgeOf(markup)).toContain('aria-valuenow="18"')
    keptWidth('40')
    markup = frame()
    expect(markup).toContain('--sidebar-w:28rem')
    expect(edgeOf(markup)).toContain('aria-valuenow="28"')
    keptWidth('3')
    expect(frame()).toContain('--sidebar-w:14rem')
    keptWidth('breit')
    expect(frame()).not.toContain('--sidebar-w')
  })

  it('puts the edge out of reach while the sidebar is hidden', () => {
    hideSidebar()
    expect(edgeOf(frame())).toContain('inert=""')
  })

  it('says above the account what goes on among the resources, and nothing while nothing does', () => {
    const row = (markup: string) => /<button[^>]*data-frame-activity-row[^>]*>[\s\S]*?<\/button>/.exec(markup)?.[0] ?? ''
    expect(frame()).not.toContain('data-frame-activity')
    expect(frame({ activity: { running: [], stopped: [] } })).not.toContain('data-frame-activity')

    const file = (id: string, state: ResourceActivity['running'][number]['state']) => (
      { id, kind: 'file' as const, state, title: id + '.pdf' }
    )
    const one = frame({ activity: { running: [file('a', 'uploading')], stopped: [] } })
    expect(row(one)).toContain(t.frame.activity.runningOne)
    expect(row(one)).toContain('animate-spin')
    expect(row(one)).not.toContain('disabled')
    // The row stands between the list and the account.
    expect(one).toMatch(/data-frame-slot[\s\S]*data-frame-activity[\s\S]*data-frame-account/)

    const both = frame({
      activity: { running: [file('a', 'uploading'), file('b', 'reading')], stopped: [file('c', 'upload-failed')] },
    })
    expect(row(both)).toContain(t.frame.activity.running.replace('{count}', '2'))
    expect(row(both)).toContain(t.frame.activity.stoppedShortOne)

    // Nothing runs, something has stopped: the row says so and does not turn.
    const stopped = frame({ activity: { running: [], stopped: [file('c', 'upload-failed'), file('d', 'leave-failed')] } })
    expect(row(stopped)).toContain(t.frame.activity.stopped.replace('{count}', '2'))
    expect(row(stopped)).not.toContain('animate-spin')
    expect(row(stopped)).not.toContain('data-frame-activity-stopped')
  })

  it('gives phones the corner in a row of its own: the same corner as on desktop while the sidebar is away', () => {
    const lists = { agent: () => <div /> }
    const cornerOf = (markup: string) => /<div[^>]*data-frame-corner="true"[^>]*>([\s\S]*?)<\/div>/.exec(markup)?.[1] ?? ''
    const phone = frame({ activeView: 'database', isDesktop: false, lists })
    hideSidebar()
    const desktop = frame({ activeView: 'database', lists })

    // The mark, then the sidebar's button, the search and "+ New"; the
    // switch stands in the sidebar, here as there.
    const corner = cornerOf(phone)
    expect(corner.indexOf('inqtrix-frame-brand')).toBeGreaterThan(-1)
    expect(corner.indexOf('inqtrix-frame-brand')).toBeLessThan(corner.indexOf(`aria-label="${t.frame.expand}"`))
    expect([...corner.matchAll(/<button[^>]*aria-label="([^"]+)"/g)].map((match) => match[1]))
      .toEqual([t.frame.expand, t.frame.search, t.frame.newSession])
    expect(corner).toBe(cornerOf(desktop))
    expect(phone).toMatch(/inqtrix-frame-bar[\s\S]*data-frame-corner/)
    expect(phone).not.toContain('inqtrix-segmented')

    // Closed, the drawer is not on the page, and a phone has no sidebar
    // beside the view and no edge.
    expect(phone).not.toContain('data-frame-drawer')
    expect(phone).not.toContain('data-frame-sidebar')
    expect(phone).not.toContain('role="separator"')
    expect(phone).toContain('data-workspace')

    // The search is on offer on a phone too, on a page without a list as well.
    const lens = (markup: string) => /<button[^>]*data-frame-search="true"[^>]*>/.exec(markup)?.[0] ?? ''
    expect(lens(phone)).toContain(`aria-label="${t.frame.search}"`)
    expect(lens(frame({ activeView: 'database', isDesktop: false }))).not.toContain('disabled=""')
  })
})
