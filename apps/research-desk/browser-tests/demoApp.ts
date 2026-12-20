import { expect, type Locator, type Page } from '@playwright/test'

/**
 * The app without a backend: discovery answers for an anonymous, degraded
 * server, so the demo mode can carry every workspace and nothing reaches a
 * real server. `capabilities` adds blocks the server publishes beside its
 * features, such as the limits of its files.
 */
export async function installBackendFreeDiscoveryRoutes(
  page: Page,
  capabilities: Record<string, unknown> = {},
): Promise<void> {
  const jsonResponse = (body: unknown) => ({
    body: JSON.stringify(body),
    contentType: 'application/json',
    status: 200,
  })
  await page.route('**/api/auth/config', (route) => route.fulfill(jsonResponse({
    auth_mode: 'none',
    auth_required: false,
    csrf_header: 'x-csrf-token',
    csrf_required: false,
    login_methods: [],
    pat_available: false,
    provider_name: null,
    registration: { needs_owner: false },
    supports_logout: false,
  })))
  await page.route('**/health', (route) => route.fulfill(jsonResponse({
    auth_mode: 'none',
    auth_required: false,
    llm: { provider: 'fixture', status: 'unavailable' },
    search: { provider: 'fixture', status: 'unavailable' },
    status: 'degraded',
  })))
  await page.route('**/v1/capabilities', (route) => route.fulfill(jsonResponse({
    algorithms: [],
    features: {
      embedding_provider: false,
      knowledge: false,
      multi_stack: false,
      openapi: false,
    },
    timeouts: {
      chat_wait_seconds: 3_630,
      editor_wait_seconds: 630,
      text_wait_seconds: 630,
    },
    ...capabilities,
  })))
  // Every server lists its stacks, the one source of model data. This one
  // serves the stack the seeded project chose: a stack it did not serve, the
  // desk would replace in the project, which then could not be saved here.
  // It has no models, so the stack is not ready, as its health says.
  await page.route('**/v1/stacks', (route) => route.fulfill(jsonResponse({
    default: 'anthropic_perplexity',
    stacks: [{ description: '', llm: 'fixture', name: 'anthropic_perplexity', ready: false, search: 'fixture' }],
  })))
  await page.route('**/v1/runs?*', (route) => route.fulfill(jsonResponse({
    data: [],
    next_cursor: null,
  })))
  await installEmptyAgentSessionRoutes(page)
}

// Server collections restore their deletion jobs even when files are local.
export async function installEmptyDeletionFeed(page: Page): Promise<void> {
  await page.route(url => url.pathname === '/v1/assets/deletion-operations', route => (
    route.request().method() === 'GET'
      ? route.fulfill({ json: { data: [], next_cursor: null } })
      : route.fallback()
  ))
}

/** The app opens on the Agent Desk, which lists the server's sessions and
 * their folders: a server without any. */
export async function installEmptyAgentSessionRoutes(page: Page): Promise<void> {
  await page.route(/\/v1\/agent-session(?:s|-groups)(?:\?.*)?$/, (route) => (
    route.request().method() === 'GET'
      ? route.fulfill({ body: JSON.stringify({ data: [] }), contentType: 'application/json', status: 200 })
      : route.fallback()
  ))
}

export async function enableDemoMode(page: Page): Promise<void> {
  await expect(page.locator('[data-account-trigger]').first()).toBeAttached({ timeout: 30_000 })
  await openSettings(page, 'Allgemein')

  const switchControl = settingsWindow(page).getByRole('switch', { name: 'Demo-Modus' })
  await expect(switchControl).not.toBeChecked()
  await switchControl.click()

  // The demo replaces the workspace behind the settings, which stay open
  // and show the control that owns the mode. Closed, the Agent Desk shows.
  await expect(switchControl).toBeChecked()
  await closeSettings(page)
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
}

export async function settleLayout(page: Page): Promise<void> {
  await page.evaluate(async () => {
    await document.fonts.ready
    await new Promise<void>((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
    })
  })
}

/** The app's desktop breakpoint (`useMediaQuery('(min-width: 1024px)')`). */
const DESKTOP_MIN_WIDTH = 1_024
/** From this width of the window on the sidebar stands beside the view. */
const BESIDE_MIN_WIDTH = 1_200

/**
 * Shows the sidebar: on desktop it stands beside the view, on phones it is a
 * drawer that the first button of the frame's top row opens. The layout is
 * read from the viewport, not from the page, because right after a resize
 * the page still shows the layout of the old width.
 */
async function showSidebar(page: Page): Promise<void> {
  const sidebar = page.locator('[data-frame-sidebar]')
  const width = page.viewportSize()?.width ?? BESIDE_MIN_WIDTH
  if (width >= BESIDE_MIN_WIDTH) {
    await expect(sidebar).toBeVisible()
    return
  }
  if (width >= DESKTOP_MIN_WIDTH) {
    // Too narrow for sidebar and view side by side: the sidebar is hidden
    // and its button opens it over the view, where a choice closes it again.
    // Right after a resize the frame may still show the wider window's
    // sidebar; it follows with the browser's next word on the width.
    const frame = page.locator('[data-frame]')
    await expect(frame).not.toHaveAttribute('data-sidebar', 'open')
    if ((await frame.getAttribute('data-sidebar')) === 'closed') {
      await page.locator('[data-frame-corner] [aria-controls="frame-sidebar"]').click()
    }
    await expect(frame).toHaveAttribute('data-sidebar', 'floating')
    return
  }
  await expect(sidebar).toHaveCount(0)
  // A drawer that closes stays on the page until it has slid away; only an
  // open one is the sidebar, and a new one opens once the old one has left.
  const drawer = page.locator('[data-state="open"] > [data-frame-drawer]')
  if ((await drawer.count()) === 0) {
    await expect(page.locator('[data-frame-drawer]')).toHaveCount(0)
    await page.locator('[data-frame-corner] button').first().click()
  }
  await expect(drawer).toBeVisible()
  // It slides in; what a test clicks in it has to stand first.
  await drawer.evaluate((node) => Promise.all(
    node.getAnimations().map((animation) => animation.finished.catch(() => undefined)),
  ))
}

/** Opens the menu of the account at the foot of the sidebar. */
export async function openAccountMenu(page: Page): Promise<void> {
  // A menu still fading out swallows a click on its trigger: the trigger opens
  // it, and the closing menu's outside-pointerdown dismissal closes it again in
  // the same event. A test clicks faster than the fade, so it waits.
  await expect(page.getByRole('menu')).toHaveCount(0)
  await showSidebar(page)
  await page.locator('[data-account-trigger]:visible').click()
  await expect(page.getByRole('menu')).toBeVisible()
}

/**
 * Chooses an entry of the account menu and waits until the menu has faded
 * out, so that nothing after it (a scan, a screenshot) sees it half gone.
 */
async function chooseInAccountMenu(page: Page, entry: Locator): Promise<void> {
  await openAccountMenu(page)
  await entry.click()
  await expect(page.getByRole('menu')).toHaveCount(0)
}

/** The settings: a window over the app, named after itself and its open section. */
export function settingsWindow(page: Page): Locator {
  return page.getByRole('dialog', { name: /^(Einstellungen|Settings)\b/ })
}

/** The administration: a window of its own, for those who administer. */
export function adminWindow(page: Page): Locator {
  return page.getByRole('dialog', { name: /^Admin\b/ })
}

/**
 * Opens the settings from the account's menu; the entry's name may carry the
 * count of waiting share invitations. With a `section`, chooses that entry of
 * the settings' list (on phones the list is what the window shows first).
 */
export async function openSettings(page: Page, section?: string): Promise<void> {
  await chooseInAccountMenu(page, page.getByRole('menuitem', { name: /^(Einstellungen|Settings)\b/ }))
  await showSection(page, settingsWindow(page), section)
}

/** Opens the administration from the account's menu, at a `section` if one
 * is named. The menu offers it only to those who administer, and in the demo. */
export async function openAdmin(page: Page, section?: string): Promise<void> {
  await chooseInAccountMenu(page, page.getByRole('menuitem', { exact: true, name: 'Admin' }))
  await showSection(page, adminWindow(page), section)
}

async function showSection(page: Page, opened: Locator, section?: string): Promise<void> {
  await expect(opened).toBeVisible()
  if (section !== undefined) {
    // On phones the window may open on a section: its list is one step back.
    const back = opened.getByRole('button', { exact: true, name: /^(Zurück|Back)$/ })
    if (await back.isVisible()) await back.click()
    await opened.locator('[data-settings-entry]').filter({ hasText: section }).click()
    await expect(opened.getByRole('heading', { level: 2 }).filter({ visible: true })).toHaveText(section)
  }
  await settingsAtRest(page)
}

/** Waits until the window and what it shows have faded in and stand at their
 * size, so that a scan or a measurement sees them as a person does. Motion
 * that never ends, such as a spinner, is not waited for. */
export async function settingsAtRest(page: Page): Promise<void> {
  await page.locator('[data-window-layer]').evaluate((layer) => Promise.all(
    layer.getAnimations({ subtree: true })
      .filter((animation) => Number.isFinite(animation.effect?.getComputedTiming().endTime))
      .map((animation) => animation.finished.catch(() => undefined)),
  ))
}

/** Closes the settings or the administration and waits until the window has
 * left the page. */
export async function closeSettings(page: Page): Promise<void> {
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-window-layer]')).toHaveCount(0)
}

/**
 * Opens an area: from the sidebar's entries where the surface lists them (the
 * Agent Desk; on phones in the drawer), otherwise from the tiles of the
 * account's menu, where the areas stand on every surface.
 */
export async function openArea(page: Page, name: string): Promise<void> {
  await showSidebar(page)
  const row = page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name })
  if ((await row.count()) > 0) {
    await row.click()
    return
  }
  await chooseInAccountMenu(page, page.getByRole('menuitem', { exact: true, name }))
}

/** Each view by the label of its entry, switch or button, in both UI languages. */
const VIEW_BY_LABEL: Readonly<Record<string, string>> = {
  'Agent Desk': 'agent',
  'Deep Research': 'deep-research',
  Editor: 'editor',
  Resources: 'database',
  Ressourcen: 'database',
  Templates: 'prompt-library',
  Vorlagen: 'prompt-library',
}

/**
 * Opens a view by the label a person reads and waits until the frame shows
 * it: Agent Desk and Editor through the switch, Resources, Deep Research and
 * Templates through the sidebar's entries in the Agent Desk (on phones the drawer) and
 * through the account's menu in the Editor. The settings are no view: they
 * open as a window (`openSettings`).
 */
export async function openView(page: Page, label: string): Promise<void> {
  const view = VIEW_BY_LABEL[label]
  if (!view) throw new Error(`No view carries the label ${label}`)
  if (view === 'agent' || view === 'editor') {
    // The switch stands in the sidebar, in every form of it.
    await showSidebar(page)
    await page
      .getByRole('group', { name: /^(Arbeitsfläche|Workspace)$/ })
      .filter({ visible: true })
      .getByRole('button', { exact: true, name: label })
      .click()
  } else {
    await openArea(page, label)
  }
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', view)
  // The navigation updates before the deferred workspace content.
  await expect(page.locator('[data-workspace-view]')).toHaveAttribute('data-workspace-view', view)
}

/** Switches the interface language in the account menu. A choice there keeps
 * the menu open for another one, so Escape closes it afterwards. */
export async function chooseLanguage(page: Page, language: 'DE' | 'EN'): Promise<void> {
  await openAccountMenu(page)
  await page.getByRole('menuitemradio', { exact: true, name: language === 'DE' ? 'Deutsch' : 'English' }).click()
  await expect(page.locator('html')).toHaveAttribute('lang', language.toLowerCase())
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)
}
