import { expect, test, type Page } from '@playwright/test'

import { installBackendFreeDiscoveryRoutes, openView } from './demoApp'

/** The server takes at most 1 KB for one file. */
const LIMIT = 1_024

/** A file a person might choose, of the size given. */
const sized = (name: string, bytes: number) => ({
  buffer: Buffer.from('x'.repeat(bytes), 'utf8'),
  mimeType: 'text/plain',
  name,
})

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page, { files: { max_file_bytes: LIMIT } })
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 900, width: 1_440 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(page.locator('[data-account-trigger]:visible')).toBeVisible()
})

const refusal = (page: Page) => page.locator('[data-upload-refused]:visible')
const REFUSAL = 'Zu groß zum Hochladen (höchstens 1 KB): gross.txt'

test('the library leaves a file larger than the server takes behind and says so', async ({ page }) => {
  await openView(page, 'Ressourcen')
  const resources = page.locator('[data-resources]')
  const [chooser] = await Promise.all([
    page.waitForEvent('filechooser'),
    resources.locator('[data-files-upload]').click(),
  ])
  await chooser.setFiles([sized('klein.txt', 10), sized('gross.txt', LIMIT + 1)])

  await expect(refusal(page)).toHaveText(REFUSAL)
  // Only the file that fits asks where it should go, and only it arrives.
  const place = page.getByRole('dialog', { name: 'Wohin mit der Datei?' })
  await place.locator('[data-place-target]').first().click()
  const rows = resources.locator('[data-files-list] [data-list-row]')
  await expect(rows.filter({ hasText: 'klein.txt' })).toHaveCount(1)
  await expect(rows.filter({ hasText: 'gross.txt' })).toHaveCount(0)

  await refusal(page).getByRole('button', { name: 'Schließen' }).click()
  await expect(refusal(page)).toHaveCount(0)
})

test('the editor assistant leaves an attachment larger than the server takes behind and says so', async ({ page }) => {
  await openView(page, 'Editor')
  await page.locator('[data-editor-tree-toolbar]:visible').getByRole('button', { exact: true, name: 'Neues Dokument' }).click()
  const [chooser] = await Promise.all([
    page.waitForEvent('filechooser'),
    page.getByRole('button', { exact: true, name: 'Dateien anhängen' }).click(),
  ])
  await chooser.setFiles([sized('klein.txt', 10), sized('gross.txt', LIMIT + 1)])

  await expect(refusal(page)).toHaveText(REFUSAL)
  // The file that fits stands among the attachments; the other one nowhere.
  await openView(page, 'Ressourcen')
  const rows = page.locator('[data-resources] [data-files-list] [data-list-row]')
  await expect(rows.filter({ hasText: 'klein.txt' })).toHaveCount(1)
  await expect(rows.filter({ hasText: 'gross.txt' })).toHaveCount(0)
})
