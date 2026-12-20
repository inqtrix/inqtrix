import { expect, test, type Page } from '@playwright/test'

import { adminWindow, enableDemoMode, installBackendFreeDiscoveryRoutes, openAdmin } from './demoApp'

// The question: are the accounts of the administration a list like every
// other list of the app, and does a row open in place, so that an
// administrator changes the role, locks and unlocks, resets the password and
// erases the account right under the row, without leaving the list? An
// account is a few settings; a sheet of its own would be a detour.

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
  await openAdmin(page, 'Benutzer')
})

const list = (page: Page) => adminWindow(page).locator('[data-admin-users-list]')
const row = (page: Page, name: string) => list(page).locator('[data-list-row]').filter({ hasText: name })
const nameOf = (page: Page, name: string) => row(page, name).locator('[data-list-name]')
const detail = (page: Page) => list(page).locator('[data-list-expansion]')
const facts = (page: Page, name: string) => row(page, name).getByRole('cell').filter({ hasNot: page.locator('[data-list-name]') })

test('the accounts are a list: a row says who, in which role, when last signed in and in which state', async ({ page }) => {
  await expect(list(page).getByRole('columnheader')).toHaveText(['Benutzer', 'Rolle', 'Letzte Anmeldung', 'Status'])
  await expect(list(page).locator('[data-list-row]')).toHaveCount(5)
  await expect(row(page, 'Paul Henning').locator('[data-list-title]')).toHaveText('Paul Henning')
  await expect(row(page, 'Paul Henning').locator('[data-list-detail]')).toHaveText('paul.henning@example.com')
  await expect(facts(page, 'Paul Henning')).toHaveText(['Benutzer', '29.10.2025', 'Deaktiviert'])
  await expect(row(page, 'Paul Henning').locator('[data-user-state]')).toHaveAttribute('data-user-state', 'disabled')
  await expect(row(page, 'Olga Owner').locator('[data-user-self]')).toContainText('Du')
  // Closed, a row holds nothing to mis-click: no picker, no switch.
  await expect(list(page).getByRole('combobox')).toHaveCount(0)
  await expect(list(page).getByRole('switch')).toHaveCount(0)
  await expect(detail(page)).toHaveCount(0)
  await expect(adminWindow(page).locator('table')).toHaveCount(0)
})

test('a row opens in place, right under itself, and one row at a time', async ({ page }) => {
  await expect(nameOf(page, 'Mara Lindqvist')).toHaveAttribute('aria-expanded', 'false')
  await nameOf(page, 'Mara Lindqvist').click()
  await expect(nameOf(page, 'Mara Lindqvist')).toHaveAttribute('aria-expanded', 'true')
  await expect(detail(page)).toHaveCount(1)
  // What it shows belongs to the row: named by it, directly below it, as
  // wide as the list, on the row's ground, starting where the name starts.
  // The row takes its ground on a short motion; the measure waits for it,
  // with the pointer away, so the ground is the open row's and not that of
  // a row under the pointer.
  await page.mouse.move(2, 2)
  await list(page).evaluate((element) => Promise.all(
    element.getAnimations({ subtree: true }).map((animation) => animation.finished.catch(() => undefined)),
  ))
  const place = await row(page, 'Mara Lindqvist').evaluate((element) => {
    const below = element.nextElementSibling as HTMLElement
    const name = element.querySelector('[data-list-name]')!
    const shown = below.firstElementChild!.firstElementChild!.getBoundingClientRect()
    const box = element.getBoundingClientRect()
    const under = below.getBoundingClientRect()
    return {
      controlled: name.getAttribute('aria-controls') === below.firstElementChild!.id,
      ground: getComputedStyle(below).backgroundColor === getComputedStyle(element).backgroundColor,
      startsAtTheName: Math.round(shown.left - name.getBoundingClientRect().left),
      touches: Math.round(under.top - box.bottom),
      turned: getComputedStyle(element.querySelector('[data-list-chevron]')!).rotate,
      width: Math.round(under.width - box.width),
    }
  })
  expect(place).toEqual({ controlled: true, ground: true, startsAtTheName: 0, touches: 0, turned: '180deg', width: 0 })
  // A closed row lies on the list's ground, its sign pointing down.
  expect(await row(page, 'Tomas Berg').evaluate((element) => ({
    ground: getComputedStyle(element).backgroundColor,
    turned: getComputedStyle(element.querySelector('[data-list-chevron]')!).rotate,
  }))).toEqual({ ground: 'rgba(0, 0, 0, 0)', turned: 'none' })
  // It stays in the list: nothing lies over the window, no sheet opens.
  await expect(adminWindow(page).locator('[data-sheet]')).toHaveCount(0)

  // Another row takes its place; the same row closes it again.
  await nameOf(page, 'Tomas Berg').click()
  await expect(detail(page)).toHaveCount(1)
  await expect(nameOf(page, 'Mara Lindqvist')).toHaveAttribute('aria-expanded', 'false')
  await expect(detail(page).locator('[data-user-detail]'))
    .toHaveAttribute('data-user-detail', await row(page, 'Tomas Berg').getAttribute('data-user') as string)
  await nameOf(page, 'Tomas Berg').click()
  await expect(detail(page)).toHaveCount(0)
  // Escape still closes the window: nothing else is open.
  await page.keyboard.press('Escape')
  await expect(adminWindow(page)).toHaveCount(0)
})

test('the open row changes the role and the state, and the row follows', async ({ page }) => {
  await nameOf(page, 'Tomas Berg').click()
  await detail(page).getByRole('combobox', { name: 'Rolle: Tomas Berg' }).click()
  await page.getByRole('option', { name: 'Administrator' }).click()
  await expect(facts(page, 'Tomas Berg')).toHaveText(['Administrator', '21.12.2025', 'Aktiv'])
  await detail(page).getByRole('switch', { name: 'Deaktivieren' }).click()
  await expect(facts(page, 'Tomas Berg')).toHaveText(['Administrator', '21.12.2025', 'Deaktiviert'])
  // The row stays open while its account changes.
  await expect(nameOf(page, 'Tomas Berg')).toHaveAttribute('aria-expanded', 'true')
  await detail(page).getByRole('switch', { name: 'Aktivieren' }).click()
  await expect(row(page, 'Tomas Berg').locator('[data-user-state]')).toHaveAttribute('data-user-state', 'active')
})

test('what must not change says why in words, and the own account cannot be erased', async ({ page }) => {
  await nameOf(page, 'Olga Owner').click()
  // The signed-in administrator can neither lock nor demote themselves:
  // one sentence says so for both.
  await expect(detail(page).getByRole('combobox')).toBeDisabled()
  await expect(detail(page).getByRole('switch')).toBeDisabled()
  await expect(detail(page).locator('[data-user-locked]')).toHaveText(['Du kannst dich nicht selbst deaktivieren oder herabstufen.'])
  await expect(detail(page).getByRole('button', { name: 'Konto löschen' })).toBeDisabled()
  await expect(detail(page).getByRole('button', { name: 'Passwort zurücksetzen' })).toBeEnabled()
  // Another account has nothing locked.
  await nameOf(page, 'Mara Lindqvist').click()
  await expect(detail(page).locator('[data-user-locked]')).toHaveCount(0)
  await expect(detail(page).getByRole('button', { name: 'Konto löschen' })).toBeEnabled()
})

test('the open row offers a new password and the erasure, each in its dialog', async ({ page }) => {
  const calls: string[] = []
  await page.route('**/v1/admin/users/**', route => {
    calls.push(route.request().method())
    return route.fulfill({ status: 503 })
  })
  await nameOf(page, 'Paul Henning').click()
  await expect(detail(page).locator('[data-user-actions]').getByRole('button')).toHaveText(['Passwort zurücksetzen', 'Konto löschen'])
  await detail(page).getByRole('button', { name: 'Passwort zurücksetzen' }).click()
  const reset = page.getByRole('dialog', { name: 'Passwort zurücksetzen für Paul Henning' })
  await expect(reset).toBeVisible()
  // The dialog answers the keyboard once it holds the focus.
  await expect.poll(() => reset.evaluate((node) => node.contains(document.activeElement))).toBe(true)
  await page.keyboard.press('Escape')
  await expect(reset).toHaveCount(0)
  await expect(adminWindow(page)).toBeVisible()
  await expect(nameOf(page, 'Paul Henning')).toHaveAttribute('aria-expanded', 'true')

  await detail(page).getByRole('button', { name: 'Konto löschen' }).click()
  const dialog = page.getByRole('dialog', { name: 'Konto löschen: Paul Henning' })
  await expect(dialog).toBeVisible()
  const confirm = dialog.getByRole('button', { name: 'Endgültig löschen' })
  await expect(dialog).toContainText('Nur dieses Beispielkonto')
  await expect(confirm).toBeDisabled()
  await expect(dialog.getByRole('textbox')).toBeVisible()
  await dialog.getByRole('textbox').fill('wrong@example.com')
  await expect(confirm).toBeDisabled()
  await dialog.getByRole('textbox').fill('paul.henning@example.com')
  await confirm.click()
  await expect(dialog).toHaveCount(0)
  await expect(nameOf(page, 'Paul Henning')).toHaveCount(0)
  await expect(nameOf(page, 'Mara Lindqvist')).toBeVisible()
  expect(calls).toEqual([])
})

test('on a phone a row shows who and in which state, and the open row the rest', async ({ page }) => {
  // In the window the row has a column for the last sign-in; the open row
  // does not repeat it.
  await nameOf(page, 'Ines Adesina').click()
  await expect(detail(page).locator('[data-user-fact="last-login"]')).toBeHidden()
  await nameOf(page, 'Ines Adesina').click()

  await page.setViewportSize({ height: 844, width: 390 })
  await expect(list(page).getByRole('columnheader').filter({ visible: true })).toHaveText(['Benutzer', 'Status'])
  await nameOf(page, 'Ines Adesina').click()
  // The role and the last sign-in have no column here: the open row has them.
  await expect(detail(page).getByRole('combobox', { name: 'Rolle: Ines Adesina' })).toHaveText('Administrator')
  await expect(detail(page).locator('[data-user-fact="last-login"]')).toHaveText('Letzte Anmeldung31.12.2025')
  // Everything in it stays within the list; nothing rolls sideways.
  const fits = await detail(page).evaluate((element) => {
    const box = element.getBoundingClientRect()
    return [...element.querySelectorAll('button, [role="combobox"], [role="switch"]')].every((control) => {
      const inner = control.getBoundingClientRect()
      return inner.left >= box.left - 1 && inner.right <= box.right + 1
    }) && document.documentElement.scrollWidth <= window.innerWidth
  })
  expect(fits).toBe(true)
})
