import { expect, test, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: does the sidebar keep the list of the surface last opened
// (the Agent Desk's sessions, the Editor's documents) on every page and in
// the phone's drawer, does an entry chosen there open in its surface, and
// does the shell keep syncing the sessions while the Agent Desk is closed,
// listing them again whenever it opens?

const SESSIONS = [
  { created_at: 1_795_100_000, group_id: null, id: 'agent-session-alpha', title: 'Marktanalyse Alpha', updated_at: 1_795_100_000 },
  { created_at: 1_795_100_100, group_id: null, id: 'agent-session-beta', title: 'Vertragsprüfung Beta', updated_at: 1_795_100_100 },
]

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 800, width: 1_280 })
})

async function open(page: Page) {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(page.locator('[data-account-trigger]:visible')).toBeVisible()
}

function sessions(page: Page) {
  return page.getByRole('complementary', { name: 'Sitzungen' }).filter({ visible: true })
}

function documents(page: Page) {
  return page.getByRole('complementary', { name: 'Dokumente' }).filter({ visible: true })
}

const DEMO_DOCUMENT = 'EU AI Act – Open-Source-Modelle.md'

test('the sessions stay in the sidebar on every page, and one chosen there opens in the Agent Desk', async ({ page }) => {
  await open(page)
  // The demo ends on the settings, a page: the sessions are there.
  await enableDemoMode(page)
  const row = sessions(page).getByRole('button', { exact: true, name: 'Darstellungsstandard' })
  await expect(row).toBeVisible()
  for (const label of ['Ressourcen', 'Vorlagen']) {
    await openView(page, label)
    await expect(row).toBeVisible()
  }
  await row.click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await expect(page.getByTestId('agent-answer').getByRole('heading', { name: '1. Tabellen' })).toBeVisible()
})

test('in the phone drawer the sessions stand under the areas, and a choice opens it and closes the drawer', async ({ page }) => {
  // The demo is switched on at the desk's width, where the account stands
  // in the sidebar; on a phone it waits in the closed drawer.
  await open(page)
  await enableDemoMode(page)
  await page.setViewportSize({ height: 844, width: 390 })
  await page.locator('[data-frame-corner] button').first().click()
  const drawer = page.locator('[data-frame-drawer]')
  await expect(drawer.getByRole('complementary', { name: 'Sitzungen' })).toBeVisible()
  // The drawer lies over the app; behind it the veil every window and dialog
  // has, once it has come in.
  await expect
    .poll(() => drawer.evaluate((element) => getComputedStyle(element.previousElementSibling!).backdropFilter))
    .toBe('blur(4px)')
  // As in the sidebar, the list has no search field of its own: the corner's
  // lens opens the app's search window.
  await expect(drawer.getByRole('searchbox')).toHaveCount(0)
  const session = drawer.getByRole('button', { exact: true, name: 'Darstellungsstandard' })
  await session.click()
  await expect(drawer).toHaveCount(0)
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await expect(page.getByTestId('agent-answer').getByRole('heading', { name: '1. Tabellen' })).toBeVisible()
})

test('the shell keeps syncing the sessions on a page and lists them again when the Agent Desk opens', async ({ page }) => {
  const listings: string[] = []
  const saves: string[] = []
  await page.route(/\/v1\/agent-session-groups(?:\?.*)?$/, (route) => (
    route.request().method() === 'GET' ? route.fulfill({ json: { data: [] } }) : route.fallback()
  ))
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, (route) => {
    if (route.request().method() !== 'GET') return route.fallback()
    listings.push(route.request().url())
    return route.fulfill({ json: { data: SESSIONS } })
  })
  await page.route(/\/v1\/agent-sessions\/[^/?]+$/, (route) => {
    if (route.request().method() !== 'PUT') return route.fallback()
    const body = route.request().postDataJSON() as { title: string }
    const id = new URL(route.request().url()).pathname.split('/').pop() ?? ''
    saves.push(`${id}:${body.title}`)
    return route.fulfill({ json: { ...SESSIONS[0], ...body, id } })
  })
  await open(page)
  const alpha = sessions(page).getByRole('button', { exact: true, name: 'Marktanalyse Alpha' })
  await expect(alpha).toBeVisible()
  // In development React mounts every effect twice, so the start may list
  // twice; what counts is what follows.
  const atStart = listings.length
  expect(atStart).toBeGreaterThan(0)

  // Renamed in the Agent Desk and left for a page at once: the change still
  // reaches the server, sent from the shell after the desk has closed.
  await alpha.dblclick()
  await sessions(page).getByRole('textbox', { name: 'Sitzung umbenennen' }).fill('Marktanalyse Gamma')
  await page.keyboard.press('Enter')
  await openView(page, 'Ressourcen')
  await expect(sessions(page).getByRole('button', { exact: true, name: 'Marktanalyse Gamma' })).toBeVisible()
  await expect.poll(() => saves, { timeout: 10_000 }).toContain('agent-session-alpha:Marktanalyse Gamma')
  expect(listings).toHaveLength(atStart)

  // Opening the Agent Desk lists the sessions again, as before.
  await openView(page, 'Agent Desk')
  await expect.poll(() => listings.length).toBe(atStart + 1)
})

test('the shell asks for the sessions only once someone is signed in', async ({ page }) => {
  // On the sign-in page the shell listed the sessions and their folders
  // already, and the server answered both with 401 before anyone signed in.
  const asked: string[] = []
  page.on('request', (request) => {
    const { pathname } = new URL(request.url())
    if (/^\/v1\/agent-session(?:s|-groups)$/.test(pathname)) asked.push(pathname)
  })
  const local = { auth_mode: 'local', auth_required: true }
  await page.route('**/api/auth/config', (route) => route.fulfill({
    json: {
      ...local,
      csrf_header: 'x-csrf-token',
      csrf_required: true,
      login_methods: [{ identifier: 'email', kind: 'password', label: 'E-Mail' }],
      pat_available: false,
      provider_name: null,
      registration: { needs_owner: false },
      supports_logout: true,
    },
  }))
  await page.route('**/health', (route) => route.fulfill({
    json: { ...local, llm: { provider: 'fixture', status: 'ok' }, search: { provider: 'fixture', status: 'ok' }, status: 'ok' },
  }))
  await page.route('**/api/auth/session', (route) => route.fulfill({ json: { authenticated: false } }))
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(page.locator('#inqtrix-auth-identifier')).toBeVisible()
  await page.waitForLoadState('networkidle')
  expect(asked).toEqual([])
})

test('while the sessions are still being listed the sidebar does not say there are none', async ({ page }) => {
  // After a reload the list stood empty until the server answered and said
  // "no sessions yet" for that moment, though there were some.
  let answer: () => void = () => undefined
  const answered = new Promise<void>((resolve) => { answer = resolve })
  await page.route(/\/v1\/agent-session-groups(?:\?.*)?$/, (route) => (
    route.request().method() === 'GET' ? route.fulfill({ json: { data: [] } }) : route.fallback()
  ))
  let listing = 0
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, async (route) => {
    if (route.request().method() !== 'GET') return route.fallback()
    listing += 1
    // The first listing waits; one that follows is answered with no session.
    if (listing === 1) {
      await answered
      return route.fulfill({ json: { data: SESSIONS } })
    }
    return route.fulfill({ json: { data: [] } })
  })
  await open(page)
  await expect(sessions(page)).toBeVisible()
  await expect.poll(() => listing).toBeGreaterThan(0)
  await expect(sessions(page).getByText('Noch keine Sitzungen')).toHaveCount(0)

  answer()
  await expect(sessions(page).getByRole('button', { exact: true, name: 'Marktanalyse Alpha' })).toBeVisible()
  await expect(sessions(page).getByText('Noch keine Sitzungen')).toHaveCount(0)
})

test('a listing without sessions says so once the server has answered', async ({ page }) => {
  await page.route(/\/v1\/agent-session-groups(?:\?.*)?$/, (route) => (
    route.request().method() === 'GET' ? route.fulfill({ json: { data: [] } }) : route.fallback()
  ))
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, (route) => (
    route.request().method() === 'GET' ? route.fulfill({ json: { data: [] } }) : route.fallback()
  ))
  await open(page)
  await expect(sessions(page).getByText('Noch keine Sitzungen')).toBeVisible()
})

test('a listing that failed before the demo does not follow into it', async ({ page }) => {
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, (route) => (
    route.request().method() === 'GET' ? route.fulfill({ body: 'down', status: 503 }) : route.fallback()
  ))
  await open(page)
  const failure = sessions(page).getByText('Der Dienst ist gerade nicht erreichbar. Bitte gleich erneut versuchen.')
  await expect(failure).toBeVisible()
  await enableDemoMode(page)
  await expect(sessions(page).getByRole('button', { exact: true, name: 'Darstellungsstandard' })).toBeVisible()
  await expect(failure).toHaveCount(0)
})

test('the documents stay in the sidebar on every page, and one chosen there opens in the Editor', async ({ page }) => {
  await open(page)
  await enableDemoMode(page)
  await openView(page, 'Editor')
  const row = documents(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT })
  await expect(row).toBeVisible()
  for (const label of ['Ressourcen', 'Vorlagen']) {
    await openView(page, label)
    await expect(row).toBeVisible()
    await expect(sessions(page)).toHaveCount(0)
  }
  await row.click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')
  await expect(page.locator('[data-editor-topbar-title]')).toContainText(DEMO_DOCUMENT.replace(/\.md$/, ''))
})

test('in the phone drawer the documents stand under the areas, and a choice opens the Editor and closes the drawer', async ({ page }) => {
  await open(page)
  await enableDemoMode(page)
  await openView(page, 'Editor')
  await openView(page, 'Ressourcen')
  await page.setViewportSize({ height: 844, width: 390 })
  await page.locator('[data-frame-corner] button').first().click()
  const drawer = page.locator('[data-frame-drawer]')
  await drawer.getByRole('complementary', { name: 'Dokumente' }).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  await expect(drawer).toHaveCount(0)
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')
  await expect(page.locator('[data-editor-topbar-title]').filter({ visible: true })).toContainText(DEMO_DOCUMENT.replace(/\.md$/, ''))
})
