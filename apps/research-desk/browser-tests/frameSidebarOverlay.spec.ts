import { expect, test, type Locator, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes } from './demoApp'

// The question: does the sidebar leave the work its room? In a window too
// narrow for both it is hidden by itself and opens over the view instead of
// pushing it aside; and wherever it is hidden, pointing at its button shows
// it over the view for as long as the pointer stays on it, while only a
// click sets it beside the view.

const SIDEBAR_WIDTH = 244
/** From this width of the window on the sidebar may stand beside the view. */
const BESIDE_FROM = 1_200

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
})

const frame = (page: Page) => page.locator('[data-frame]')
const sidebar = (page: Page) => page.locator('[data-frame-sidebar]')
const panel = (page: Page) => page.locator('.inqtrix-frame-panel')
const view = (page: Page) => page.locator('[data-frame-view]')
const show = (page: Page) => page.getByRole('button', { name: 'Seitenleiste einblenden' })
const hide = (page: Page) => page.getByRole('button', { name: 'Seitenleiste ausblenden' })

async function box(locator: Locator) {
  return locator.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    return { left: Math.round(rect.left), right: Math.round(rect.right), width: Math.round(rect.width) }
  })
}

/** Waits until the sidebar's motion has ended. */
async function atRest(page: Page) {
  await page.evaluate(async () => {
    // A motion begins with the frame after the change that causes it.
    await new Promise<void>((resolve) => {
      requestAnimationFrame(() => requestAnimationFrame(() => resolve()))
    })
    await Promise.all(
      [...document.querySelectorAll('.inqtrix-frame-slot, .inqtrix-frame-panel, .inqtrix-frame-lead')]
        .flatMap((element) => element.getAnimations())
        .map((animation) => animation.finished),
    )
  })
}

async function start(page: Page, size: { height: number; width: number }) {
  await page.setViewportSize({ height: 900, width: 1_440 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await page.setViewportSize(size)
  await page.mouse.move(700, 500)
  await atRest(page)
}

test('in a window too narrow for both, the sidebar is hidden by itself and opens over the view', async ({ page }) => {
  await start(page, { height: 800, width: 1_100 })
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')
  await expect(sidebar(page)).toHaveAttribute('inert', '')
  const rest = await box(view(page))
  expect(rest.left).toBeLessThanOrEqual(1)
  expect(rest.right).toBe(1_100)

  // A click opens it over the view, which keeps its place and its width;
  // the view's first row keeps the room it left for the corner, so nothing
  // under the sidebar moves.
  const lead = () => view(page).locator('.inqtrix-frame-lead').first().evaluate(
    (element) => getComputedStyle(element).paddingInlineStart,
  )
  const leadAtRest = await lead()
  expect(Number.parseFloat(leadAtRest)).toBeGreaterThan(100)
  await show(page).click()
  await atRest(page)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'floating')
  await expect(hide(page)).toHaveAttribute('aria-expanded', 'true')
  await page.waitForTimeout(300)
  expect(await lead()).toBe(leadAtRest)
  expect(await box(panel(page))).toEqual({ left: 0, right: SIDEBAR_WIDTH, width: SIDEBAR_WIDTH })
  expect(await box(view(page))).toEqual(rest)
  const over = await panel(page).evaluate((element) => {
    const style = getComputedStyle(element)
    const hit = document.elementFromPoint(120, 400)
    return { covers: Boolean(hit && element.contains(hit)), shadow: style.boxShadow !== 'none' }
  })
  expect(over).toEqual({ covers: true, shadow: true })

  // It stays while the pointer is elsewhere, and a click on the view closes it.
  await page.mouse.move(800, 500)
  await page.waitForTimeout(700)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'floating')
  await page.mouse.click(800, 500)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')

  // Escape closes it too and returns to the button; so does the button.
  await show(page).click()
  await sidebar(page).getByRole('button', { name: 'Ressourcen' }).focus()
  await page.keyboard.press('Escape')
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')
  await expect(show(page)).toBeFocused()
  await show(page).click()
  await hide(page).click()
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')

  // Going somewhere closes it: the view has its room back.
  await show(page).click()
  await sidebar(page).getByRole('button', { name: 'Vorlagen' }).click()
  await expect(frame(page)).toHaveAttribute('data-view', 'prompt-library')
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')
})

test('a window wide enough gets the sidebar back beside the view, and loses it again when it narrows', async ({ page }) => {
  await start(page, { height: 800, width: 1_440 })
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'open')
  expect((await box(view(page))).left).toBeGreaterThanOrEqual(SIDEBAR_WIDTH)

  // The view takes the sidebar's room on the sidebar's motion.
  await page.setViewportSize({ height: 800, width: BESIDE_FROM - 1 })
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')
  await expect.poll(async () => (await box(view(page))).left).toBeLessThanOrEqual(1)

  // What the person chose is kept: wide again, the sidebar stands again.
  await page.setViewportSize({ height: 800, width: BESIDE_FROM })
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'open')
  await expect.poll(async () => (await box(view(page))).left).toBeGreaterThanOrEqual(SIDEBAR_WIDTH)

  // Hidden by the person, it stays hidden at any width.
  await hide(page).click()
  await page.setViewportSize({ height: 800, width: 1_100 })
  await page.setViewportSize({ height: 800, width: 1_440 })
  await atRest(page)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')
})

test('pointing at the button of the hidden sidebar shows it over the view; a click sets it beside the view', async ({ page }) => {
  await start(page, { height: 800, width: 1_440 })
  await hide(page).click()
  await page.mouse.move(700, 500)
  await atRest(page)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')
  const rest = await box(view(page))
  expect(rest.left).toBeLessThanOrEqual(1)

  // A pointer that only passes the button opens nothing.
  const button = await show(page).boundingBox()
  if (!button) throw new Error('The button of the sidebar has no box.')
  const onButton = { x: button.x + button.width / 2, y: button.y + button.height / 2 }
  await page.evaluate(() => {
    const seen = window as unknown as { sidebarStates: string[] }
    seen.sidebarStates = []
    const frame = document.querySelector('[data-frame]')
    if (!frame) return
    new MutationObserver(() => seen.sidebarStates.push(frame.getAttribute('data-sidebar') ?? ''))
      .observe(frame, { attributeFilter: ['data-sidebar'], attributes: true })
  })
  await page.mouse.move(onButton.x, onButton.y)
  await page.mouse.move(700, 500)
  await page.waitForTimeout(400)
  expect(await page.evaluate(() => (window as unknown as { sidebarStates: string[] }).sidebarStates)).toEqual([])
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')

  // Resting on it shows the sidebar over the view, which keeps its width.
  await page.mouse.move(onButton.x, onButton.y)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'floating')
  await atRest(page)
  expect(await box(view(page))).toEqual(rest)
  await expect(show(page)).toHaveAttribute('aria-expanded', 'true')

  // It stays while the pointer is on it and can be used there.
  await page.mouse.move(120, 400, { steps: 4 })
  await page.waitForTimeout(700)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'floating')
  await sidebar(page).getByRole('button', { name: 'Vorlagen' }).click()
  await expect(frame(page)).toHaveAttribute('data-view', 'prompt-library')
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'floating')

  // It stays while a menu it opened is open, wherever the pointer is.
  await sidebar(page).locator('[data-account-trigger]').click()
  await expect(page.getByRole('menu')).toBeVisible()
  await page.mouse.move(900, 300, { steps: 4 })
  await page.waitForTimeout(700)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'floating')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)

  // Off it, it leaves.
  await page.mouse.move(120, 400)
  await page.mouse.move(900, 500, { steps: 4 })
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')

  // Shown again, a click on its button sets it beside the view.
  await page.mouse.move(onButton.x, onButton.y)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'floating')
  await page.mouse.click(onButton.x, onButton.y)
  await atRest(page)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'open')
  expect((await box(view(page))).left).toBeGreaterThanOrEqual(SIDEBAR_WIDTH)
  await page.mouse.move(900, 500, { steps: 4 })
  await page.waitForTimeout(700)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'open')
})

test('in a narrow window a click on the button holds the sidebar that pointing showed', async ({ page }) => {
  await start(page, { height: 800, width: 1_100 })
  const button = await show(page).boundingBox()
  if (!button) throw new Error('The button of the sidebar has no box.')
  const onButton = { x: button.x + button.width / 2, y: button.y + button.height / 2 }
  const rest = await box(view(page))
  await page.mouse.move(onButton.x, onButton.y)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'floating')
  await page.mouse.click(onButton.x, onButton.y)
  await page.mouse.move(900, 500, { steps: 4 })
  await page.waitForTimeout(700)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'floating')
  expect(await box(view(page))).toEqual(rest)
  await page.mouse.click(900, 500)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')
})

test('the keyboard opens the sidebar with its button and nothing opens by focus alone', async ({ page }) => {
  await start(page, { height: 800, width: 1_440 })
  await hide(page).click()
  await page.mouse.move(700, 500)
  await atRest(page)
  await show(page).focus()
  await page.waitForTimeout(500)
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'closed')
  await page.keyboard.press('Enter')
  await expect(frame(page)).toHaveAttribute('data-sidebar', 'open')
})
