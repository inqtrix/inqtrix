import { expect, test } from '@playwright/test'

import { closeSettings, installBackendFreeDiscoveryRoutes, openArea, openSettings, settingsWindow } from './demoApp'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    // This spec addresses the desk by its German labels, so it states the
    // language instead of inheriting the English first-render fallback.
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  page.on('pageerror', (error) => {
    throw error
  })
})

test('mobile file library keeps its primary upload action fully visible', async ({ page }) => {
  const consoleErrors: string[] = []
  const consoleWarnings: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'error') consoleErrors.push(message.text())
    if (message.type() === 'warning') consoleWarnings.push(message.text())
  })
  // The same backend-free server as every other page of the desk.
  await installBackendFreeDiscoveryRoutes(page)

  await page.setViewportSize({ height: 844, width: 390 })
  await page.goto('/')

  // The demo is turned on from the page under test: an open Agent Desk would
  // open one of the demo's sessions behind the settings, whose formulas add
  // a browser's own notices to the console this test keeps empty.
  await openArea(page, 'Ressourcen')
  await openSettings(page, 'Allgemein')
  const demoMode = settingsWindow(page).getByRole('switch', { name: 'Demo-Modus' })
  await expect(demoMode).not.toBeChecked()
  await demoMode.click()

  // The settings stay open over the replaced workspace and show the control
  // that owns the state, so this cannot pass on a merely seeded or otherwise
  // similar-looking database screen.
  await expect(demoMode).toBeChecked()
  await closeSettings(page)
  await openArea(page, 'Ressourcen')
  await expect(page.locator('[data-files-count]')).toHaveText('59 Dateien')

  const primaryUpload = () => page
    .getByRole('button', { exact: true, name: 'Hochladen' })
    .filter({ hasText: 'Hochladen' })

  for (const width of [320, 390, 607, 768, 1_280]) {
    await page.setViewportSize({ height: 844, width })
    const upload = primaryUpload()
    await expect(upload).toHaveCount(1)
    await expect(upload).toBeVisible()

    const geometry = await upload.evaluate((element) => {
      const rect = element.getBoundingClientRect()
      let clippingAncestor: HTMLElement | null = element.parentElement
      while (clippingAncestor) {
        const overflowX = getComputedStyle(clippingAncestor).overflowX
        if (overflowX === 'hidden' || overflowX === 'clip') break
        clippingAncestor = clippingAncestor.parentElement
      }
      if (!clippingAncestor) {
        throw new Error('The file-library action has no bounded workspace ancestor')
      }
      return {
        action: {
          bottom: rect.bottom,
          left: rect.left,
          right: rect.right,
          top: rect.top,
          width: rect.width,
        },
        workspace: {
          clientWidth: clippingAncestor.clientWidth,
          scrollWidth: clippingAncestor.scrollWidth,
        },
      }
    })

    expect(geometry.action.left).toBeGreaterThanOrEqual(0)
    expect(geometry.action.right).toBeLessThanOrEqual(width)
    expect(geometry.action.top).toBeGreaterThanOrEqual(0)
    expect(geometry.action.bottom).toBeLessThanOrEqual(844)
    // In a narrow place the action shows its sign alone, at the height of a
    // control of the compact density.
    expect(geometry.action.width).toBeGreaterThanOrEqual(30)
    expect(geometry.workspace.scrollWidth).toBeLessThanOrEqual(
      geometry.workspace.clientWidth,
    )
  }

  await page.setViewportSize({ height: 844, width: 390 })
  // The frame follows the window with the browser's next word on its width.
  // Until it stands as the phone's, parts still mount, and one that mounts
  // under reduced motion makes the motion library say so in the console.
  await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
  await expect(page.locator('.inqtrix-frame-bar')).toBeVisible()
  await page.emulateMedia({ reducedMotion: 'reduce' })
  expect(await page.evaluate(() => (
    window.matchMedia('(prefers-reduced-motion: reduce)').matches
  ))).toBe(true)
  await primaryUpload().focus()
  await expect(primaryUpload()).toBeFocused()
  const fileChooser = page.waitForEvent('filechooser')
  await primaryUpload().press('Enter')
  await fileChooser
  expect(consoleErrors).toEqual([])
  expect(consoleWarnings).toEqual([])
})
