import { expect, test, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: does a person who has left the resources still see that
// something goes on there, does it go on meanwhile, and do they find the
// way back? And is the app quiet while nothing goes on?

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.clear()
    window.sessionStorage.clear()
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 900, width: 1440 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
})

const row = (page: Page) => page.locator('[data-frame-activity-row]')
const resources = (page: Page) => page.locator('[data-resources]')

/** The one thing to do next in the sheet of the open index. */
const main = (page: Page) => resources(page).locator('[data-sheet="index"] [data-index-main]')

/** Opens the sheet of an index of the demo's knowledge from its card. */
async function openIndex(page: Page, name: string) {
  await openView(page, 'Ressourcen')
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  await expect(resources(page).locator('[data-knowledge]')).toBeVisible()
  await resources(page).locator('[data-knowledge-card]').filter({ hasText: name }).click()
  await expect(resources(page).locator('[data-sheet="index"]').getByRole('heading', { level: 2 })).toHaveText(name)
}

test('the sidebar says nothing while nothing goes on, on any page', async ({ page }) => {
  await expect(page.locator('[data-frame-account]')).toBeVisible()
  await expect(row(page)).toHaveCount(0)
  await openView(page, 'Ressourcen')
  await expect(resources(page)).toBeVisible()
  // The demo starts at rest: one file waits for its index, none is built.
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  await expect(resources(page).locator('[data-knowledge-cards]')).toBeVisible()
  await expect(row(page)).toHaveCount(0)
})

test('a build that a person starts goes on while they are elsewhere, and the sidebar says so', async ({ page }) => {
  // The larger index: one file waits to be taken in; after that the whole
  // index is built anew, 51 files, one per tick, so that there is time to look.
  await openIndex(page, 'EU-Recht')
  await expect(main(page)).toHaveText('1 Datei aufnehmen')
  await main(page).click()
  await expect(row(page)).toHaveText('1 Vorgang läuft')
  await expect(row(page)).toHaveCount(0, { timeout: 15_000 })
  await expect(main(page)).toHaveText('Neu aufbauen')
  await main(page).click()
  await expect(row(page)).toHaveText('1 Vorgang läuft')
  // A second build counts too, and no longer once it is done.
  await openIndex(page, 'Anbieter-Wissen')
  await expect(main(page)).toHaveText('Neu aufbauen')
  await main(page).click()
  await expect(row(page)).toHaveText('2 Vorgänge laufen')
  await expect(row(page)).toHaveText('1 Vorgang läuft', { timeout: 15_000 })
  // The row stands above the account.
  const places = await page.evaluate(() => ({
    account: document.querySelector('[data-frame-account]')!.getBoundingClientRect().top,
    row: document.querySelector('[data-frame-activity-row]')!.getBoundingClientRect().bottom,
  }))
  expect(places.row).toBeLessThanOrEqual(places.account)

  // Elsewhere the row stays, and its list names what it counts.
  await openView(page, 'Vorlagen')
  await expect(page.locator('[data-templates]')).toBeVisible()
  await expect(row(page)).toHaveText('1 Vorgang läuft')
  await row(page).click()
  const entries = page.getByRole('menu').locator('[data-frame-activity-entry]')
  await expect(entries).toHaveText(['EU-RechtIndex wird aufgebaut'])

  // The entry leads back to the resources, where the build is still at work.
  await entries.first().click()
  await expect(resources(page)).toBeVisible()
  await expect(page.getByRole('menu')).toHaveCount(0)
  await expect(row(page)).toHaveText('1 Vorgang läuft')
})

test('the row goes when the last job is done', async ({ page }) => {
  // The small index: three files, done within a few seconds, and the
  // person is elsewhere meanwhile.
  await openIndex(page, 'Anbieter-Wissen')
  await expect(main(page)).toHaveText('Neu aufbauen')
  await main(page).click()
  await expect(row(page)).toHaveText('1 Vorgang läuft')
  await openView(page, 'Vorlagen')
  await expect(row(page)).toHaveText('1 Vorgang läuft')
  await expect(row(page)).toHaveCount(0, { timeout: 15_000 })
  // Back in the knowledge the index is up to date, not waiting where it was left.
  await openIndex(page, 'Anbieter-Wissen')
  await expect(main(page)).toHaveText('Neu aufbauen')
  await expect(main(page)).toBeEnabled()
  await expect(row(page)).toHaveCount(0)
})

test('on a phone the drawer says it too', async ({ page }) => {
  await openIndex(page, 'Anbieter-Wissen')
  await expect(main(page)).toHaveText('Neu aufbauen')
  await main(page).click()
  await expect(row(page)).toHaveText('1 Vorgang läuft')
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(row(page)).toHaveCount(0)
  await page.getByRole('button', { name: 'Seitenleiste einblenden' }).first().click()
  await expect(row(page)).toHaveText('1 Vorgang läuft')
  // It goes there as well once the build is done.
  await expect(row(page)).toHaveCount(0, { timeout: 15_000 })
})
