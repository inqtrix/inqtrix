import { expect, test, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: is the sidebar one thing? Beside the view, over the view in
// a narrow window and as the phone's drawer it has to show the same parts at
// the same places on the same ground, and its lists have to be built alike.
// A form that is drawn on its own drifts; this measures the forms against
// each other.

const FRAME = '[data-frame]'
const DRAWER = '[data-frame-drawer]'
const CORNER = '[data-frame-corner]'
const SIDEBAR_BUTTON = 'button[aria-controls="frame-sidebar"]'
const LENS = 'button[data-frame-search]'

type Box = { h: number; w: number; x: number; y: number }
type Parts = Record<string, Box | null>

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
  await openView(page, 'Vorlagen')
})

/** Waits until nothing under `scope` moves any more. */
async function atRest(page: Page, scope: string): Promise<void> {
  await page.locator(scope).first().evaluate((node) => Promise.all(
    node.getAnimations({ subtree: true })
      .filter((animation) => Number.isFinite(animation.effect?.getComputedTiming().endTime))
      .map((animation) => animation.finished.catch(() => undefined)),
  ))
}

/** Where the named parts stand under `scope`; a part that does not show is
 * null. The account is measured from the window's foot, which it keeps. */
async function partsOf(page: Page, scope: string, selectors: Record<string, string>): Promise<Parts> {
  await atRest(page, scope)
  return page.locator(scope).first().evaluate((root, wanted) => {
    const round = (value: number) => Math.round(value * 2) / 2
    const shows = (node: Element) => {
      const rect = node.getBoundingClientRect()
      return rect.width > 0 && rect.height > 0 && rect.right > 0 && getComputedStyle(node).visibility !== 'hidden'
    }
    return Object.fromEntries(Object.entries(wanted).map(([name, selector]) => {
      const node = Array.from(root.querySelectorAll(selector)).find(shows)
      if (!node) return [name, null]
      const rect = node.getBoundingClientRect()
      const y = name === 'account' ? window.innerHeight - rect.bottom : rect.top
      return [name, { h: round(rect.height), w: round(rect.width), x: round(rect.left), y: round(y) }]
    }))
  }, selectors)
}

const SIDEBAR_PARTS = {
  account: '[data-frame-account]',
  brand: '.inqtrix-frame-brand',
  create: 'button[aria-label="Neue Sitzung"]',
  firstRow: '[data-frame-areas] button',
  lens: LENS,
  listHead: '[data-explorer-head]',
  listRow: '.inqtrix-explorer-list button',
  sidebarButton: SIDEBAR_BUTTON,
  switch: '[role="group"][aria-label="Arbeitsfläche"]',
}

/** Ground, line and shadow of the sidebar that lies over the view. */
async function lookOf(page: Page, panel: string): Promise<{ ground: string; shadow: string; width: number }> {
  return page.locator(panel).first().evaluate((node) => {
    const style = getComputedStyle(node)
    return { ground: style.backgroundColor, shadow: style.boxShadow, width: node.getBoundingClientRect().width }
  })
}

async function openDrawer(page: Page): Promise<void> {
  await page.locator(`${CORNER} ${SIDEBAR_BUTTON}`).click()
  await expect(page.locator(DRAWER)).toBeVisible()
  await atRest(page, DRAWER)
}

async function closeDrawer(page: Page): Promise<void> {
  await page.locator(`${DRAWER} ${SIDEBAR_BUTTON}`).click()
  await expect(page.locator(DRAWER)).toHaveCount(0)
}

test('the sidebar shows the same parts at the same places beside the view, over it and as the phone\'s drawer', async ({ page }) => {
  const beside = await partsOf(page, FRAME, SIDEBAR_PARTS)
  // Every part is there, and "+ New" stands in the rows, not in the corner.
  for (const [name, box] of Object.entries(beside)) {
    if (name === 'create') expect(box, name).toBeNull()
    else expect(box, name).not.toBeNull()
  }

  await page.setViewportSize({ height: 768, width: 1100 })
  await expect(page.locator(FRAME)).toHaveAttribute('data-sidebar', 'closed')
  await page.locator(`${CORNER} ${SIDEBAR_BUTTON}`).click()
  await expect(page.locator(FRAME)).toHaveAttribute('data-sidebar', 'floating')
  expect(await partsOf(page, FRAME, SIDEBAR_PARTS)).toEqual(beside)
  const over = await lookOf(page, '.inqtrix-frame-panel')
  await page.keyboard.press('Escape')

  for (const [width, height] of [[768, 1024], [390, 844]] as const) {
    await page.setViewportSize({ height, width })
    await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
    await openDrawer(page)
    expect(await partsOf(page, DRAWER, SIDEBAR_PARTS), `drawer at ${width}`).toEqual(beside)
    // On the same ground, with the same line and shadow, as wide.
    expect(await lookOf(page, DRAWER), `drawer at ${width}`).toEqual(over)
    await closeDrawer(page)
  }
})

test('where the sidebar is away the corner is the same in a narrow window and on a phone', async ({ page }) => {
  const cornerParts = {
    brand: '.inqtrix-frame-brand',
    create: 'button[aria-label="Neue Sitzung"]',
    lens: LENS,
    sidebarButton: SIDEBAR_BUTTON,
    switch: '[role="group"][aria-label="Arbeitsfläche"]',
  }
  await page.setViewportSize({ height: 768, width: 1100 })
  await expect(page.locator(FRAME)).toHaveAttribute('data-sidebar', 'closed')
  const narrow = await partsOf(page, CORNER, cornerParts)
  expect(narrow.create).not.toBeNull()
  // The switch stands in the sidebar, not in the corner.
  expect(narrow.switch).toBeNull()
  expect(narrow.brand!.x).toBeLessThan(narrow.sidebarButton!.x)
  expect(narrow.sidebarButton!.x).toBeLessThan(narrow.lens!.x)
  expect(narrow.lens!.x).toBeLessThan(narrow.create!.x)

  for (const [width, height] of [[768, 1024], [390, 844]] as const) {
    await page.setViewportSize({ height, width })
    await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
    expect(await partsOf(page, CORNER, cornerParts), `corner at ${width}`).toEqual(narrow)
  }

  // The drawer's corner lies exactly over it, so nothing jumps when it opens.
  await openDrawer(page)
  const { create, ...staying } = narrow
  expect(create).not.toBeNull()
  expect(await partsOf(page, DRAWER, { brand: cornerParts.brand, lens: LENS, sidebarButton: SIDEBAR_BUTTON }))
    .toEqual({ brand: staying.brand, lens: staying.lens, sidebarButton: staying.sidebarButton })
})

test('the lens opens the search window from the drawer and from the top row alike', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
  const drawer = page.locator(DRAWER)
  const search = page.locator('[data-window][data-size="search"]')

  // The list in the drawer has no search field of its own.
  await openDrawer(page)
  await expect(drawer.getByRole('searchbox')).toHaveCount(0)
  // The lens in the drawer closes the drawer for the search, which fills
  // the screen as every window does on a phone, the keyboard in its field.
  await drawer.locator(LENS).click()
  await expect(drawer).toHaveCount(0)
  await expect(search).toBeVisible()
  await expect(page.getByRole('combobox', { name: 'Suchen' })).toBeFocused()
  await expect.poll(() => search.evaluate((node) => {
    const box = node.getBoundingClientRect()
    return [Math.round(box.width), Math.round(box.height)]
  })).toEqual([390, 844])
  // Closed, the keyboard returns to the lens of the top row, which opens
  // the search as well.
  await page.keyboard.press('Escape')
  await expect(search).toHaveCount(0)
  await expect(page.locator(`${CORNER} ${LENS}`)).toBeFocused()
  await page.locator(`${CORNER} ${LENS}`).click()
  await expect(search).toBeVisible()
})

test('every list of the sidebar starts with its head, then its rows', async ({ page }) => {
  const anatomy = () => page.locator(`${FRAME} [data-frame-slot]`).evaluate((slot) => {
    const head = slot.querySelector('[data-explorer-head]')!.getBoundingClientRect()
    const rows = slot.querySelector('.inqtrix-explorer-list')!.getBoundingClientRect()
    const icons = Array.from(slot.querySelectorAll('[data-explorer-head] button svg'))
      .map((icon) => Math.round(icon.getBoundingClientRect().width))
    return {
      fields: slot.querySelectorAll('[role="searchbox"]').length,
      headHeight: Math.round(head.height),
      headStart: Math.round(head.left - slot.getBoundingClientRect().left),
      icons: [...new Set(icons)],
      rowsBelowHead: Math.round(rows.top - head.bottom),
    }
  })
  const sessions = await anatomy()
  // The rows stand right under the head they belong to; no list has a
  // search field of its own, the corner's lens opens the app's search.
  expect(sessions.rowsBelowHead).toBe(0)
  expect(sessions.fields).toBe(0)
  // One size for every icon of a head.
  expect(sessions.icons).toEqual([16])

  await page.locator(FRAME).getByRole('button', { exact: true, name: 'Editor' }).first().click()
  await expect(page.locator(FRAME)).toHaveAttribute('data-view', 'editor')
  expect(await anatomy()).toEqual(sessions)

  // What a head offers stands in one order: what it creates, then how it sorts.
  const order = (labels: string[]) => labels.findIndex((label) => label.startsWith('Sortierung')) - labels.findIndex((label) => label === 'Neuer Ordner')
  const labelsOf = () => page.locator(`${FRAME} [data-explorer-head] button`).evaluateAll((buttons) => buttons.map((button) => button.getAttribute('aria-label') ?? ''))
  expect(order(await labelsOf())).toBe(1)
  await page.locator(FRAME).getByRole('button', { exact: true, name: 'Agent Desk' }).first().click()
  await expect(page.locator(FRAME)).toHaveAttribute('data-view', 'agent')
  expect(order(await labelsOf())).toBe(1)
})

test('the drawer comes and goes as the sidebar does, and is gone once it has left', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
  await page.locator(`${CORNER} ${SIDEBAR_BUTTON}`).click()
  const drawer = page.locator(DRAWER)
  // It slides in from the window's start on the sidebar's own motion.
  const motion = await drawer.evaluate((node) => {
    const animation = node.getAnimations()[0]
    const timing = animation?.effect?.getComputedTiming()
    return { duration: timing?.duration, name: (animation as CSSAnimation | undefined)?.animationName }
  })
  const sidebarMotion = await page.evaluate(() => getComputedStyle(document.documentElement).getPropertyValue('--motion-panel').trim())
  expect(motion.name).toBe('inqtrix-frame-drawer-enter')
  expect(sidebarMotion.startsWith(`${motion.duration}ms`)).toBe(true)
  await atRest(page, DRAWER)
  expect((await drawer.boundingBox())!.x).toBe(0)

  // A press on the veil closes it; it slides away and leaves the page.
  await page.mouse.click(360, 400)
  await expect(drawer).toHaveCount(0)
  await expect(page.locator(`${CORNER} ${SIDEBAR_BUTTON}`)).toHaveAttribute('aria-expanded', 'false')
})
