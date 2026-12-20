import { expect, test, type Locator, type Page } from '@playwright/test'

import { adminWindow, enableDemoMode, installBackendFreeDiscoveryRoutes, openAdmin } from './demoApp'

// The question: is the audit trail of the administration a list like its
// other lists: an entry per row that says in words what happened, opens in
// place for its further facts, and leads to the run behind it in the sheet
// of the window; and do its filters narrow the trail without leaving it?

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
  await openAdmin(page, 'Protokoll')
})

const list = (page: Page) => adminWindow(page).locator('[data-admin-audit-list]')
const entries = (page: Page) => list(page).locator('[data-list-row]')
const entry = (page: Page, words: string) => entries(page).filter({ hasText: words })
const nameOf = (page: Page, words: string) => entry(page, words).locator('[data-list-name]')
const detail = (page: Page) => list(page).locator('[data-list-expansion]')
const headers = (page: Page) => list(page).getByRole('columnheader').filter({ visible: true })
const facts = (page: Page) => detail(page).locator('[data-audit-fact]').filter({ visible: true })
const sheet = (page: Page) => adminWindow(page).locator('[data-sheet="audit-run"]')
const titles = (page: Page) => entries(page).locator('[data-list-title]')
/** Waits until the sheet has slid in and the list beside it has its room. */
const sheetAtRest = (page: Page) => adminWindow(page).evaluate((element) => Promise.all(
  element.getAnimations({ subtree: true }).map((animation) => animation.finished.catch(() => undefined)),
))

/** Where an element's text begins, from the start of the page. */
const startOf = (locator: Locator) => locator.evaluate((element) => {
  const range = document.createRange()
  range.selectNodeContents(element)
  return Math.round(range.getBoundingClientRect().left)
})

test('the audit trail is a list: when, what happened in words, who, on what, and how it ended', async ({ page }) => {
  await expect(headers(page)).toHaveText(['Zeitpunkt', 'Aktion', 'Akteur', 'Ressource', 'Ergebnis'])
  await expect(entries(page)).toHaveCount(12)
  await expect(adminWindow(page).locator('[data-audit-summary]')).toHaveText('12 Einträge')
  const first = entries(page).first()
  // Every fact stands under the name of its column.
  await expect(first.getByRole('cell').filter({ visible: true })).toHaveCount(5)
  await expect(first.getByRole('cell').first()).toHaveText('01.01.26, 05:00:00')
  await expect(first.locator('[data-list-title]')).toHaveText('Trace exportiert')
  await expect(first.locator('[data-list-detail]')).toHaveText('export.trace')
  await expect(first).toContainText('usr_8fd3cc408accc745')
  await expect(first).toContainText('run · run_demo_research_1')
  await expect(first.locator('[data-audit-outcome]')).toHaveText('Erfolgreich')
  // An outcome is a dot and a word: green where it succeeded, yellow where not.
  await expect(entry(page, 'Anmeldung gesperrt').locator('[data-audit-outcome]')).toHaveText('Verweigert')
  await expect(entry(page, 'Lauf fehlgeschlagen').locator('[data-audit-outcome]')).toHaveText('Fehlgeschlagen')
  const dots = await list(page).evaluate((element) => {
    const dot = (selector: string) => getComputedStyle(element.querySelector(selector)!, '::before').backgroundColor
    return { denied: dot('[data-audit-outcome="denied"]'), failed: dot('[data-audit-outcome="failure"]'), fine: dot('[data-audit-outcome="success"]') }
  })
  expect(dots.fine).not.toBe(dots.failed)
  expect(dots.denied).toBe(dots.failed)
  // Nobody known is said in words, not as an empty cell.
  await expect(entry(page, 'Gastlink aufgerufen')).toContainText('anonym')
  // Closed, a row holds nothing to press but itself.
  await expect(list(page).getByRole('button').filter({ hasNot: page.locator('[data-list-title]') })).toHaveCount(0)
  await expect(detail(page)).toHaveCount(0)
  await expect(adminWindow(page).locator('table')).toHaveCount(0)
  // The demo has nothing to export.
  await expect(adminWindow(page).locator('[data-audit-export]')).toBeDisabled()
})

test('an entry opens in place, from where its action begins, with what the row has no column for', async ({ page }) => {
  await nameOf(page, 'Lauf abgeschlossen').click()
  await expect(nameOf(page, 'Lauf abgeschlossen')).toHaveAttribute('aria-expanded', 'true')
  await expect(detail(page)).toHaveCount(1)
  // The row says when, who and on what; the open part does not repeat it.
  await expect(facts(page).locator('> span:first-child')).toHaveText(['Bezug', 'Einzelheiten'])
  await expect(detail(page)).toContainText('trace_id: 4374a53e1ce2ac54051985e27e6ac9f7')
  await expect(detail(page)).toContainText('mode: research')
  // It begins where the action's name begins and lies on the row's ground.
  expect(Math.abs(await startOf(facts(page).first()) - await startOf(entry(page, 'Lauf abgeschlossen').locator('[data-list-title]')))).toBeLessThanOrEqual(1)
  await expect.poll(() => entry(page, 'Lauf abgeschlossen').evaluate((element) => (
    getComputedStyle(element).backgroundColor === getComputedStyle(element.nextElementSibling!).backgroundColor
  ))).toBe(true)
  await expect(detail(page).getByRole('button', { name: 'Ablauf' })).toBeVisible()

  // An entry without a run offers none; one entry is open at a time.
  await nameOf(page, 'Anmeldung gesperrt').click()
  await expect(detail(page)).toHaveCount(1)
  await expect(nameOf(page, 'Lauf abgeschlossen')).toHaveAttribute('aria-expanded', 'false')
  await expect(detail(page).getByRole('button')).toHaveCount(0)
  await expect(facts(page).locator('> span:first-child')).toHaveText(['Bezug'])
  // How the actor signed in and from which address stays out of the list.
  await expect(detail(page)).not.toContainText('198.51.100.44')
  // The keyboard goes from entry to entry and opens and closes as the pointer does.
  await nameOf(page, 'Anmeldung gesperrt').press('ArrowDown')
  await expect(nameOf(page, 'Anmeldung fehlgeschlagen')).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(nameOf(page, 'Anmeldung fehlgeschlagen')).toHaveAttribute('aria-expanded', 'true')
  await page.keyboard.press('Enter')
  await expect(detail(page)).toHaveCount(0)
})

test('the run behind an entry opens in the sheet of the window, and Escape closes the sheet first', async ({ page }) => {
  await nameOf(page, 'Lauf abgeschlossen').click()
  await detail(page).getByRole('button', { name: 'Ablauf' }).click()
  await expect(sheet(page)).toBeVisible()
  await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText('Ablauf')
  await expect(sheet(page).locator('[data-audit-run-id]')).toHaveText('run_demo_research_1')
  await expect(sheet(page).locator('[data-audit-outcome]')).toHaveText('Erfolgreich')
  await expect(sheet(page).locator('[data-audit-step]')).toHaveCount(5)
  await expect(sheet(page).locator('[data-audit-step]').first()).toContainText('inqtrix.run.trace')
  // The demo has no trace to export.
  await expect(sheet(page).getByRole('button', { name: 'Trace-JSON exportieren' })).toBeDisabled()

  // The sheet stands at the window's end; the list stays in use beside it,
  // in the columns its narrower place has room for.
  await sheetAtRest(page)
  const room = await sheet(page).evaluate((element) => {
    const box = element.getBoundingClientRect()
    const frame = element.closest('[data-window]')!.getBoundingClientRect()
    return {
      atTheEnd: Math.abs(Math.round(frame.right - box.right)) <= 1,
      tall: Math.abs(Math.round(frame.bottom - box.bottom)) <= 1,
    }
  })
  expect(room).toEqual({ atTheEnd: true, tall: true })
  await expect(headers(page)).toHaveText(['Aktion', 'Ergebnis'])
  await expect(facts(page).locator('> span:first-child')).toHaveText(['Zeitpunkt', 'Akteur', 'Ressource', 'Bezug', 'Einzelheiten'])

  // Another entry's run takes the sheet over, with its own steps.
  await nameOf(page, 'Lauf fehlgeschlagen').click()
  await detail(page).getByRole('button', { name: 'Ablauf' }).click()
  await expect(sheet(page).locator('[data-audit-run-id]')).toHaveText('run_demo_agent_7')
  await expect(sheet(page).locator('[data-audit-outcome]')).toHaveText('Fehlgeschlagen')
  await expect(sheet(page).locator('[data-audit-steps-empty]')).toBeVisible()
  await expect(sheet(page).locator('[data-audit-step]')).toHaveCount(0)

  // Escape closes the sheet first and leaves the window; the list has its columns back.
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(adminWindow(page)).toBeVisible()
  await expect(headers(page)).toHaveText(['Zeitpunkt', 'Aktion', 'Akteur', 'Ressource', 'Ergebnis'])
  await page.keyboard.press('Escape')
  await expect(adminWindow(page)).toHaveCount(0)
})

test('the filters narrow the trail: by kind of action, by outcome, and by who acted once the typing rests', async ({ page }) => {
  const kind = adminWindow(page).getByRole('combobox', { name: 'Aktionen' })
  await kind.click()
  await page.getByRole('option', { name: 'Anmeldung' }).click()
  await expect(titles(page)).toHaveText(['Anmeldung gesperrt', 'Anmeldung fehlgeschlagen', 'Abgemeldet'])
  await expect(adminWindow(page).locator('[data-audit-summary]')).toHaveText('3 Einträge')

  const outcome = adminWindow(page).getByRole('combobox', { name: 'Ergebnis' })
  await outcome.click()
  await page.getByRole('option', { name: 'Verweigert' }).click()
  await expect(titles(page)).toHaveText(['Anmeldung gesperrt'])
  await expect(adminWindow(page).locator('[data-audit-summary]')).toHaveText('1 Eintrag')

  // What matches nothing says so, and the filters stay to be changed.
  await outcome.click()
  await page.getByRole('option', { name: 'Erfolgreich' }).click()
  await kind.click()
  await page.getByRole('option', { name: 'Chat' }).click()
  await expect(titles(page)).toHaveText(['Chat abgeschlossen'])
  await outcome.click()
  await page.getByRole('option', { name: 'Fehlgeschlagen' }).click()
  await expect(entries(page)).toHaveCount(0)
  await expect(adminWindow(page).locator('[data-admin-audit-empty]')).toHaveText('Kein Eintrag passt zu diesen Filtern.')
  await expect(kind).toBeVisible()

  await outcome.click()
  await page.getByRole('option', { name: 'Alle Ergebnisse' }).click()
  await kind.click()
  await page.getByRole('option', { name: 'Alle Aktionen' }).click()
  await expect(entries(page)).toHaveCount(12)

  // Who acted: the trail follows once the typing has rested, not on every key.
  const actor = adminWindow(page).getByRole('searchbox', { name: 'Akteur' })
  await actor.pressSequentially('usr_1f22ab90cd34ef56', { delay: 20 })
  await expect(entries(page)).toHaveCount(12)
  await expect(titles(page)).toHaveText(['Lauf fehlgeschlagen', 'Datei hochgeladen', 'Abgemeldet'])
  // Escape in the field clears it and keeps the window.
  await actor.press('Escape')
  await expect(actor).toHaveValue('')
  await expect(adminWindow(page)).toBeVisible()
  await expect(entries(page)).toHaveCount(12)
})

test('where the place has room but is not wide, a row says when, what and how it ended, and the open row who and on what', async ({ page }) => {
  await page.setViewportSize({ height: 768, width: 1024 })
  await expect(headers(page)).toHaveText(['Zeitpunkt', 'Aktion', 'Ergebnis'])
  await expect(entry(page, 'Datei hochgeladen').getByRole('cell').filter({ visible: true })).toHaveCount(3)
  await expect(entry(page, 'Datei hochgeladen').getByRole('cell').first()).toBeVisible()
  await nameOf(page, 'Datei hochgeladen').click()
  // The moment has its column here; who and on what do not.
  await expect(facts(page).locator('> span:first-child')).toHaveText(['Akteur', 'Ressource', 'Bezug', 'Einzelheiten'])
  await expect(detail(page)).toContainText('file · file_demo_88')
  expect(Math.abs(await startOf(facts(page).first()) - await startOf(entry(page, 'Datei hochgeladen').locator('[data-list-title]')))).toBeLessThanOrEqual(1)
})

test('on a phone a row says what happened and how it ended, the open row everything else, and the run fills the place', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(headers(page)).toHaveText(['Aktion', 'Ergebnis'])
  expect(await list(page).evaluate((element) => getComputedStyle(element).getPropertyValue('--list-columns'))).toBe('minmax(0, 1fr) auto')
  await expect(entry(page, 'Lauf abgeschlossen').getByRole('cell').filter({ visible: true })).toHaveCount(2)
  await nameOf(page, 'Lauf abgeschlossen').click()
  await expect(facts(page).locator('> span:first-child')).toHaveText(['Zeitpunkt', 'Akteur', 'Ressource', 'Bezug', 'Einzelheiten'])
  // What the open row shows begins where the row begins, and nothing reaches past the list.
  expect(Math.abs(await startOf(facts(page).first()) - await startOf(entry(page, 'Lauf abgeschlossen').locator('[data-list-title]')))).toBeLessThanOrEqual(1)
  const within = await detail(page).evaluate((element) => {
    const edge = element.closest('[data-list]')!.getBoundingClientRect().right
    return [...element.querySelectorAll('[data-audit-fact], button')].every((part) => part.getBoundingClientRect().right <= edge + 0.5)
  })
  expect(within).toBe(true)

  await detail(page).getByRole('button', { name: 'Ablauf' }).click()
  await expect(sheet(page).locator('[data-audit-step]')).toHaveCount(5)
  await sheetAtRest(page)
  const fills = await sheet(page).evaluate((element) => {
    const box = element.getBoundingClientRect()
    return Math.round(box.width) === window.innerWidth && Math.round(box.left) === 0
  })
  expect(fills).toBe(true)
  // Its head leads back to the trail.
  await sheet(page).getByRole('button', { name: 'Zurück' }).click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(nameOf(page, 'Lauf abgeschlossen')).toHaveAttribute('aria-expanded', 'true')
})

test('operations show capacity guidance independently of the audit trail', async ({ page }, testInfo) => {
  const panel = adminWindow(page)
  const rows = panel.locator('[data-capacity-history]')
  await panel.getByRole('radio', { name: 'Betrieb', exact: true }).click({ timeout: 4000 })
  await expect(list(page)).toBeHidden()
  await expect(rows).toBeVisible()
  await rows.getByRole('button', { name: /Warteschlange voll/ }).click()
  const detail = rows.locator('[data-list-expansion]')
  await expect(detail).toContainText('RUN_QUEUE_MAX_SIZE')
  await expect(detail).toContainText('Durchsatz')
  await page.screenshot({ animations: 'disabled', path: testInfo.outputPath('operations.png') })
  await rows.locator('[data-list-row]').filter({ hasText: 'Warnung' }).getByRole('button', { name: /Anbieter drosselt/ }).click()
  await expect(detail).toContainText('Anbieterquote')
  await expect(rows).toContainText('AzureOpenAI')
  await expect(detail).not.toContainText('INQTRIX_PROVIDER_LIMITS')
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(detail).toBeVisible()
  await expect.poll(() => rows.evaluate((element) => element.scrollWidth <= element.clientWidth + 1)).toBe(true)
  await page.screenshot({ animations: 'disabled', path: testInfo.outputPath('operations-mobile.png') })
  await panel.getByRole('radio', { name: 'Aktivitäten', exact: true }).click()
  await expect(list(page)).toBeVisible()
})
