import { expect, test, type Locator, type Page } from '@playwright/test'

import { closeSettings, enableDemoMode, installBackendFreeDiscoveryRoutes, openAccountMenu, settingsWindow } from './demoApp'

// The question: does the account's menu stand within the sidebar on the
// sidebar's grid and follow its width, offer theme and language as switches
// that keep it open, lead to the settings, tell no status, and answer the
// keyboard, on desktop and in the phone's drawer?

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

/** Opens the app. Each test opens it itself, so a test can change the
 * server's answers first instead of reloading a page that is still busy. */
async function open(page: Page) {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(trigger(page)).toBeVisible()
}

function trigger(page: Page): Locator {
  return page.locator('[data-account-trigger]:visible')
}

function menu(page: Page): Locator {
  return page.getByRole('menu')
}

type Box = { bottom: number; centerX: number; left: number; right: number; top: number }

async function boxOf(locator: Locator): Promise<Box> {
  return locator.evaluate((element) => {
    const box = element.getBoundingClientRect()
    return { bottom: box.bottom, centerX: box.left + box.width / 2, left: box.left, right: box.right, top: box.top }
  })
}

/** Waits until the menu has grown in: measured while it opens, it is still
 * scaled down around its corner. */
async function settled(page: Page) {
  await menu(page).evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)))
}

/** The menu reaches 4 px past the account's row on either side and ends
 * 4 px above it; its entries stand exactly over the row. */
async function expectOnTheAccountsRow(page: Page) {
  await settled(page)
  const row = await boxOf(trigger(page))
  const card = await boxOf(menu(page))
  expect(card.left).toBeCloseTo(row.left - 4, 0)
  expect(card.right).toBeCloseTo(row.right + 4, 0)
  expect(card.bottom).toBeCloseTo(row.top - 4, 0)
  const entry = await boxOf(menu(page).getByRole('menuitem', { name: 'Einstellungen' }))
  expect(entry.left).toBeCloseTo(row.left, 0)
  expect(entry.right).toBeCloseTo(row.right, 0)
  // The tiles of the library's places share that width between them.
  const tiles = menu(page).locator('[data-account-place]')
  expect((await boxOf(tiles.first())).left).toBeCloseTo(row.left, 0)
  expect((await boxOf(tiles.last())).right).toBeCloseTo(row.right, 0)
}

test('the menu stands within the sidebar on its grid and follows its width', async ({ page }) => {
  await open(page)
  const panel = page.locator('.inqtrix-frame-panel')
  const sidebar = await boxOf(panel)
  const account = await boxOf(trigger(page))
  // The account's row stands 8 px within the sidebar, like every row.
  expect(account.left).toBeCloseTo(sidebar.left + 8, 0)
  expect(account.right).toBeCloseTo(sidebar.right - 8, 0)

  await openAccountMenu(page)
  await expectOnTheAccountsRow(page)
  // Icon and name of an entry stand where the sidebar's rows have theirs.
  const settings = menu(page).getByRole('menuitem', { name: 'Einstellungen' })
  const resources = page.locator('[data-frame-areas]').getByRole('button', { exact: true, name: 'Ressourcen' })
  expect((await boxOf(settings.locator('svg'))).centerX).toBeCloseTo((await boxOf(resources.locator('svg'))).centerX, 0)
  expect((await boxOf(settings.locator('span').first())).left)
    .toBeCloseTo((await boxOf(resources.locator('span'))).left, 0)
  await page.keyboard.press('Escape')
  await expect(menu(page)).toHaveCount(0)

  // Pulled to its widest, the sidebar takes the menu along.
  await page.getByRole('separator', { name: 'Breite der Seitenleiste anpassen' }).focus()
  await page.keyboard.press('End')
  await expect.poll(async () => Math.round((await boxOf(panel)).right)).toBe(448)
  await openAccountMenu(page)
  await expectOnTheAccountsRow(page)
  expect(Math.round((await boxOf(menu(page))).right)).toBe(444)
})

test('theme and language are switches that keep the menu open', async ({ page }) => {
  await open(page)
  await openAccountMenu(page)
  const theme = menu(page).getByRole('group', { name: 'Darstellung' })
  const language = menu(page).getByRole('group', { name: 'Sprache' })
  await expect(theme.getByRole('menuitemradio')).toHaveCount(3)
  // A fresh browser follows the system's theme.
  await expect(theme.getByRole('menuitemradio', { name: 'System' })).toHaveAttribute('aria-checked', 'true')
  await expect(theme).toHaveAttribute('style', /--segment-index: 2/)

  await theme.getByRole('menuitemradio', { name: 'Dunkel' }).click()
  await expect(page.locator('html')).toHaveClass(/\bdark\b/)
  await expect(menu(page)).toBeVisible()
  await expect(theme.getByRole('menuitemradio', { name: 'Dunkel' })).toHaveAttribute('aria-checked', 'true')
  await expect(theme).toHaveAttribute('style', /--segment-index: 1/)

  await language.getByRole('menuitemradio', { name: 'English' }).click()
  await expect(page.locator('html')).toHaveAttribute('lang', 'en')
  await expect(menu(page)).toBeVisible()
  await expect(menu(page).getByRole('menuitem', { name: 'Settings' })).toBeVisible()

  await menu(page).getByRole('menuitemradio', { name: 'Deutsch' }).click()
  await menu(page).getByRole('menuitemradio', { name: 'Hell' }).click()
  await expect(page.locator('html')).toHaveAttribute('lang', 'de')
  await expect(page.locator('html')).not.toHaveClass(/\bdark\b/)
  await expect(menu(page)).toBeVisible()
})

test('a tile of a place shows its whole name, on two lines where one is too narrow', async ({ page }) => {
  await open(page)
  await openAccountMenu(page)
  for (const language of ['Deutsch', 'English']) {
    await menu(page).getByRole('menuitemradio', { name: language }).click()
    await expect(page.locator('html')).toHaveAttribute('lang', language === 'Deutsch' ? 'de' : 'en')
    const names = await menu(page).locator('[data-account-place-name]').evaluateAll((spans) => spans.map((span) => {
      const style = getComputedStyle(span)
      return {
        cut: span.scrollWidth > span.clientWidth || style.textOverflow === 'ellipsis',
        lines: Math.round(span.getBoundingClientRect().height / Number.parseFloat(style.lineHeight)),
        name: span.textContent,
      }
    }))
    expect(names, language).toHaveLength(3)
    expect(names.filter((one) => one.cut), language).toEqual([])
    expect(names.find((one) => one.name === 'Deep Research')?.lines, language).toBe(2)
  }
})

test('the keyboard walks the menu, moves along the tiles and a switch and returns to the account', async ({ page }) => {
  await open(page)
  await trigger(page).focus()
  await page.keyboard.press('Enter')
  // The menu starts on the settings, the entry a person looks for first.
  await expect(menu(page).getByRole('menuitem', { name: 'Einstellungen' })).toBeFocused()
  // The tiles of the library stand below the switches. Down and up leave
  // their row from whichever tile, because the next tile stands beside, not
  // below or above; left and right walk along them.
  await menu(page).getByRole('menuitem', { name: 'Ressourcen' }).focus()
  await page.keyboard.press('ArrowRight')
  await expect(menu(page).getByRole('menuitem', { name: 'Deep Research' })).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect(menu(page).getByRole('menuitem', { name: 'Vorlagen' })).toBeFocused()
  await page.keyboard.press('ArrowUp')
  await expect(menu(page).getByRole('menuitemradio', { name: 'English' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(menu(page).getByRole('menuitem', { name: 'Ressourcen' })).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(menu(page).getByRole('menuitem', { name: /^(Projekt laden|Aus Datei importieren)$/ })).toBeFocused()
  await menu(page).getByRole('menuitem', { name: 'Einstellungen' }).focus()
  await page.keyboard.press('ArrowDown')
  await expect(menu(page).getByRole('menuitemradio', { name: 'Hell' })).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect(menu(page).getByRole('menuitemradio', { name: 'Dunkel' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.locator('html')).toHaveClass(/\bdark\b/)
  await expect(menu(page).getByRole('menuitemradio', { name: 'Dunkel' })).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await page.keyboard.press('Enter')
  await expect(page.locator('html')).not.toHaveClass(/\bdark\b/)
  await page.keyboard.press('Escape')
  await expect(menu(page)).toHaveCount(0)
  await expect(trigger(page)).toBeFocused()
})

test('the settings open from the menu as a window, and closed the focus is back on the account', async ({ page }) => {
  await open(page)
  await expect(page.locator('[data-frame-account]').getByRole('button')).toHaveCount(1)
  await openAccountMenu(page)
  await menu(page).getByRole('menuitem', { name: 'Einstellungen' }).click()
  await expect(settingsWindow(page)).toBeVisible()
  await expect(menu(page)).toHaveCount(0)
  // The page behind stays the one it was; the account marks no place.
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await expect(trigger(page)).not.toHaveAttribute('data-current')
  await closeSettings(page)
  await expect(trigger(page)).toBeFocused()
  await openAccountMenu(page)
  await expect(menu(page).getByRole('menuitem', { name: 'Einstellungen' })).not.toHaveAttribute('aria-current')
})

test('the menu tells no status, also while the server cannot be reached', async ({ page }) => {
  await page.route('**/health', (route) => route.fulfill({ body: 'down', status: 502 }))
  await page.route('**/v1/capabilities', (route) => route.fulfill({ body: 'down', status: 502 }))
  // The app asked for the server and was refused: a failed discovery the
  // account showed before.
  const refused = page.waitForResponse((response) => new URL(response.url()).pathname.endsWith('/health') && response.status() === 502)
  await open(page)
  await refused
  await openAccountMenu(page)
  await expect(menu(page)).not.toContainText(/Status|Server|Projekt verbunden|Lokales Projekt|Synchronisiert/)
  await expect(menu(page).getByRole('status')).toHaveCount(0)
  await expect(page.locator('[data-account-unsaved]')).toHaveCount(0)
})

test('in the demo the owner heads the menu and sign-out ends it', async ({ page }) => {
  await open(page)
  await enableDemoMode(page)
  await openAccountMenu(page)
  const identity = menu(page).locator('[data-account-identity]')
  await expect(identity).toBeVisible()
  await expect(identity).toContainText('@')
  const entries = menu(page).getByRole('menuitem')
  await expect(entries.last()).toHaveText('Abmelden')
  await settled(page)
  expect((await boxOf(identity)).bottom).toBeLessThan((await boxOf(entries.first())).top)

  // Sign-out asks the server once; refused here, the page stays, the menu
  // closes and the settings open where the sign-in is told. Closed, the
  // focus is back on the account.
  let signOuts = 0
  await page.route('**/api/auth/logout', (route) => {
    signOuts += 1
    return route.fulfill({ body: 'refused', status: 500 })
  })
  await entries.last().click()
  await expect(menu(page)).toHaveCount(0)
  await expect.poll(() => signOuts).toBe(1)
  await expect(settingsWindow(page)).toHaveAccessibleName('Einstellungen Sicherheit')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await closeSettings(page)
  await expect(trigger(page)).toBeFocused()
})

test('in the phone drawer the menu stands on the account and leads to the settings', async ({ page }) => {
  await open(page)
  await page.setViewportSize({ height: 844, width: 390 })
  await page.locator('[data-frame-corner] button').first().click()
  await expect(page.locator('[data-frame-drawer]')).toBeVisible()
  await openAccountMenu(page)
  await expectOnTheAccountsRow(page)
  const drawer = await boxOf(page.locator('[data-frame-drawer]'))
  const card = await boxOf(menu(page))
  expect(card.left).toBeGreaterThanOrEqual(drawer.left)
  expect(card.right).toBeLessThanOrEqual(drawer.right)
  await menu(page).getByRole('menuitem', { name: 'Einstellungen' }).click()
  await expect(settingsWindow(page)).toBeVisible()
  await expect(page.locator('[data-frame-drawer]')).toHaveCount(0)
})
