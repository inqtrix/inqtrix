import { expect, test, type Locator, type Page, type TestInfo } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes } from './demoApp'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.clear()
    window.sessionStorage.clear()
    // These specs address the desk by its German labels, so they state the
    // language instead of inheriting the English first-render fallback.
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
})

test('warm and prefetched desk targets never flash a structural fallback', async ({ page }, testInfo) => {
  test.setTimeout(180_000)
  const consoleErrors: string[] = []
  const requestFailures: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text())
  })
  page.on('requestfailed', (request) => {
    requestFailures.push(`${request.method()} ${request.url()}: ${request.failure()?.errorText ?? 'failed'}`)
  })
  await page.setViewportSize({ height: 1_100, width: 1_440 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)

  // Direct clicks, not openView: the test switches views in quick succession
  // on purpose and only waits where it says so.
  const surfaces = page.getByRole('group', { name: 'Arbeitsfläche' })
  const agent = surfaces.getByRole('button', { exact: true, name: 'Agent Desk' })
  const editor = surfaces.getByRole('button', { exact: true, name: 'Editor' })
  const resources = page.getByRole('navigation', { name: 'Bereiche' }).getByRole('button', { exact: true, name: 'Ressourcen' })

  await agent.click()
  await expect(agent).toHaveAttribute('aria-pressed', 'true')

  // First visit may still be a genuine structural cold start. Warm it before
  // measuring the cache contract; the second visit must not mount any fallback
  // in any engine.
  await editor.click()
  await expect(editor).toHaveAttribute('aria-pressed', 'true')
  const editorTextbox = page.getByRole('textbox', { name: 'Dokumentinhalt' })
  await expect(editorTextbox).toBeVisible({ timeout: 30_000 })

  await agent.click()
  await observeStructuralFallbacks(page)
  await editor.click()
  await expect(editor).toHaveAttribute('aria-pressed', 'true')
  await expect(editorTextbox).toBeVisible({ timeout: 30_000 })
  const editorRegion = editorTextbox.locator('xpath=ancestor::*[@data-structural-region][1]')
  await expect(editorRegion).toHaveAttribute('data-structural-state', 'ready')
  await expect(editorRegion).toHaveAttribute('data-structural-blockers', '0')
  await expect(editorRegion.locator('[data-structural-fallback]')).toHaveCount(0)
  expect(await structuralFallbackCount(page)).toBe(0)
  const editorStability = await probeRegionStability(editorRegion)
  expect(editorStability.maxVerticalDelta).toBeLessThanOrEqual(2)
  expect(editorStability.scrollHeightRange).toBeLessThanOrEqual(1)
  expect(editorStability.scrollTopRange).toBeLessThanOrEqual(1)
  expect(editorStability.disconnectedElements).toBe(0)
  await captureFrame(page, testInfo, 'editor-warm-settled')

  await agent.click()
  await resources.click()
  await editor.click()
  await expect(editor).toHaveAttribute('aria-pressed', 'true')
  await expect(editorTextbox).toBeVisible({ timeout: 30_000 })
  await expect(page.locator('[data-structural-fallback]')).toHaveCount(0)
  expect(await structuralFallbackCount(page)).toBe(0)
  const invalidMathSubscripts = await page.locator('msub').evaluateAll((elements) => (
    elements
      .filter((element) => element.children.length !== 2)
      .slice(0, 10)
      .map((element) => element.outerHTML)
  ))
  expect(invalidMathSubscripts).toEqual([])
  expect(
    consoleErrors,
    `invalid msub elements: ${JSON.stringify(invalidMathSubscripts)}`,
  ).toEqual([])
  expect(requestFailures).toEqual([])
})

test('reduced motion keeps warm navigation free of fallback and motion', async ({ page }) => {
  test.setTimeout(120_000)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.setViewportSize({ height: 720, width: 1_280 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)

  const surfaces = page.getByRole('group', { name: 'Arbeitsfläche' })
  const agent = surfaces.getByRole('button', { exact: true, name: 'Agent Desk' })
  const editor = surfaces.getByRole('button', { exact: true, name: 'Editor' })
  // Reduced motion changes presentation, not the cold/warm distinction. Warm
  // the target first, then prove its repeat navigation stays fallback-free.
  await editor.click()
  const editorTextbox = page.getByRole('textbox', { name: 'Dokumentinhalt' })
  await expect(editorTextbox).toBeVisible({ timeout: 30_000 })
  const region = editorTextbox.locator('xpath=ancestor::*[@data-structural-region][1]')
  await expect(region).toHaveAttribute('data-structural-state', 'ready', { timeout: 30_000 })
  await agent.click()
  await observeStructuralFallbacks(page)
  await editor.click()
  await expect(region).toHaveAttribute('data-structural-state', 'ready', { timeout: 30_000 })
  expect(await structuralFallbackCount(page)).toBe(0)
  expect(await page.evaluate(() => window.matchMedia('(prefers-reduced-motion: reduce)').matches)).toBe(true)
})

async function observeStructuralFallbacks(page: Page): Promise<void> {
  await page.evaluate(() => {
    const observed: number[] = []
    const observer = new MutationObserver((records) => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (!(node instanceof Element)) continue
          if (node.matches('[data-structural-fallback]') || node.querySelector('[data-structural-fallback]')) {
            observed.push(performance.now())
          }
        }
      }
    })
    observer.observe(document.documentElement, { childList: true, subtree: true })
    Object.assign(window, { __inqtrixStructuralFallbacks: observed })
  })
}

async function structuralFallbackCount(page: Page): Promise<number> {
  return await page.evaluate(() => (
    (window as typeof window & { __inqtrixStructuralFallbacks?: number[] })
      .__inqtrixStructuralFallbacks?.length ?? 0
  ))
}


async function probeRegionStability(region: Locator): Promise<{
  disconnectedElements: number
  distanceFromBottom: number
  maxVerticalDelta: number
  scrollHeightRange: number
  scrollTopRange: number
}> {
  return await region.evaluate(async (root) => {
    const candidates = [...root.querySelectorAll<HTMLElement>('h1,h2,h3,p,li,tr,[contenteditable="true"]')]
    const rootRect = root.getBoundingClientRect()
    const visible = candidates.filter((element) => {
      const rect = element.getBoundingClientRect()
      return rect.bottom > rootRect.top && rect.top < rootRect.bottom && rect.width > 20
    })
    const initial = new Map(visible.map((element) => {
      const rect = element.getBoundingClientRect()
      return [element, { bottom: rect.bottom, top: rect.top }]
    }))
    const scrollables = [...root.querySelectorAll<HTMLElement>('*')]
      .filter((element) => element.scrollHeight > element.clientHeight + 1)
      .sort((left, right) => (
        right.clientHeight * right.clientWidth - left.clientHeight * left.clientWidth
      ))
    const viewport = scrollables[0] ?? root
    const scrollTops = [viewport.scrollTop]
    const scrollHeights = [viewport.scrollHeight]
    let disconnectedElements = 0
    let maxVerticalDelta = 0
    const startedAt = performance.now()

    while (performance.now() - startedAt < 1_000) {
      await new Promise<void>((resolve) => requestAnimationFrame(() => resolve()))
      scrollTops.push(viewport.scrollTop)
      scrollHeights.push(viewport.scrollHeight)
      for (const [element, baseline] of initial) {
        if (!element.isConnected) {
          disconnectedElements += 1
          continue
        }
        const rect = element.getBoundingClientRect()
        maxVerticalDelta = Math.max(
          maxVerticalDelta,
          Math.abs(rect.top - baseline.top),
          Math.abs(rect.bottom - baseline.bottom),
        )
      }
    }

    return {
      disconnectedElements,
      distanceFromBottom: Math.abs(
        viewport.scrollHeight - viewport.clientHeight - viewport.scrollTop,
      ),
      maxVerticalDelta,
      scrollHeightRange: Math.max(...scrollHeights) - Math.min(...scrollHeights),
      scrollTopRange: Math.max(...scrollTops) - Math.min(...scrollTops),
    }
  })
}

async function captureFrame(page: Page, testInfo: TestInfo, name: string): Promise<void> {
  if (testInfo.project.name !== 'chromium') return
  const path = testInfo.outputPath(`${name}.png`)
  await page.screenshot({ path })
  await testInfo.attach(name, { contentType: 'image/png', path })
}
