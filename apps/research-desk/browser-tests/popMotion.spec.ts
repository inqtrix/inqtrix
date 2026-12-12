import { expect, test, type Locator, type Page } from '@playwright/test'

import { adminWindow, enableDemoMode, installBackendFreeDiscoveryRoutes, openAccountMenu, openAdmin } from './demoApp'

// The question: do a menu, a list of options and a hint come and go by their
// opacity and their transform alone, in every browser, and are they there at
// once for someone who has asked for less motion? A filter among the
// keyframes, even one that changes nothing, at times cost WebKit on Linux the
// whole page while a menu opened.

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
})

const COMES = { names: ['inqtrix-pop-enter'], properties: ['opacity', 'transform'] }
const GOES = { names: ['inqtrix-pop-leave'], properties: ['opacity', 'transform'] }

/** Stretches the motion of what opens at a control, so that a test reads it
 * while it runs however slow the machine is. */
async function stretchMotion(page: Page) {
  await page.evaluate(() => document.documentElement.style.setProperty('--motion-pop', '30s linear'))
}

/** What moves a surface right now: its animations by name, and every
 * property their keyframes set. */
async function motionOf(surface: Locator) {
  return surface.evaluate((node) => {
    const animations = node.getAnimations()
    const properties = new Set<string>()
    for (const animation of animations) {
      for (const frame of (animation.effect as KeyframeEffect).getKeyframes()) {
        for (const key of Object.keys(frame)) properties.add(key)
      }
    }
    for (const key of ['composite', 'computedOffset', 'easing', 'offset']) properties.delete(key)
    return {
      names: animations.map((animation) => (animation as CSSAnimation).animationName),
      properties: [...properties].sort(),
    }
  })
}

test('a menu comes and goes by its opacity and its transform alone', async ({ page }) => {
  await stretchMotion(page)
  await openAccountMenu(page)
  const menu = page.getByRole('menu')
  expect(await motionOf(menu)).toEqual(COMES)

  await page.keyboard.press('Escape')
  await expect(menu).toHaveAttribute('data-state', 'closed')
  expect(await motionOf(menu)).toEqual(GOES)
})

test('a list of options comes the same way', async ({ page }) => {
  await openAdmin(page, 'Benutzer')
  const list = adminWindow(page).locator('[data-admin-users-list]')
  await list.locator('[data-list-row]').filter({ hasText: 'Tomas Berg' }).locator('[data-list-name]').click()
  await stretchMotion(page)
  await list.getByRole('combobox', { name: 'Rolle: Tomas Berg' }).click()
  expect(await motionOf(page.getByRole('listbox'))).toEqual(COMES)
})

test('a hint comes and goes the same way', async ({ page }) => {
  await stretchMotion(page)
  const button = page.locator('[data-frame-corner] [aria-controls="frame-sidebar"]')
  await button.hover()
  // The hint's surface holds its words twice: to read, and once more for
  // those who hear the page; the second names it.
  const hint = page.getByRole('tooltip').locator('..')
  await expect(hint).toBeVisible()
  expect(await motionOf(hint)).toEqual(COMES)

  await page.mouse.move(700, 500)
  await expect(hint).toHaveAttribute('data-state', 'closed')
  expect(await motionOf(hint)).toEqual(GOES)
})

test('with less motion asked for, a menu is there at once and gone at once', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await stretchMotion(page)
  await openAccountMenu(page)
  const menu = page.getByRole('menu')
  expect(await motionOf(menu)).toEqual({ names: [], properties: [] })

  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
})
