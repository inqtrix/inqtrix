import { expect, test, type Locator, type Page } from '@playwright/test'

import { adminWindow, enableDemoMode, installBackendFreeDiscoveryRoutes, openAdmin } from './demoApp'

// The question: does the system of the administration read like its other
// sections: groups of facts with a name at the start of the line and what
// the server says at its end, a state as a dot and a word, and the functions
// as a list whose rows open in place, so that what a function does can be
// read with the keyboard and on a phone, where a hint under the pointer
// could not?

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
  await openAdmin(page, 'System')
})

const system = (page: Page) => adminWindow(page).locator('[data-admin-system]')
const fact = (page: Page, label: string) => (
  adminWindow(page).locator('[data-settings-fact]').filter({ has: page.locator('span:first-child', { hasText: new RegExp(`^${label}$`) }) })
)
const features = (page: Page) => adminWindow(page).locator('[data-system-feature-list]')
const feature = (page: Page, name: string) => features(page).locator('[data-list-row]').filter({ hasText: name })
const featureName = (page: Page, name: string) => feature(page, name).locator('[data-list-name]')
const detail = (page: Page) => features(page).locator('[data-list-expansion]')

/** The box of an element, in whole pixels. */
const boxOf = (locator: Locator) => locator.evaluate((element) => {
  const box = element.getBoundingClientRect()
  return { bottom: Math.round(box.bottom), left: Math.round(box.left), right: Math.round(box.right), top: Math.round(box.top) }
})

test('the system is groups of facts: a name at the start of the line, what the server says at its end', async ({ page }) => {
  await expect(system(page).locator('[data-section-intro]')).toContainText('Womit diese Installation läuft')
  await expect(adminWindow(page).locator('[data-settings-section] h3')).toHaveText([
    'Identität & Provider',
    'Persistenz & Ausführung',
    'Dateien & Wissen',
    'Beobachtbarkeit',
    'Läufe und Versionen',
  ])
  await expect(fact(page, 'Letzte Kapazitätsmeldung')).toContainText('Warteschlange voll')
  await expect(fact(page, 'LLM-Provider')).toHaveText('LLM-Provideranthropic')
  await expect(fact(page, 'Modell-Auswahl')).toHaveText('Modell-Auswahl3 Modelle')

  // Name and value share one line; the name begins where the section
  // begins, the value ends where it ends.
  const row = fact(page, 'Persistenz')
  const section = await boxOf(row.locator('xpath=ancestor::*[@data-settings-section][1]'))
  const name = await boxOf(row.locator('span').first())
  const value = await boxOf(row.locator(':scope > span').nth(1))
  expect(name.left).toBe(section.left)
  expect(value.right).toBe(section.right)
  expect(Math.abs((name.top + name.bottom) - (value.top + value.bottom))).toBeLessThanOrEqual(2)

  // A state is a dot and a word: green where something works, yellow where
  // it needs attention. Nothing wears a coloured label.
  const durable = row.locator('[data-system-state]')
  await expect(durable).toHaveText('Dauerhaft')
  await expect(durable).toHaveAttribute('data-state-tone', 'done')
  const open = fact(page, 'Trace-Aufbewahrung').locator('[data-system-state]')
  await expect(open).toHaveText('Ohne Worker nicht durchgesetzt')
  await expect(open).toHaveAttribute('data-state-tone', 'attention')
  const dots = await system(page).evaluate((element) => {
    const dot = (state: Element) => getComputedStyle(state, '::before')
    const done = element.querySelector('[data-state-tone="done"]')!
    const attention = element.querySelector('[data-state-tone="attention"]')!
    return {
      differ: dot(done).backgroundColor !== dot(attention).backgroundColor,
      labels: [...element.querySelectorAll('[data-system-state]')].filter((state) => {
        const style = getComputedStyle(state)
        return style.borderTopWidth !== '0px' || style.backgroundColor !== 'rgba(0, 0, 0, 0)'
      }).length,
      size: dot(done).width,
    }
  })
  expect(dots).toEqual({ differ: true, labels: 0, size: '6px' })
  // What merely is so stands as a word.
  await expect(fact(page, 'Trace-Inhalte')).toHaveText('Trace-InhalteNur Metadaten')
  await expect(fact(page, 'Trace-Inhalte').locator('[data-system-state]')).toHaveCount(0)
})

test('the functions are a list whose rows open in place', async ({ page }) => {
  await expect(features(page).getByRole('columnheader')).toHaveText(['Funktion', 'Status'])
  await expect(feature(page, 'Wissen').locator('[data-system-state]')).toHaveText('An')
  await expect(feature(page, 'Reranker').locator('[data-system-state]')).toHaveText('Aus')
  await expect(feature(page, 'Reranker').locator('[data-system-state]')).not.toHaveAttribute('data-state-tone', /./)
  await expect(detail(page)).toHaveCount(0)
  // Nothing about a function waits behind a hint under the pointer.
  await expect(features(page).getByRole('button', { name: /^Info/ })).toHaveCount(0)
  await feature(page, 'Wissen').hover()
  await page.waitForTimeout(900)
  await expect(page.getByRole('tooltip')).toHaveCount(0)

  await featureName(page, 'Wissen').click()
  await expect(featureName(page, 'Wissen')).toHaveAttribute('aria-expanded', 'true')
  await expect(detail(page)).toHaveCount(1)
  await expect(detail(page)).toContainText('Schaltet die Wissensbasis ein')
  await expect(detail(page)).toContainText('capabilities.features.knowledge')
  // What it shows begins where the name begins and lies on the row's ground.
  const text = await detail(page).locator('p').first().evaluate((element) => {
    const range = document.createRange()
    range.selectNodeContents(element)
    return Math.round(range.getBoundingClientRect().left)
  })
  expect(Math.abs(text - (await boxOf(feature(page, 'Wissen').locator('[data-list-title]'))).left)).toBeLessThanOrEqual(1)
  await expect.poll(() => feature(page, 'Wissen').evaluate((element) => (
    getComputedStyle(element).backgroundColor === getComputedStyle(element.nextElementSibling!).backgroundColor
  ))).toBe(true)

  // One row is open at a time; the keyboard opens and closes as the pointer does.
  await featureName(page, 'Wissen').press('ArrowDown')
  await expect(featureName(page, 'Multi Stack')).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(featureName(page, 'Multi Stack')).toHaveAttribute('aria-expanded', 'true')
  await expect(featureName(page, 'Wissen')).toHaveAttribute('aria-expanded', 'false')
  await expect(detail(page)).toHaveCount(1)
  await expect(detail(page)).toContainText('capabilities.features.multi_stack')
  await page.keyboard.press('Enter')
  await expect(detail(page)).toHaveCount(0)
})

test('the open runs stand per version below the versions this server runs', async ({ page }) => {
  const runs = adminWindow(page).getByTestId('admin-run-bindings')
  await expect(runs.locator('h3')).toHaveText('Läufe und Versionen')
  await expect(runs).toContainText('Hier stehen nur Zählungen')
  await expect(fact(page, 'Versionen dieses Servers').locator('[data-run-binding-contracts] > span')).toHaveText([
    'agent_kernel · Version 1',
    'knowledge · Version 1',
    'research · Version 1',
  ])
  const groups = runs.locator('[data-run-binding-group]')
  await expect(groups).toHaveCount(2)
  await expect(groups.first().locator('[data-run-binding-row]')).toHaveText(['Version 1Läuft1 Lauf'])
  await expect(groups.nth(1).locator('[data-run-binding-row]')).toHaveText(['Version 1In der Warteschlange2 Läufe'])
  // Every open run of the demo fits its server: nothing to mark, nothing to end.
  await expect(runs.locator('[data-run-binding-outside]')).toHaveCount(0)
  await expect(runs.getByRole('button')).toHaveCount(0)
  // The counts end where the facts above them end.
  const count = await boxOf(groups.first().locator('[data-run-binding-row] > span').last())
  const value = await boxOf(fact(page, 'Versionen dieses Servers').locator(':scope > span').nth(1))
  expect(count.right).toBe(value.right)
})

test('on a phone a fact that does not fit beside its name stands below it', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  // A short fact keeps its line.
  const short = fact(page, 'LLM-Provider')
  const shortName = await boxOf(short.locator('span').first())
  const shortValue = await boxOf(short.locator(':scope > span').nth(1))
  expect(shortValue.top).toBeLessThan(shortName.bottom)
  expect(shortValue.left).toBeGreaterThan(shortName.right)

  // A long one goes below its name and begins where the name begins.
  const long = fact(page, 'Vector Store')
  const longName = await boxOf(long.locator('span').first())
  const longValue = await boxOf(long.locator(':scope > span').nth(1))
  expect(longValue.top).toBeGreaterThanOrEqual(longName.bottom)
  expect(longValue.left).toBe(longName.left)

  // Nothing reaches past the page, and a function still opens.
  const within = await system(page).evaluate((element) => {
    const edge = element.getBoundingClientRect().right
    return [...element.querySelectorAll('[data-settings-fact] span, [data-list-row] *')].every((part) => part.getBoundingClientRect().right <= edge + 0.5)
  })
  expect(within).toBe(true)
  await featureName(page, 'Wissen').click()
  await expect(detail(page)).toContainText('capabilities.features.knowledge')
  const shown = await boxOf(detail(page))
  expect(shown.right).toBeLessThanOrEqual((await boxOf(system(page))).right + 8)
})
