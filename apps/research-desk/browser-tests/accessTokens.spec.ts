import { expect, test, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openSettings, settingsWindow } from './demoApp'

// The question: are a person's access tokens a list like every other list
// of the app, does a row open in place with the facts it has no room for
// and the way to revoke the token, and can a person still create a token
// and copy it once?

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
  await page.setViewportSize({ height: 820, width: 1366 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openSettings(page, 'Zugriffstokens')
})

const list = (page: Page) => settingsWindow(page).locator('[data-access-tokens-list]')
const row = (page: Page, name: string) => list(page).locator('[data-list-row]').filter({ hasText: name })
const nameOf = (page: Page, name: string) => row(page, name).locator('[data-list-name]')
const detail = (page: Page) => list(page).locator('[data-list-expansion]')
const facts = (page: Page, name: string) => row(page, name).getByRole('cell').filter({ hasNot: page.locator('[data-list-name]') })

test('the tokens are a list: a row says what the token may do, when it was last used and when it runs out', async ({ page }) => {
  await expect(list(page).getByRole('columnheader')).toHaveText(['Name', 'Geltungsbereiche', 'Zuletzt verwendet', 'Läuft ab'])
  await expect(list(page).locator('[data-list-row]')).toHaveCount(2)
  await expect(facts(page, 'CI pipeline')).toHaveText(['runs:read, runs:write', '31.12.2025', '02.03.2026'])
  await expect(facts(page, 'Analysis notebook')).toHaveText(['runs:read', '29.12.2025', 'Unbegrenzt'])
  await expect(settingsWindow(page).locator('table')).toHaveCount(0)
})

test('a row opens in place with what it has no column for, and the way to revoke the token', async ({ page }) => {
  await nameOf(page, 'CI pipeline').click()
  await expect(nameOf(page, 'CI pipeline')).toHaveAttribute('aria-expanded', 'true')
  // In the window only the day it was created has no column.
  await expect(detail(page).locator('[data-token-fact]').filter({ visible: true })).toHaveText(['Erstellt02.12.2025'])
  await expect(detail(page).getByRole('button')).toHaveText(['Widerrufen'])
  await expect(settingsWindow(page).locator('[data-sheet]')).toHaveCount(0)
  // Another row takes its place; the same row closes it.
  await nameOf(page, 'Analysis notebook').click()
  await expect(detail(page)).toHaveCount(1)
  await expect(nameOf(page, 'CI pipeline')).toHaveAttribute('aria-expanded', 'false')
  await nameOf(page, 'Analysis notebook').click()
  await expect(detail(page)).toHaveCount(0)
})

test('the open row revokes its token, after asking', async ({ page }) => {
  await nameOf(page, 'Analysis notebook').click()
  await detail(page).getByRole('button', { name: 'Widerrufen' }).click()
  const ask = page.getByRole('dialog', { name: 'Token widerrufen' })
  await expect(ask).toContainText('„Analysis notebook“ wird sofort ungültig.')
  // Saying no keeps the token and its open row.
  await ask.getByRole('button', { name: 'Abbrechen' }).last().click()
  await expect(ask).toHaveCount(0)
  await expect(row(page, 'Analysis notebook')).toBeVisible()
  await detail(page).getByRole('button', { name: 'Widerrufen' }).click()
  await ask.getByRole('button', { name: 'Widerrufen' }).click()
  // The token is gone, and what its row showed with it.
  await expect(row(page, 'Analysis notebook')).toHaveCount(0)
  await expect(detail(page)).toHaveCount(0)
  await expect(list(page).locator('[data-list-row]')).toHaveCount(1)
})

test('a new token shows once, to be copied, and then stands in the list', async ({ page }) => {
  await settingsWindow(page).getByRole('button', { name: 'Token erstellen' }).click()
  const create = page.getByRole('dialog', { name: 'Zugriffstoken erstellen' })
  await create.getByLabel('Name').fill('Nachtlauf')
  await create.getByRole('button', { name: 'Erstellen' }).click()
  const shown = page.getByRole('dialog', { name: 'Token erstellt' })
  await expect(shown.locator('code')).not.toBeEmpty()
  // The dialog's cross carries the same name; the button of its foot is meant.
  await shown.getByRole('button', { name: 'Fertig' }).last().click()
  await expect(shown).toHaveCount(0)
  await expect(row(page, 'Nachtlauf')).toBeVisible()
})

test('on a phone a row shows the name and when the token runs out, and the open row the rest', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(list(page).getByRole('columnheader').filter({ visible: true })).toHaveText(['Name', 'Läuft ab'])
  await nameOf(page, 'CI pipeline').click()
  await expect(detail(page).locator('[data-token-fact]').filter({ visible: true }))
    .toHaveText(['Geltungsbereicheruns:read, runs:write', 'Erstellt02.12.2025', 'Zuletzt verwendet31.12.2025'])
  const fits = await detail(page).evaluate((element) => {
    const box = element.getBoundingClientRect()
    return [...element.querySelectorAll('button, [data-token-fact]')].every((part) => {
      const inner = part.getBoundingClientRect()
      return inner.width === 0 || (inner.left >= box.left - 1 && inner.right <= box.right + 1)
    }) && document.documentElement.scrollWidth <= window.innerWidth
  })
  expect(fits).toBe(true)
})
