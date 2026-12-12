import { expect, test } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openSettings, settingsWindow } from './demoApp'

// The question: does an accepted share open at the place that keeps its kind?
// The demo seeds a knowledge collection as a waiting invitation; accepted and
// opened, it belongs among the resources, not in the Agent Desk.

test('an accepted share of a knowledge collection opens among the resources', async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  await page.setViewportSize({ height: 1_080, width: 1_600 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openSettings(page)

  const row = settingsWindow(page).locator('[data-share-row]').filter({ hasText: 'Marktstudien (Team)' })
  await row.getByRole('button', { name: 'Annehmen' }).click()
  // Accepted, the share moves among those shared with me, where it opens.
  await row.getByRole('button', { name: 'Öffnen' }).click()

  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'database')
})
