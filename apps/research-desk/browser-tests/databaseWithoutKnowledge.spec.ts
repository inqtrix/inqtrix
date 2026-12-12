import { expect, test, type Page } from '@playwright/test'

const fixturePath = '/browser-tests/fixtures/index-pause.html'

/** The sheet of the open index. */
const sheet = (page: Page) => page.locator('[data-sheet="index"]')

test.beforeEach(async ({ page }) => {
  page.on('pageerror', (error) => {
    throw error
  })
})

/** Closes the sheet of the index and waits until it has left: the switch of
 * the page stands elsewhere once the page has its whole room again. */
async function closeSheet(page: Page) {
  await sheet(page).locator('[data-sheet-close]').click()
  await expect(sheet(page)).toHaveCount(0)
  await page.evaluate(() => Promise.all(
    document.getAnimations().map((animation) => animation.finished.catch(() => undefined)),
  ))
}

/** Uploads a note through the page's button, says where it should go (the
 * page has two collections and asks), and waits until it is read. */
async function uploadNote(page: Page) {
  const [chooser] = await Promise.all([
    page.waitForEvent('filechooser'),
    page.locator('[data-files-upload]').click(),
  ])
  await chooser.setFiles([{ buffer: Buffer.from('A note on the matter.\n', 'utf8'), mimeType: 'text/plain', name: 'note.txt' }])
  await page.getByRole('dialog', { name: 'Where should the file go?' }).locator('[data-place-target]').first().click()
  const row = page.locator('[data-files-list] [data-list-row]').filter({ hasText: 'note.txt' })
  await expect(row.locator('[data-file-state="none"]')).toBeVisible()
}

/** No API answers: the database view must work from its own state. */
async function serveNothing(page: Page) {
  await page.route(
    (url) => url.pathname.startsWith('/v1/') || url.pathname.startsWith('/api/'),
    (route) => route.fulfill({ json: {}, status: 404 }),
  )
}

const withoutKnowledge = [
  {
    mode: 'Knowledge switched off',
    notice: 'The knowledge is switched off on this server.',
    reason: 'operator_disabled',
  },
  {
    mode: 'Store of the knowledge unreachable',
    notice: 'The store of the knowledge is not answering right now.',
    reason: 'store_unreachable',
  },
] as const

for (const { mode, notice, reason } of withoutKnowledge) {
  test(`without a knowledge base (${reason}) indexes are read-only and say why`, async ({ page }) => {
    // The index already lives on the server and none of its three documents
    // is embedded: with knowledge working every build action would be on
    // offer, here none may be, and the reason has to be in view.
    await serveNothing(page)
    await page.goto(`${fixturePath}?knowledge=${reason}&emptyIndex=1`)

    // The page says above its cards why nothing is built: a yellow dot with
    // the name of the reason, and a sentence on what it means. The cards stay
    // to be read; the one that would create an index is not there.
    const said = page.locator('[data-knowledge-unavailable="above"]')
    await expect(said).toHaveText(mode)
    await expect(said).toHaveAttribute('data-state-tone', 'attention')
    await expect(page.locator('[data-knowledge-unavailable-says]')).toContainText(notice)
    await expect(page.locator('[data-knowledge-intro]')).not.toContainText('What the agent can find')
    await expect(page.locator('[data-knowledge-card]')).toHaveCount(2)
    await expect(page.locator('[data-knowledge-new]')).toHaveCount(0)
    await expect(page.getByText('Create an index')).toHaveCount(0)
    // The reason stands above the cards, the sentence between the two.
    const order = await page.evaluate(() => ['[data-knowledge-unavailable="above"]', '[data-knowledge-unavailable-says]', '[data-knowledge-card]']
      .map((selector) => document.querySelector(selector)!.getBoundingClientRect())
      .map((box) => [Math.round(box.top), Math.round(box.bottom)]))
    expect(order[0][1]).toBeLessThanOrEqual(order[1][0])
    expect(order[1][1]).toBeLessThanOrEqual(order[2][0])

    await page.getByRole('button', { name: 'Verträge 3' }).click()
    const band = sheet(page).locator('[data-index-notice="read-only"]')
    await expect(band).toContainText(mode)
    await expect(band).toContainText(notice)
    await expect(sheet(page).locator('[data-index-main]')).toHaveText('Take in 3 files')
    await expect(sheet(page).locator('[data-index-main]')).toBeDisabled()
    await expect(sheet(page).getByRole('button', { name: 'Add files' })).toBeDisabled()
    await expect(sheet(page).locator('[data-index-model]')).toBeDisabled()
    // The open row of a waiting file offers to take it out, not to take it in.
    await sheet(page).locator('[data-index-file]').first().locator('[data-list-name]').click()
    await expect(sheet(page).locator('[data-member-remove]')).toBeVisible()
    await expect(sheet(page).locator('[data-member-index]')).toHaveCount(0)

    // An index without documents takes none either.
    await page.locator('[data-knowledge-card]').filter({ hasText: 'Leer' }).click()
    await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText('Leer')
    await expect(sheet(page).locator('[data-index-says]')).toContainText('The index holds no file yet.')
    await expect(sheet(page).getByRole('button', { name: 'Add files' })).toBeDisabled()
    await expect(sheet(page).locator('[data-index-main]')).toBeDisabled()

    // The files stay to be used as ever; no way leads from them into the
    // knowledge, neither from checked files nor from the sheet of a file.
    await closeSheet(page)
    await page.getByRole('radio', { name: 'Files' }).click()
    const rows = page.locator('[data-files-list] [data-list-row]')
    await rows.first().getByRole('checkbox').click()
    const bar = page.locator('[data-selection-bar]')
    await expect(bar.locator('[data-selection-delete]')).toBeVisible()
    await expect(bar.locator('[data-selection-knowledge]')).toHaveCount(0)
    await bar.locator('[data-selection-clear]').click()
    // A file can be uploaded, and the page offers it to no knowledge.
    await uploadNote(page)
    await expect(page.locator('[data-upload-hint]')).toHaveCount(0)
    await rows.first().locator('[data-list-name]').click()
    const file = page.locator('[data-sheet="file"]')
    await expect(file.locator('[data-fact="knowledge"] [data-file-state]')).toBeVisible()
    await expect(file.locator('[data-file-to-knowledge]')).toHaveCount(0)
  })
}

test('the demo still builds its index with the local simulator', async ({ page }) => {
  // The same page without a server and without a reason is the demo: every
  // action stays on offer and the simulator carries the build to the end.
  await serveNothing(page)
  await page.goto(`${fixturePath}?knowledge=demo`)

  await expect(page.locator('[data-knowledge-new]')).toBeEnabled()
  await page.getByRole('button', { name: 'Verträge 3' }).click()
  await expect(sheet(page).locator('[data-index-notice]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-fact="built"]')).toHaveText('Demonstration without a server')
  await expect(sheet(page).getByRole('button', { name: 'Add files' })).toBeEnabled()
  // A waiting file can be taken in by itself, from its open row.
  await sheet(page).locator('[data-index-file]').first().locator('[data-list-name]').click()
  await expect(sheet(page).locator('[data-member-index]')).toHaveText('Take in now')
  await sheet(page).locator('[data-index-main]').click()

  await expect(sheet(page).locator('[data-index-main]')).toHaveText('Build anew', { timeout: 10_000 })
  await expect(sheet(page).locator('[data-index-main]')).toBeEnabled()
  await expect(sheet(page).locator('[data-member-state="in"]')).toHaveCount(3)

  // And the files lead into the knowledge, from the bar and from their sheet.
  await expect(page.locator('[data-knowledge-unavailable]')).toHaveCount(0)
  await closeSheet(page)
  await page.getByRole('radio', { name: 'Files' }).click()
  const rows = page.locator('[data-files-list] [data-list-row]')
  await rows.first().getByRole('checkbox').click()
  await expect(page.locator('[data-selection-bar] [data-selection-knowledge]')).toHaveText('Add to the knowledge')
  await page.locator('[data-selection-bar] [data-selection-clear]').click()
  // A file that is uploaded is offered to the one index there is, by its name.
  await uploadNote(page)
  const offer = page.locator('[data-upload-hint]')
  await expect(offer.locator('[data-upload-hint-ready]')).toHaveText('1 file is ready.')
  await expect(offer.locator('[data-upload-hint-ask]')).toHaveText('Should it go into the knowledge “Verträge”, so that the agent finds it?')
  await expect(offer.getByRole('button')).toHaveText(['Later', 'Add'])
  await rows.first().locator('[data-list-name]').click()
  await expect(page.locator('[data-sheet="file"] [data-file-to-knowledge]')).toHaveText('Add to the knowledge')
})
