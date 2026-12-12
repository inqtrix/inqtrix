import { expect, test, type Page, type Route } from '@playwright/test'

import { installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: when a research cannot be deleted yet, because the server is
// still cancelling its run, does the page say so instead of closing as if
// the research were gone? A server with one research the app knows as
// cancelled; the server still runs it, so the delete is refused, the cancel
// is accepted, and the run does not stop within the wait of the delete.

const QUESTION = 'Wie entwickeln sich die Preise für Wärmepumpen in Europa?'
const RUN = 'run-still-cancelling'

function summary(status: 'cancelled' | 'running') {
  return {
    access: { mode: 'owner' },
    agent_overrides: {},
    ...(status === 'running' ? { cancel_requested: true } : {}),
    created_at: 1_795_000_000,
    elapsed_seconds: status === 'running' ? null : 95,
    error: null,
    events_url: `/v1/runs/${RUN}/events`,
    finished_at: status === 'running' ? null : 1_795_000_100,
    mode: 'research',
    question: QUESTION,
    queue_position: null,
    run_id: RUN,
    snapshot: {},
    stack: 'fixture',
    started_at: 1_795_000_005,
    status,
  }
}

async function serveTheRun(page: Page) {
  const json = (route: Route, body: unknown, status = 200) => route.fulfill({
    body: JSON.stringify(body),
    contentType: 'application/json',
    status,
  })
  await page.route('**/v1/runs?*', (route) => json(route, { data: [summary('cancelled')], next_cursor: null }))
  await page.route(new RegExp(`/v1/runs/${RUN}(?:[/?].*)?$`), (route) => {
    const request = route.request()
    const path = new URL(request.url()).pathname
    if (request.method() === 'DELETE') return json(route, { error: { message: 'run is still active', type: 'conflict' } }, 409)
    if (request.method() === 'POST' && path.endsWith('/cancel')) return json(route, summary('running'), 202)
    if (request.method() === 'GET' && path === `/v1/runs/${RUN}`) return json(route, summary('running'))
    return json(route, { error: { message: 'not here', type: 'not_found' } }, 404)
  })
}

test('a research whose run the server still cancels is not deleted, and the page says why', async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await page.clock.install()
  await installBackendFreeDiscoveryRoutes(page)
  await serveTheRun(page)
  await page.setViewportSize({ height: 1_080, width: 1_600 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await openView(page, 'Deep Research')

  const card = page.locator('.inqtrix-research-card-place').filter({ hasText: 'Wärmepumpen' })
  await expect(card).toBeVisible()
  await card.locator('[data-research-more]').click()
  await page.getByRole('menuitem', { name: 'Löschen' }).click()
  await page.getByRole('dialog', { name: 'Recherche löschen?' }).locator('[data-research-delete]').click()

  // The delete waits up to 30 seconds for the cancel, asking the server every
  // two; the clock moves on by one wait at a time, so each question goes out.
  const notice = page.locator('[data-research-delete-blocked]')
  await expect.poll(async () => {
    await page.clock.runFor(2_000)
    return notice.count()
  }, { intervals: [100], timeout: 20_000 }).toBe(1)
  await expect(notice).toHaveText('Der Abbruch läuft noch. Lösche die Recherche noch einmal, sobald er beendet ist.')
  await expect(page.locator('[data-deep-research]')).toBeVisible()
})
