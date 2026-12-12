import { expect, test, type Locator, type Page } from '@playwright/test'

import { installBackendFreeDiscoveryRoutes } from './demoApp'

// The question: can the person set the sidebar's width at its edge, by
// pointer and by keyboard, within its limits, does the browser keep the
// width over a reload, and does a double click return to the default?
// Each test runs in a fresh browser context, so nothing is kept before it.

const DEFAULT_WIDTH = 244
const NARROWEST = 224
const WIDEST = 448

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 800, width: 1_280 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(sidebar(page)).toBeVisible()
})

function sidebar(page: Page): Locator {
  return page.locator('[data-frame-sidebar]')
}

function edge(page: Page): Locator {
  return page.getByRole('separator', { name: 'Breite der Seitenleiste anpassen' })
}

async function widthOf(locator: Locator): Promise<number> {
  return locator.evaluate((element) => Math.round(element.getBoundingClientRect().width))
}

/** Pulls the edge by `offset` pixels with the mouse, from a whole pixel on its line. */
async function pull(page: Page, offset: number, during?: () => Promise<void>) {
  const box = await edge(page).boundingBox()
  if (!box) throw new Error('The sidebar edge has no box.')
  const x = Math.round(box.x + box.width / 2)
  const y = Math.round(box.y + box.height / 2)
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + offset, y, { steps: 6 })
  await during?.()
  await page.mouse.up()
}

test('pulling the edge sets the width, a reload keeps it, a double click restores the default', async ({ page }) => {
  expect(await widthOf(sidebar(page))).toBe(DEFAULT_WIDTH)

  await pull(page, 80, async () => {
    // While pulled, the line takes the brand colour and the width follows
    // the pointer without easing.
    await expect(edge(page)).toHaveAttribute('data-separator', 'drag')
    await expect(page.locator('[data-frame]')).toHaveAttribute('data-resizing', 'true')
    expect(await widthOf(sidebar(page))).toBe(DEFAULT_WIDTH + 80)
  })
  await expect(edge(page)).not.toHaveAttribute('data-separator', 'drag')
  expect(await widthOf(sidebar(page))).toBe(DEFAULT_WIDTH + 80)
  await expect(edge(page)).toHaveAttribute('aria-valuenow', String((DEFAULT_WIDTH + 80) / 16))

  await page.reload({ waitUntil: 'domcontentloaded' })
  await expect(sidebar(page)).toBeVisible()
  await expect.poll(() => widthOf(sidebar(page))).toBe(DEFAULT_WIDTH + 80)

  await edge(page).dblclick()
  await expect.poll(() => widthOf(sidebar(page))).toBe(DEFAULT_WIDTH)
  await page.reload({ waitUntil: 'domcontentloaded' })
  await expect(sidebar(page)).toBeVisible()
  await expect.poll(() => widthOf(sidebar(page))).toBe(DEFAULT_WIDTH)
})

test('the edge stops at the narrowest and widest width and follows the arrow keys', async ({ page }) => {
  await pull(page, -200)
  expect(await widthOf(sidebar(page))).toBe(NARROWEST)
  await pull(page, 600)
  expect(await widthOf(sidebar(page))).toBe(WIDEST)

  await edge(page).focus()
  await page.keyboard.press('Home')
  await expect.poll(() => widthOf(sidebar(page))).toBe(NARROWEST)
  await page.keyboard.press('ArrowRight')
  await expect.poll(() => widthOf(sidebar(page))).toBe(NARROWEST + 16)
  await page.keyboard.press('ArrowLeft')
  await expect.poll(() => widthOf(sidebar(page))).toBe(NARROWEST)
  await page.keyboard.press('End')
  await expect.poll(() => widthOf(sidebar(page))).toBe(WIDEST)
  await expect(edge(page)).toHaveAttribute('aria-valuenow', '28')
})

test('the hidden sidebar keeps its width and puts its edge out of reach', async ({ page }) => {
  await pull(page, 40)
  await page.getByRole('button', { name: 'Seitenleiste ausblenden' }).click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-sidebar', 'closed')
  await expect(page.locator('[data-frame-edge]')).toHaveAttribute('inert', '')
  await expect.poll(() => widthOf(sidebar(page))).toBe(0)
  // The line goes with the sidebar: no stray seam at the window's edge.
  await expect(page.locator('[data-frame-edge]')).toHaveCSS('background-color', 'rgba(0, 0, 0, 0)')

  await page.getByRole('button', { name: 'Seitenleiste einblenden' }).click()
  await expect.poll(() => widthOf(sidebar(page))).toBe(DEFAULT_WIDTH + 40)
  await expect(page.locator('[data-frame-edge]')).not.toHaveAttribute('inert', '')
})
