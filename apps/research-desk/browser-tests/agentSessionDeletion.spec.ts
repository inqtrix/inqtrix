import { expect, test, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: does deleting a session or a session folder in the Agent
// Desk's sidebar ask once, keep everything on "Abbrechen" and delete on
// "Löschen"? A deleted session cannot be brought back, and a deleted folder
// sets its sessions loose.

function sidebar(page: Page) {
  return page.getByRole('complementary', { name: 'Sitzungen' }).filter({ visible: true })
}

async function prepare(page: Page) {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 900, width: 1_440 })
}

test.describe('a session on the server', () => {
  const SESSION = { created_at: 1_795_100_000, group_id: null, id: 'agent-session-alpha', title: 'Marktanalyse Alpha', updated_at: 1_795_100_000 }
  const deletions: string[] = []

  test.beforeEach(async ({ page }) => {
    deletions.length = 0
    await prepare(page)
    await page.route(/\/v1\/agent-session-groups(?:\?.*)?$/, (route) => (
      route.request().method() === 'GET' ? route.fulfill({ json: { data: [] } }) : route.fallback()
    ))
    await page.route(/\/v1\/agent-sessions(?:\?.*)?$/, (route) => (
      route.request().method() === 'GET' ? route.fulfill({ json: { data: deletions.length ? [] : [SESSION] } }) : route.fallback()
    ))
    await page.route(/\/v1\/agent-sessions\/[^/?]+$/, (route) => {
      const id = new URL(route.request().url()).pathname.split('/').pop() ?? ''
      if (route.request().method() === 'GET' && id === SESSION.id) {
        return route.fulfill({ json: { ...SESSION, items_json: '{}' } })
      }
      if (route.request().method() !== 'DELETE') return route.fallback()
      deletions.push(id)
      return route.fulfill({ status: 204 })
    })
    await page.goto('/', { waitUntil: 'domcontentloaded' })
    await expect(page.locator('[data-account-trigger]:visible')).toBeVisible()
    await openView(page, 'Agent Desk')
  })

  test('deleting it asks first, keeps it on cancel and deletes it on confirm', async ({ page }) => {
    const row = sidebar(page).getByRole('button', { exact: true, name: SESSION.title })
    const remove = sidebar(page).getByRole('button', { exact: true, name: `Sitzung löschen: ${SESSION.title}` })
    const question = page.getByRole('dialog', { name: 'Sitzung löschen?' })
    await expect(row).toBeVisible()

    await row.hover()
    await remove.click()
    await expect(question).toContainText(`„${SESSION.title}“ wird gelöscht. Das lässt sich nicht rückgängig machen.`)
    await question.getByRole('button', { exact: true, name: 'Abbrechen' }).click()
    await expect(question).toHaveCount(0)
    await expect(row).toBeVisible()
    expect(deletions).toEqual([])

    await row.hover()
    await remove.click()
    await question.getByRole('button', { exact: true, name: 'Löschen' }).click()
    await expect(question).toHaveCount(0)
    await expect.poll(() => deletions).toEqual([SESSION.id])
    await expect(row).toHaveCount(0)
  })
})

test.describe('a folder of the demo', () => {
  test.beforeEach(async ({ page }) => {
    await prepare(page)
    await page.goto('/', { waitUntil: 'domcontentloaded' })
    await enableDemoMode(page)
    await openView(page, 'Agent Desk')
  })

  test('deleting it asks first and says that its sessions stay', async ({ page }) => {
    await sidebar(page).getByRole('button', { exact: true, name: 'Neuer Ordner' }).click()
    const folder = sidebar(page).locator('[data-agent-session-group-id]')
    const folderMenu = folder.getByRole('button', { exact: true, name: 'Menü' })
    const question = page.getByRole('dialog', { name: 'Ordner löschen?' })
    await expect(folder).toHaveCount(1)

    await folderMenu.click()
    await page.getByRole('menuitem', { name: 'Ordner löschen' }).click()
    await expect(question).toContainText('„Neuer Ordner“ wird gelöscht. Die Sitzungen darin bleiben erhalten und stehen danach ohne Ordner.')
    await question.getByRole('button', { exact: true, name: 'Abbrechen' }).click()
    await expect(question).toHaveCount(0)
    await expect(folder).toHaveCount(1)

    await folderMenu.click()
    await page.getByRole('menuitem', { name: 'Ordner löschen' }).click()
    await question.getByRole('button', { exact: true, name: 'Löschen' }).click()
    await expect(question).toHaveCount(0)
    await expect(folder).toHaveCount(0)
  })
})
