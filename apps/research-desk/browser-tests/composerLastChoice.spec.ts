import { expect, test, type Page } from '@playwright/test'

import { chooseLanguage, enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The Agent Desk's composer starts with the Stufe the user picked last. In
// the demo there is no account, so the device keeps the picks; this spec
// reloads and therefore never clears the storage on load the way the other
// demo specs do. Every test starts in a fresh browser context, so it starts
// without a pick all the same.

async function prepare(page: Page) {
  await page.addInitScript(() => {
    // These specs address the UI by its German labels.
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await installBackendFreeDiscoveryRoutes(page)
}

async function openDemo(page: Page) {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  // The demo mode is project state: a reload ends it, so it is switched on
  // again after every load.
  await enableDemoMode(page)
}

function runSetup(page: Page) {
  return page.locator('.agent-run-setup-trigger')
}

async function pickStufe(page: Page, label: string) {
  // The run setup keeps its menu open on a choice; Escape closes it.
  await page.getByTestId('agent-composer-input').getByRole('textbox').focus()
  await runSetup(page).click()
  await expect(runSetup(page)).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByText('Arbeitsweise', { exact: true })).toBeVisible()
  await page.locator('[role="menuitem"]:not([aria-haspopup])')
    .filter({ hasText: label })
    .click()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)
  await expect(runSetup(page)).toContainText(label)
}

test.beforeEach(async ({ page }) => {
  await prepare(page)
})

test('the Agent Desk composer starts with the last Stufe after a reload', async ({ page }) => {
  // Two loads of the whole app, each with the demo switched on.
  test.setTimeout(120_000)
  await openDemo(page)
  await openView(page, 'Agent Desk')
  // Without a pick: the composer's default.
  await expect(runSetup(page)).toContainText('Standard')
  await pickStufe(page, 'Schnell')
  // A view switch rebuilds the composer; the Stufe stays.
  await openView(page, 'Editor')
  await openView(page, 'Agent Desk')
  await expect(runSetup(page)).toContainText('Schnell')

  await page.reload({ waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Agent Desk')
  await expect(runSetup(page)).toContainText('Schnell')
})

test('another tab follows the picks while nothing is changed there', async ({ context, page }) => {
  // The desk saves the whole preference row: a tab that kept an older pick
  // would send it back with its next save.
  test.setTimeout(120_000)
  await openDemo(page)
  const other = await context.newPage()
  await prepare(other)
  await openDemo(other)

  await openView(page, 'Agent Desk')
  await pickStufe(page, 'Tief')
  await openView(other, 'Agent Desk')
  await expect(runSetup(other)).toContainText('Tief')

  // The language rides the same row, so it is taken over the same way.
  await expect(other.locator('html')).toHaveAttribute('lang', 'de')
  await chooseLanguage(page, 'EN')
  await expect(other.locator('html')).toHaveAttribute('lang', 'en')
  await other.close()
})

test('automatic permission stays with its conversation and expires when the page reloads', async ({ page }) => {
  await openDemo(page)
  await openView(page, 'Agent Desk')
  const rail = page.getByRole('complementary', { name: 'Sitzungen' }).filter({ visible: true })
  const prompt = page.getByTestId('agent-composer-input').getByRole('textbox')
  const permission = page.getByRole('button', { name: /^Berechtigung/ })
  await rail.getByRole('button', { name: 'Darstellungsstandard', exact: true }).click()
  await prompt.focus()
  await permission.click()
  await page.getByRole('menuitem', { name: /^Auto\b/ }).click()
  await page.keyboard.press('Escape')
  await expect(permission).toHaveAccessibleName('Berechtigung: Auto')
  await page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Neue Sitzung' }).click()
  await expect(permission).toHaveAccessibleName('Berechtigung: Nachfragen')
  await rail.getByRole('button', { name: 'Darstellungsstandard', exact: true }).click()
  await prompt.focus()
  await expect(permission).toHaveAccessibleName('Berechtigung: Auto')
  await page.reload({ waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Agent Desk')
  await rail.getByRole('button', { name: 'Darstellungsstandard', exact: true }).click()
  await prompt.focus()
  await expect(permission).toHaveAccessibleName('Berechtigung: Nachfragen')
})

test('a research suggestion leaves the conversation tier unchanged', async ({ page }, testInfo) => {
  await openDemo(page)
  await openView(page, 'Agent Desk')
  await page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Neue Sitzung' }).click()
  await pickStufe(page, 'Schnell')
  const kind = page.locator('[data-research-start-switch]')
  await kind.getByRole('radio', { name: 'Deep Research' }).click()
  await expect(runSetup(page)).toContainText('Gründlich')
  await runSetup(page).click()
  await expect(page.getByText('Recherchetiefe', { exact: true })).toBeVisible()
  await expect(page.locator('[role="menu"] [data-option-description]')).toHaveCount(2)
  await expect(page.getByRole('menuitem').filter({ hasText: 'Tief' })).toBeVisible()
  await page.screenshot({ path: testInfo.outputPath('research.png') })
  await page.keyboard.press('Escape')
  await kind.getByRole('radio', { name: 'Gespräch' }).click()
  await expect(kind.getByRole('radio', { name: 'Gespräch' })).toHaveAttribute('aria-checked', 'true')
  await page.screenshot({ path: testInfo.outputPath('conversation.png') })
  await expect(runSetup(page)).toContainText('Schnell')
})
