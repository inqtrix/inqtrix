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
  for (const session of SESSIONS) {
    await page.route('**/v1/agent-sessions/' + session.id, (route) =>
      route.request().method() === 'GET'
        ? route.fulfill({ json: { ...session, items_json: '{}' } })
        : route.fallback())
  }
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

async function localAuth(page: Page) {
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
}

async function enableAgent(page: Page) {
  await installBackendFreeDiscoveryRoutes(page, { features: { agent_kernel: true } })
  await localAuth(page)
  await page.route('**/v1/agent-sessions/*/artifacts*', (route) => route.fulfill({ json: { data: [] } }))
  await page.route('**/api/auth/session', (route) =>
    route.fulfill({ json: { authenticated: true, user: { id: 'reader', role: 'user' } } }))
  await page.route('**/v1/events/stream?*', (route) =>
    route.fulfill({ body: ': connected\n\n', contentType: 'text/event-stream' }))
}

for (const shared of [true, false]) {
  test(`leaving the page closes the ${shared ? 'shared' : 'direct'} event stream unless cached`, async ({ page }) => {
    await enableAgent(page)
    const path = shared ? '/v1/events/stream' : '/v1/user/events'
    await page.addInitScript(({ path, shared }) => {
      if (!shared) Object.defineProperty(navigator, 'locks', { value: undefined })
      const fetch = window.fetch
      window.fetch = (input, init) => {
        const url = input instanceof Request ? input.url : String(input)
        if (new URL(url, location.href).pathname !== path) return fetch(input, init)
        const signal = init?.signal ?? (input instanceof Request ? input.signal : null)
        if (!signal) throw new Error('The event stream needs a cancellation signal')
        document.documentElement.dataset.stream = 'open'
        return new Promise<Response>((_, reject) => {
          signal.addEventListener('abort', () => {
            document.documentElement.dataset.stream = 'closed'
            reject(signal.reason)
          }, { once: true })
        })
      }
    }, { path, shared })
    await open(page)
    const html = page.locator('html')
    await expect(html).toHaveAttribute('data-stream', 'open')
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pagehide', { persisted: true })))
    await expect(html).toHaveAttribute('data-stream', 'open')
    await page.evaluate(() => window.dispatchEvent(new PageTransitionEvent('pagehide')))
    await expect(html).toHaveAttribute('data-stream', 'closed')
  })
}

test('a refused start keeps the draft and names the retry interval without sending twice', async ({ page }, testInfo) => {
  await enableAgent(page)
  const session = SESSIONS[0]
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, route => route.fulfill({ json: { data: [session] } }))
  let attempts = 0
  await page.route('**/v1/runs', route => {
    attempts += 1
    return route.fulfill({
      status: 429, headers: { 'Retry-After': '11' },
      json: { error: { message: 'Rejected.', type: 'rate_limit_error', reason: 'per_user_limit' } },
    })
  })
  await open(page)
  await sessions(page).getByRole('button', { exact: true, name: session.title }).click()
  const draft = page.getByTestId('agent-composer-input').getByRole('textbox')
  const question = 'Was ist bei der Übernahme zu beachten?'
  await draft.fill(question)
  await draft.press('Enter')
  await expect(page.getByTestId('agent-submit-error')).toContainText('Dein Limit für gleichzeitige Aufträge ist erreicht. Bitte frühestens in 11 s erneut versuchen.')
  await expect(draft).toContainText(question)
  await expect(page.getByTestId('agent-run-status')).toHaveCount(0)
  expect(attempts).toBe(1)
  await page.screenshot({ animations: 'disabled', path: testInfo.outputPath('admission.png') })
})

async function lateSend(page: Page, replace: boolean) {
  await enableAgent(page)
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, (route) => route.fulfill({ json: { data: SESSIONS } }))
  let finish!: () => void
  const held = new Promise<void>((resolve) => { finish = resolve })
  const run = 'run-with-delayed-confirmation'
  await page.route('**/v1/runs/' + run + '/**', (route) => route.fulfill({ json: { data: [] } }))
  await page.route('**/v1/runs', async (route) => {
    await held
    await route.fulfill({ status: 202, json: {
      access: { mode: 'owner' }, agent_overrides: {}, created_at: 1_795_100_200, elapsed_seconds: 1,
      events_url: '/v1/runs/' + run + '/events', finished_at: 1_795_100_201, mode: 'agent_kernel',
      question: 'For the first session', run_id: run, session_id: SESSIONS[0].id, snapshot: {},
      stack: 'fixture', started_at: 1_795_100_200, status: 'cancelled',
    } })
  })
  await open(page)
  const pick = (index: number) => sessions(page).getByRole('button', { exact: true, name: SESSIONS[index].title }).click()
  await pick(0)
  const input = page.getByTestId('agent-composer-input').getByRole('textbox')
  await input.fill('For the first session')
  const request = page.waitForRequest((req) => req.method() === 'POST' && req.url().endsWith('/v1/runs'))
  await input.press('Enter')
  expect((await request).postDataJSON().session_id).toBe(SESSIONS[0].id)
  await pick(1)
  await expect(page.getByRole('button', { name: 'Zum Entwurf' })).toBeVisible()
  if (replace) {
    await page.getByRole('button', { name: 'Entwurf verwerfen' }).click()
    await input.fill('The next draft')
  }
  const receipt = page.waitForResponse((response) => response.url().endsWith('/v1/runs'))
  finish()
  await receipt
  await expect(page.getByRole('button', { name: 'Zum Entwurf' })).toHaveCount(0)
  await expect(input).toHaveText(replace ? 'The next draft' : '')
  // Check again after the desk has consumed the response and changed views.
  await openView(page, 'Ressourcen')
  await openView(page, 'Agent Desk')
  await expect(page.getByRole('heading', { name: SESSIONS[1].title, exact: true })).toBeVisible()
  await expect(input).toHaveText(replace ? 'The next draft' : '')
}

test('a late send cannot clear the new conversation or take back the selection', async ({ page }) => {
  await lateSend(page, true)
})

test('the accepted text cannot reappear in another editor after its own editor unmounts', async ({ page }) => {
  await lateSend(page, false)
})

test('an empty refresh retires the last session without autosaving it or sending its draft', async ({ page }) => {
  await enableAgent(page)
  let listed = SESSIONS.slice(0, 1)
  const writes: string[] = []
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, (route) => route.fulfill({ json: { data: listed } }))
  await page.route('**/v1/agent-sessions/agent-session-alpha', (route) => {
    if (route.request().method() !== 'GET') writes.push(route.request().method())
    return route.fulfill({ json: { ...SESSIONS[0], items_json: '{}' } })
  })
  await open(page)
  const row = sessions(page).getByRole('button', { exact: true, name: 'Marktanalyse Alpha' })
  await row.click()
  const input = page.getByTestId('agent-composer-input').getByRole('textbox')
  await input.fill('For my first conversation')
  await openView(page, 'Ressourcen')
  listed = []
  await openView(page, 'Agent Desk')
  await expect(row).toHaveCount(0)
  await expect(page.getByText('For my first conversation', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Zum Entwurf' })).toHaveCount(0)
  await expect(page.getByTestId('agent-submit')).toHaveCount(0)
  await page.evaluate(() => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' })
    document.dispatchEvent(new Event('visibilitychange'))
  })
  await page.getByRole('button', { name: 'Entwurf verwerfen' }).click()
  await expect(input).toHaveText('')
  expect(writes).toEqual([])
})

test('returning to the signed-in tab lists a session created elsewhere without a reload', async ({ page }) => {
  await localAuth(page)
  let probes = 0
  await page.route('**/api/auth/session', (route) => {
    probes += 1
    return route.fulfill({ json: { authenticated: true, user: { id: 'reader', role: 'user' } } })
  })
  await page.route('**/v1/agent-sessions/agent-session-alpha', (route) =>
    route.fulfill({ json: { ...SESSIONS[0], items_json: [] } }))
  await page.route('**/v1/events/stream?*', (route) => route.fulfill({
    body: ': connected\n\n', contentType: 'text/event-stream',
  }))
  let listed = SESSIONS.slice(0, 1)
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, (route) => route.fulfill({ json: { data: listed } }))
  await open(page)
  const row = (name: string) => sessions(page).getByRole('button', { exact: true, name })
  await expect(row('Marktanalyse Alpha')).toBeVisible()
  await expect(row('Vertragsprüfung Beta')).toHaveCount(0)
  const before = probes
  listed = SESSIONS
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect.poll(() => probes).toBeGreaterThan(before)
  await expect(row('Vertragsprüfung Beta')).toBeVisible()
  await expect(row('Marktanalyse Alpha')).toBeVisible()
})

test('the shell asks for the sessions only once someone is signed in', async ({ page }) => {
  // On the sign-in page the shell listed the sessions and their folders
  // already, and the server answered both with 401 before anyone signed in.
  const asked: string[] = []
  page.on('request', (request) => {
    const { pathname } = new URL(request.url())
    if (/^\/v1\/agent-session(?:s|-groups)$/.test(pathname)) asked.push(pathname)
  })
  await localAuth(page)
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


const assignmentSetup = {
  default_mode: 'agent_kernel', autonomy_modes: ['strict', 'balanced'], default_autonomy: 'balanced',
  default_tier: 'standard',
  tiers: [
    { id: 'standard', available: true, default_effort: 'medium', verify: 'labels', clarification_rounds: 1,
      limits: { limits: { model_calls: 30, tool_calls: 30 }, ceilings: { model_calls: 60, tool_calls: 60 } } },
    { id: 'gruendlich', available: true, default_effort: 'medium', verify: 'standard', clarification_rounds: 1,
      limits: { limits: { model_calls: 90, tool_calls: 30 }, ceilings: { model_calls: 120, tool_calls: 60 } } },
  ],
}

test('the agent falls back visibly from a retired model and respects a reduced research maximum', async ({ page }) => {
  await enableAgent(page)
  const session = { ...SESSIONS[0], items_json: JSON.stringify({ model_selection: { model: 'retired' } }) }
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, route => route.fulfill({ json: { data: [session] } }))
  await page.route('**/v1/agent-sessions/' + session.id, route => route.fulfill({ json: session }))
  await page.route('**/v1/stacks', route => route.fulfill({ json: {
    default: 'anthropic_perplexity',
    stacks: [{ name: 'anthropic_perplexity', description: '', llm: 'fixture', ready: true, search: 'fixture',
      models: { models_catalog: [{ model_id: 'current', card: null }] } }],
  } }))
  await page.route('**/v1/capabilities', route => route.fulfill({ json: {
    algorithms: [], features: { agent_kernel: true },
    agent: { ...assignmentSetup, tiers: assignmentSetup.tiers.map(row => ({ ...row, available: row.id === 'standard' })) },
  } }))
  await open(page)
  await expect(sessions(page).getByRole('button', { exact: true, name: session.title })).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('.agent-model-trigger')).toContainText('Auto')
  await expect(page.getByText(/Auswahl auf Auto zurückgesetzt/)).toBeVisible()
  const reason = 'Deep Research benötigt mindestens die Stufe „Gründlich“.'
  await expect(page.getByText(reason)).toBeVisible()
  await openView(page, 'Deep Research')
  await expect(page.locator('[data-research-new]')).toBeDisabled()
  await expect(page.getByText(reason)).toBeVisible()
})

test('leaving a stopped research aborts its delayed question and preserves the conversation draft', async ({ page }) => {
  await enableAgent(page)
  const [report, chat] = SESSIONS
  const research = { ...report, items_json: JSON.stringify({ kind: 'deep-research' }) }
  const run = {
    access: { mode: 'owner' }, agent_overrides: { tier: 'gruendlich' }, created_at: report.created_at,
    elapsed_seconds: 1, mode: 'agent_kernel', kind: 'agent', question: 'Marktanalyse', question_clipped: true,
    run_id: 'run-stopped', session_id: report.id, snapshot: {}, stack: 'fixture', status: 'cancelled',
  }
  await page.route('**/v1/capabilities', route => route.fulfill({ json: {
    algorithms: [], features: { agent_kernel: true }, agent: assignmentSetup,
  } }))
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, route => route.fulfill({ json: { data: [research, chat] } }))
  for (const row of [research, { ...chat, items_json: '{}' }]) {
    await page.route('**/v1/agent-sessions/' + row.id, route => route.fulfill({ json: row }))
  }
  await page.route('**/v1/runs?*', route => route.fulfill({ json: { data: [run], next_cursor: null } }))
  await page.route('**/v1/runs/run-stopped/**', route => route.fulfill({ json: { data: [] } }))
  await open(page)
  await openView(page, 'Deep Research')
  await page.locator('[data-research-group] [data-card]').first().click()
  const restart = page.locator('[data-research-restart]')
  await expect(restart).toBeEnabled()
  const url = '**/v1/runs/run-stopped'
  let release!: () => void
  const wait = new Promise<void>(resolve => { release = resolve })
  await page.route(url, async route => {
    await wait
    await route.fulfill({ json: { ...run, question_full: 'Marktanalyse für das nächste Jahr' } })
  })
  const pending = page.waitForRequest(url)
  const cancelled = page.waitForEvent('requestfailed', { predicate: r => r.url().endsWith('/runs/run-stopped') })
  await restart.click()
  await pending
  await openView(page, 'Agent Desk')
  const editor = page.getByTestId('agent-composer-input').getByRole('textbox')
  await editor.fill('Mein neuer Entwurf')
  release()
  await cancelled
  await expect(editor).toContainText('Mein neuer Entwurf')
  await expect(page.locator('[data-workspace-view]')).toHaveAttribute('data-workspace-view', 'agent')
})

async function inputSession(page: Page, lost: 'request' | 'response' | 'late' | 'conflict' | 'updated' | 'confirmed-error' | 'late-read') {
  await enableAgent(page)
  const item = SESSIONS[0]
  const workspaces = new Set<string>()
  const target = 'run-current'
  const started = Date.now() / 1000
  let release!: () => void
  let confirmRead!: () => void
  const reading = new Promise<void>((resolve) => { confirmRead = resolve })
  const delayed = new Promise<void>((resolve) => { release = resolve })
  const posts: Record<string, unknown>[] = []
  const rows: Record<string, unknown>[] = []
  await page.route('**/v1/capabilities', (route) => route.fulfill({ json: {
    algorithms: [], features: { agent_kernel: true },
    agent: {
      ...assignmentSetup,
      inputs: { max_messages: 1, max_message_bytes: 24, max_total_bytes: 24, max_sources: 1, max_followup_characters: 16 },
    },
  } }))
  await page.route('**/v1/runs?*', (route) => route.fulfill({ json: { data: [{
    access: { mode: 'owner' }, agent_overrides: {}, created_at: started, elapsed_seconds: 1,
    events_url: '/v1/runs/' + target + '/events', mode: 'agent_kernel', kind: 'agent',
    question: 'Prüfe den Vertrag', run_id: target, session_id: item.id, snapshot: {},
    stack: 'fixture', started_at: started, status: 'running',
  }], next_cursor: null } }))
  await page.route('**/v1/runs/' + target + '/**', (route) => route.fulfill({ json: { data: [] } }))
  await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, (route) => route.fulfill({ json: { data: [item] } }))
  await page.route('**/v1/agent-sessions/' + item.id, (route) => route.fulfill({ json: { ...item, items_json: '{}' } }))
  await page.route('**/v1/agent-sessions/*/inputs*', async (route) => {
    workspaces.add(route.request().headers()['x-inqtrix-workspace-id'])
    if (route.request().method() === 'GET') {
      if (lost === 'late-read' && rows.length) {
        confirmRead()
        await delayed
      }
      return route.fulfill({ json: { data: rows, remaining: null, has_more: false } })
    }
    const body = route.request().postDataJSON()
    posts.push(body)
    if (posts.length === 1 && (lost === 'request' || lost === 'conflict')) return route.abort('failed')
    if (lost === 'conflict') return route.fulfill({ status: 409, json: { error: { type: 'input_conflict', message: 'Conflict' } } })
    if (lost === 'late') await delayed
    rows.push({ ...body, input_id: 'inp_a', sequence: 1, session_id: item.id,
      state: 'pending', hold_reason: null, followup_run_id: null })
    if (lost === 'updated' || lost === 'confirmed-error') {
      const stale = { ...rows[0] }
      rows[0].state = 'consumed'
      await delayed
      if (lost === 'confirmed-error') return route.abort('failed')
      return route.fulfill({ json: stale })
    }
    if (lost === 'late-read') {
      const earlier = { ...rows[0] }
      rows[0].state = 'consumed'
      await reading
      await route.fulfill({ json: earlier })
      return
    }
    if (lost === 'response') return route.abort('failed')
    return route.fulfill({ json: rows[0] })
  })
  await open(page)
  await sessions(page).getByRole('button', { name: item.title + ' Laufend', exact: true }).click()
  const editor = page.getByTestId('agent-composer-input').getByRole('textbox')
  await expect(page.getByText('Hinweis geben …', { exact: true })).toBeVisible()
  return { editor, release, workspaces, posts, rows, target }
}

test('an unconfirmed send survives a reload and uses the same key only on deliberate retry', async ({ page }, testInfo) => {
  const { editor, workspaces, posts, target } = await inputSession(page, 'request')
  await editor.fill('Ä'.repeat(13))
  await expect(page.getByTestId('agent-input-guidance')).toContainText('24 Byte')
  await expect(page.getByTestId('agent-submit')).toBeDisabled()
  await editor.press('ControlOrMeta+a')
  await page.keyboard.type('Frist beachten')
  await expect(editor).toHaveText('Frist beachten')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await expect(page.getByText(/Sendung unbestätigt/)).toBeVisible()
  const saved = () => page.evaluate(() => Object.keys(sessionStorage).filter((key) => key.startsWith('inqtrix-agent-input:')))
  const keys = await saved()
  expect(keys).toHaveLength(1)
  await page.reload()
  await expect(page.getByText('Hinweis geben …', { exact: true })).toBeVisible()
  expect(workspaces.size).toBe(1)
  expect(await saved()).toEqual(keys)
  await expect(page.getByText(/Sendung unbestätigt/)).toBeVisible()
  expect(posts).toHaveLength(1)
  await page.getByRole('alert').getByRole('button', { name: 'Erneut versuchen' }).click()
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Gespeichert')
  expect(posts).toHaveLength(2)
  expect(posts[0]).toEqual(posts[1])
  expect(posts[0]).toMatchObject({ target_run_id: target, text: 'Frist beachten', delivery: 'next_step' })
  await editor.fill('Weiter')
  await expect(page.getByTestId('agent-input-guidance')).toContainText('Nachrichtenlimit erreicht (1)')
  await expect(page.getByTestId('agent-submit')).toBeDisabled()
  await expect(page.getByTestId('agent-input-receipt')).toHaveCSS('opacity', '1')
  await page.screenshot({ path: testInfo.outputPath('limit.png') })
})


test('finding the stored receipt after a lost response never issues another request', async ({ page }) => {
  const { editor, posts, rows } = await inputSession(page, 'response')
  await editor.fill('Gespeicherte Notiz')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await expect(page.getByText(/Sendung unbestätigt/)).toBeVisible()
  rows[0].state = 'consumed'
  await page.reload()
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Übernommen')
  await expect(page.getByText(/Sendung unbestätigt/)).toHaveCount(0)
  expect(posts).toHaveLength(1)
  expect(await page.evaluate(() => Object.keys(sessionStorage).filter((key) => key.startsWith('inqtrix-agent-input:')))).toHaveLength(0)
})

test('a late receipt only clears the draft version sent and a queued order carries the choices', async ({ page }) => {
  const { editor, posts, release } = await inputSession(page, 'late')
  await editor.click()
  await page.keyboard.type('/followup')
  await page.getByRole('button', { name: /^\/followup/ }).click()
  await expect(editor.locator('[data-command-pill-kind="followup"]')).toHaveCount(1)
  expect(posts).toHaveLength(0)
  await page.keyboard.type('Teil zwei')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await expect.poll(() => posts.length).toBe(1)
  await editor.fill('Neuer Entwurf')
  release()
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Teil zwei')
  await expect(editor).toHaveText('Neuer Entwurf')
  expect(posts[0]).toMatchObject({ text: 'Teil zwei', delivery: 'next_turn', options: { autonomy: 'balanced', ui_language: 'de' } })
})

test('a retry in the same editor clears only the unchanged submitted text', async ({ page }) => {
  const { editor, posts } = await inputSession(page, 'request')
  await editor.fill('Frist beachten')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await page.getByRole('alert').getByRole('button', { name: 'Erneut versuchen' }).click()
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Gespeichert')
  expect(posts[0]).toEqual(posts[1])
  await expect(editor).toHaveText('')
})


test('a refused retry after a reload leaves the original send visible', async ({ page }) => {
  const { editor, posts } = await inputSession(page, 'conflict')
  await editor.fill('Wichtiger Entwurf')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await expect(page.getByText(/Sendung unbestätigt/)).toBeVisible()
  await page.reload()
  const retry = page.getByRole('alert').getByRole('button', { name: 'Erneut versuchen' })
  await retry.click()
  await expect.poll(() => posts.length).toBe(2)
  await expect(retry).toBeEnabled()
  await expect(page.getByRole('alert')).toContainText('Wichtiger Entwurf')
  await expect(page.getByRole('alert')).toContainText('Senden nicht möglich')
})

test('a late receipt consumes the checkpoint of its own follow-up just once', async ({ page }) => {
  const { editor, posts, release } = await inputSession(page, 'late')
  async function configureOrder() {
    await editor.click()
    await page.keyboard.type('/followup')
    await page.getByRole('button', { name: /^\/followup/ }).click()
    await page.locator('.agent-run-setup-trigger').click()
    await page.getByRole('menuitem', { name: /Lauf-Übersicht/ }).click()
    await page.getByRole('menuitem', { name: /Vor weiteren Aufrufen fragen/ }).click()
  }
  await configureOrder()
  const choice = page.getByRole('combobox', { name: 'Vor weiteren Aufrufen fragen' })
  await choice.click()
  await page.getByRole('option', { name: 'Modellaufrufe' }).click()
  await page.getByRole('textbox', { name: 'Früherer Rückfragepunkt' }).fill('12')
  await page.getByRole('button', { name: 'Übernehmen', exact: true }).click()
  await editor.click()
  await page.keyboard.type('Teil zwei')
  await editor.press('Enter')
  await expect.poll(() => posts.length).toBe(1)
  expect(posts[0]).toMatchObject({ delivery: 'next_turn', options: {
    agent_overrides: { tier: 'standard', budget_checkpoint: { meter: 'model_calls', value: 12 } },
  } })
  await openView(page, 'Ressourcen')
  release()
  await openView(page, 'Agent Desk')
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Teil zwei')
  await expect(editor).toHaveText('')
  await configureOrder()
  await expect(choice).toContainText('Vorgabe der Stufe')
})

test('an accepted send during a view switch retires only its own draft', async ({ page }) => {
  const { editor, posts, release } = await inputSession(page, 'late')
  await editor.fill('Entwurf unterwegs')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await expect.poll(() => posts.length).toBe(1)
  await openView(page, 'Ressourcen')
  release()
  await openView(page, 'Agent Desk')
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Entwurf unterwegs')
  await expect(editor).toHaveText('')
})

test('a visible consumption survives an earlier response arriving late', async ({ page }) => {
  const { editor, rows, release } = await inputSession(page, 'updated')
  await editor.fill('Verzögerte Antwort')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await expect.poll(() => rows.length).toBe(1)
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Übernommen')
  release()
  await expect(editor).toHaveText('')
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Übernommen')
  await expect(page.getByRole('button', { name: 'Zurückziehen' })).toHaveCount(0)
})


test('a late network error cannot undo a verified receipt', async ({ page }) => {
  const { editor, rows, release } = await inputSession(page, 'confirmed-error')
  await editor.fill('Schon bestätigt')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await expect.poll(() => rows.length).toBe(1)
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Übernommen')
  const failed = page.waitForEvent('requestfailed', { predicate: r => r.method() === 'POST' && r.url().endsWith('/inputs') })
  release()
  await failed
  await expect(editor).toHaveText('')
  await editor.fill('Weiter')
  await expect(page.getByTestId('agent-input-guidance')).toContainText('Nachrichtenlimit')
  await expect(page.getByText(/Sendung unbestätigt/)).toHaveCount(0)
})


test('an in-flight refresh can deliver the newer state after the first receipt', async ({ page }) => {
  const { editor, rows, release } = await inputSession(page, 'late-read')
  await editor.fill('Schon bestätigt')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await expect.poll(() => rows.length).toBe(1)
  await page.evaluate(() => window.dispatchEvent(new Event('focus')))
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Gespeichert')
  release()
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Übernommen')
})


test('a blocked tab store warns before send and the live request survives a view switch', async ({ page }) => {
  await page.addInitScript(() => {
    Object.defineProperty(window, 'sessionStorage', { get() { throw new Error('Storage disabled') } })
  })
  const { editor, posts } = await inputSession(page, 'request')
  await editor.fill('Wichtige Frist')
  await expect(page.getByText(/Geplante Werkzeuge/)).toBeVisible()
  await expect(page.getByText('Dieser Tab kann die Sendung beim Neuladen verlieren.')).toBeVisible()
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await editor.press('Enter')
  await expect(page.getByText(/Sendung unbestätigt/)).toBeVisible()
  await openView(page, 'Ressourcen')
  await openView(page, 'Agent Desk')
  await expect(page.getByRole('alert')).toContainText('Wichtige Frist')
  await page.getByRole('alert').getByRole('button', { name: 'Erneut versuchen' }).click()
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Wichtige Frist')
  expect(posts[0]).toEqual(posts[1])
})

test('a second tab sees withdrawal below the insertion cursor without changing its own draft', async ({ page }) => {
  const first = await inputSession(page, 'late')
  const other = await page.context().newPage()
  try {
    await other.addInitScript(() => { localStorage.setItem('inqtrix.researchDesk.locale', 'de') })
    const second = await inputSession(other, 'late')
    await second.editor.fill('Eigener Text')
    await page.bringToFront()
    await first.editor.fill('An beide Tabs')
    await expect(page.getByTestId('agent-submit')).toBeEnabled()
    await first.editor.press('Enter')
    first.release()
    await expect(page.getByTestId('agent-input-receipt')).toContainText('Gespeichert')
    second.rows.push(first.rows[0])
    await other.bringToFront()
    await other.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(other.getByTestId('agent-input-receipt')).toContainText('An beide Tabs')
    await page.route('**/v1/agent-sessions/*/inputs/*/cancel', (route) => {
      first.rows[0].state = 'cancelled'
      return route.fulfill({ json: first.rows[0] })
    })
    await page.bringToFront()
    await page.getByRole('button', { name: 'Zurückziehen' }).click()
    await expect(page.getByTestId('agent-input-receipt')).toHaveCount(0)
    await other.bringToFront()
    await other.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(other.getByTestId('agent-input-receipt')).toHaveCount(0)
    await expect(second.editor).toHaveText('Eigener Text')
    expect(second.posts).toHaveLength(0)
  } finally {
    await other.close()
  }
})


test('a pasted follow-up and unselected text never change the delivery of a hint', async ({ page }) => {
  const { editor, posts, release } = await inputSession(page, 'late')
  await editor.click()
  await editor.evaluate((field) => {
    const clipboardData = new DataTransfer()
    clipboardData.setData('text/html', '<span data-command-pill pillkind="followup" pillid="followup" pilllabel="Follow-up"></span><span>Ein Beispiel /followup</span>')
    const paste = new ClipboardEvent('paste', { bubbles: true, cancelable: true })
    Object.defineProperty(paste, 'clipboardData', { value: clipboardData })
    field.dispatchEvent(paste)
  })
  await expect(editor).toContainText('Ein Beispiel /followup')
  await expect(editor.locator('[data-command-pill-kind="followup"]')).toHaveCount(0)
  await editor.press('Escape')
  await expect(page.getByTestId('agent-submit')).toHaveAttribute('aria-label', 'Hinweis senden')
  await editor.press('Enter')
  await expect.poll(() => posts.length).toBe(1)
  release()
  expect(posts[0]).toMatchObject({ text: 'Ein Beispiel /followup', delivery: 'next_step' })
})


test('holding Enter after picking a follow-up does not also submit it', async ({ page }) => {
  const { editor, posts, release } = await inputSession(page, 'late')
  await editor.click()
  await page.keyboard.type('Teil zwei /fol')
  await expect(page.getByTestId('agent-commands')).toBeVisible()
  await page.keyboard.down('Enter')
  try {
    await expect(editor.locator('[data-command-pill-kind="followup"]')).toHaveCount(1)
    await page.keyboard.down('Enter')
  } finally {
    await page.keyboard.up('Enter')
  }
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  expect(posts).toHaveLength(0)
  await editor.press('Enter')
  await expect.poll(() => posts.length).toBe(1)
  release()
  expect(posts[0]).toMatchObject({ text: 'Teil zwei', delivery: 'next_turn' })
})

test('only a primary choice arms a follow-up and removing it keeps the text', async ({ page }) => {
  const { editor, posts, release } = await inputSession(page, 'late')
  await editor.click()
  await page.keyboard.type('Zum Beispiel /fo')
  const option = page.getByRole('button', { name: /^\/followup/ })
  await option.dispatchEvent('mousedown', { button: 2 })
  const chip = editor.locator('[data-command-pill-kind="followup"]')
  await expect(chip).toHaveCount(0)
  await option.click()
  await expect(chip).toHaveCount(1)
  await editor.press('End')
  await editor.press('Backspace')
  await editor.press('Backspace')
  await expect(chip).toHaveCount(0)
  await expect(editor).toContainText('Zum Beispiel')
  await editor.press('Enter')
  await expect.poll(() => posts.length).toBe(1)
  release()
  expect(posts[0]).toMatchObject({ text: 'Zum Beispiel', delivery: 'next_step' })
})
