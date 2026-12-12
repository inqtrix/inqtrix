import { expect, test, type Page } from '@playwright/test'

// The question: does a collection on the server open in the same sheet as an
// index, with what its owner can do with it: add files that the server then
// holds, take a document out or delete the collection only after a question,
// and find a document in a long list? And does the sheet say what the server
// refused?

const fixturePath = '/browser-tests/fixtures/index-pause.html'

/** The sheet that shows an index or a collection. */
const sheet = (page: Page) => page.locator('[data-sheet="index"]')
const documents = (page: Page) => sheet(page).locator('[data-collection-document]')

type Doc = { fileId: string; id: string; title: string }

type Server = {
  /** The documents the collection lists, read when the listing is asked for. */
  documents: () => Doc[]
  /** What was asked of the server besides listings: method and path. */
  asked: string[]
  /** Titles of the documents a person added, in the order they arrived. */
  started: string[]
}

/** A document job that completed at once. */
function completedJob(letter: string) {
  return {
    checkpoint: {},
    collection_id: 'kc_fix',
    completed_documents: 1,
    current_batch: 0,
    document_id: `kd_${letter}`,
    error: null,
    events_url: `/v1/knowledge/indexing-jobs/ix_${letter}/events`,
    job_id: `ix_${letter}`,
    operation_kind: 'document_revision',
    phase: 'publishing',
    revision_id: `rev_${letter}`,
    snapshot: {},
    status: 'completed',
    total_batches: 0,
    total_documents: 1,
  }
}

/** Serves the listing of the collection and the indexing API: every document
 * a person adds is taken in at once. Everything else is absent, so a
 * deletion is refused. */
async function serve(page: Page, server: Server) {
  await page.route(
    (url) => url.pathname.startsWith('/v1/') || url.pathname.startsWith('/api/'),
    async (route) => {
      const { pathname } = new URL(route.request().url())
      const method = route.request().method()
      const events = pathname.match(/^\/v1\/knowledge\/indexing-jobs\/ix_([a-z])\/events$/)
      const single = pathname.match(/^\/v1\/knowledge\/indexing-jobs\/ix_([a-z])$/)
      if (pathname === '/v1/knowledge/collections/kc_fix/documents' && method === 'GET') {
        await route.fulfill({
          json: {
            data: server.documents().map((doc) => ({
              chunk_count: 12,
              collection_id: 'kc_fix',
              created_at: 1_760_000_000,
              id: doc.id,
              metadata: { fileId: doc.fileId },
              title: doc.title,
            })),
            next_cursor: null,
          },
        })
      } else if (pathname === '/v1/knowledge/indexing-jobs' && method === 'GET') {
        await route.fulfill({ json: { data: [] } })
      } else if (pathname === '/v1/knowledge/collections/kc_fix/document-revisions' && method === 'POST') {
        const { title } = route.request().postDataJSON() as { title: string }
        server.started.push(title)
        await route.fulfill({ json: completedJob(title.charAt(0)) })
      } else if (events) {
        await route.fulfill({ body: '', headers: { 'content-type': 'text/event-stream' }, status: 200 })
      } else if (single && method === 'GET') {
        await route.fulfill({ json: completedJob(single[1]) })
      } else {
        if (method !== 'GET') server.asked.push(`${method} ${pathname}`)
        await route.fulfill({ json: {}, status: 404 })
      }
    },
  )
}

const stored = (letter: string): Doc => ({ fileId: `file-${letter}`, id: `kd_${letter}`, title: `${letter}.pdf` })

/** Opens the collection the index keeps on the server, from the index. With
 * `placed`, the three files of the page lie in a collection of the library,
 * so that a choice of files offers them. */
async function openOwn(page: Page, placed = false) {
  await page.goto(`${fixturePath}?embedded=file-a&own=1${placed ? '&placed=1' : ''}`)
  await page.getByRole('button', { name: 'Verträge 3' }).click()
  await sheet(page).locator('[data-index-more]').click()
  await page.getByRole('menuitem', { name: 'View the collection on the server' }).click()
  await expect(sheet(page).locator('[data-collection-sheet]')).toBeVisible()
}

/** Waits until what glides in or out has come to rest, and a menu has left. */
async function atRest(page: Page) {
  await page.evaluate(() => Promise.all(
    document.getAnimations().map((animation) => animation.finished.catch(() => undefined)),
  ))
  await expect(page.getByRole('menu')).toHaveCount(0)
}

test.beforeEach(async ({ page }) => {
  page.on('pageerror', (error) => {
    throw error
  })
})

test('files added to a collection are sent to the server, and the sheet lists what it holds then', async ({ page }) => {
  const server: Server = {
    asked: [],
    documents: () => [stored('a'), ...server.started.map((title) => stored(title.charAt(0)))],
    started: [],
  }
  await serve(page, server)
  await openOwn(page, true)
  await expect(documents(page).locator('[data-list-title]')).toHaveText(['a.pdf'])
  await expect(sheet(page).locator('[data-index-part="files"] h3')).toHaveText('Contains · 1')

  // The choice stands in the place of what the sheet says, under the same
  // head. Its owner is not told what adding to another person's collection
  // means.
  await sheet(page).getByRole('button', { name: 'Add files' }).click()
  const adding = sheet(page).locator('[data-index-adding]')
  await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText('Verträge')
  await expect(sheet(page).locator('[data-collection-sheet]')).toHaveCount(0)
  await expect(adding.locator('[data-choice-file]').first()).toBeVisible()
  await expect(adding.locator('[data-collection-notice]')).toHaveCount(0)
  // On offer is what the collection does not hold.
  await expect(adding.locator('[data-choice-file] [data-list-title]')).toHaveText(['b.pdf', 'c.pdf'])
  const confirm = sheet(page).locator('[data-index-add-confirm]')
  await expect(confirm).toBeDisabled()
  await adding.locator('[data-choice-file]').filter({ hasText: 'b.pdf' }).locator('[data-list-name]').click()
  await expect(confirm).toHaveText('Add 1 file')
  await confirm.click()

  // The server got the file; the sheet says about the collection again and
  // lists what the server holds now.
  await expect(adding).toHaveCount(0)
  await expect(documents(page).locator('[data-list-title]')).toHaveText(['a.pdf', 'b.pdf'])
  await expect(sheet(page).locator('[data-index-part="files"] h3')).toHaveText('Contains · 2')
  expect(server.started).toEqual(['b.pdf'])
  // What was added is not on offer a second time; leaving the choice adds nothing.
  await sheet(page).getByRole('button', { name: 'Add files' }).click()
  await expect(adding.locator('[data-choice-file] [data-list-title]')).toHaveText(['c.pdf'])
  await sheet(page).locator('[data-index-add-cancel]').click()
  await expect(adding).toHaveCount(0)
  expect(server.started).toEqual(['b.pdf'])
})

test('a document leaves a collection only after a question, and the sheet says what the server refused', async ({ page }) => {
  const server: Server = { asked: [], documents: () => [stored('a')], started: [] }
  await serve(page, server)
  await openOwn(page)
  // The open row says what there is to know and offers to take the document out.
  await documents(page).first().locator('[data-list-name]').click()
  const detail = sheet(page).locator('[data-collection-document-detail]')
  await expect(detail).toContainText('Sections12')
  const remove = detail.locator('[data-member-remove]')
  await expect(remove).toHaveText('Remove from the collection')

  // It asks first, and says what will be gone; without a yes nothing is asked of the server.
  await remove.click()
  const question = page.getByRole('dialog', { name: 'Remove “a.pdf” from the collection?' })
  await expect(question).toContainText('the agent cannot open the document afterwards')
  await question.getByRole('button', { name: 'Cancel' }).click()
  await expect(question).toHaveCount(0)
  expect(server.asked).toEqual([])
  await expect(documents(page)).toHaveCount(1)

  // With a yes the server is asked; it refuses here, and the sheet says so
  // and keeps the document.
  await remove.click()
  await question.locator('[data-collection-remove-confirm]').click()
  await expect(question).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-notice="action"]')).toBeVisible()
  expect(server.asked).toHaveLength(1)
  expect(server.asked[0]).toMatch(/^(POST|DELETE) \/v1\//)
  await expect(documents(page)).toHaveCount(1)
})

test('the menu of its owner deletes a collection only after a question', async ({ page }) => {
  const server: Server = { asked: [], documents: () => [stored('a')], started: [] }
  await serve(page, server)
  await openOwn(page)
  const more = sheet(page).locator('[data-collection-more]')
  await expect(more).toHaveAttribute('aria-label', 'More about the collection “Verträge”')
  await more.click()
  await expect(page.getByRole('menuitem')).toHaveText(['Delete the collection'])
  await page.getByRole('menuitem', { name: 'Delete the collection' }).click()
  const question = page.getByRole('dialog', { name: 'Delete the collection “Verträge”?' })
  await expect(question).toContainText('Its documents are removed and taken out of all indexes.')
  // It holds no more than its title and its buttons: nothing lies between them.
  await expect(question.locator('[data-dialog-body]')).toHaveCount(0)
  await expect(question.locator('[data-dialog-foot]')).toBeVisible()
  // The answer comes once the menu has left: while it fades it still hands
  // the focus to its button by itself, whatever the question does.
  await atRest(page)
  await question.getByRole('button', { name: 'Cancel' }).click()
  await expect(question).toHaveCount(0)
  expect(server.asked).toEqual([])
  await expect(sheet(page).locator('[data-collection-sheet]')).toBeVisible()
  // The question gives the focus back to where it was asked from.
  await expect(more).toBeFocused()

  // With a yes the server is asked; it refuses here, and the sheet says so.
  await atRest(page)
  await more.click()
  await page.getByRole('menuitem', { name: 'Delete the collection' }).click()
  await question.locator('[data-collection-delete-confirm]').click()
  await expect(question).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-notice="action"]')).toBeVisible()
  expect(server.asked).toHaveLength(1)
  await expect(sheet(page).locator('[data-collection-sheet]')).toBeVisible()
})

test('a long collection shows its first documents, all of them on demand, and has a search of its own', async ({ page }) => {
  const letters = 'abcdefghijk'.split('')
  const server: Server = { asked: [], documents: () => letters.map(stored), started: [] }
  await serve(page, server)
  await openOwn(page)
  await expect(sheet(page).locator('[data-index-part="files"] h3')).toHaveText('Contains · 11')
  await expect(documents(page)).toHaveCount(8)
  const all = sheet(page).locator('[data-index-all]')
  await expect(all).toHaveText('Show all 11')
  await all.click()
  await expect(documents(page)).toHaveCount(11)
  await expect(all).toHaveText('Show fewer')
  await all.click()
  await expect(documents(page)).toHaveCount(8)
  // The search looks through all of them, and leaves the search of the page alone.
  const own = sheet(page).getByRole('searchbox', { name: 'Search this collection' })
  await own.fill('k.pdf')
  await expect(documents(page).locator('[data-list-title]')).toHaveText(['k.pdf'])
  await expect(all).toHaveCount(0)
  await own.fill('zzz')
  await expect(documents(page)).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-files-none]')).toBeVisible()
  await expect(page.locator('[data-knowledge-card]')).toHaveCount(1)
})

test('in a narrow window the sheet of a collection takes the whole place, and the way back leads to the index', async ({ page }) => {
  const server: Server = { asked: [], documents: () => [stored('a')], started: [] }
  await serve(page, server)
  await page.setViewportSize({ height: 844, width: 390 })
  await openOwn(page)
  await atRest(page)
  const box = await sheet(page).boundingBox()
  expect(Math.round(box?.width ?? 0)).toBe(390)
  // The foot keeps its state and its one action in one row: each of the two
  // begins above the end of the other.
  const foot = await sheet(page).locator('.inqtrix-sheet-foot').evaluate((element) => {
    const boxes = [...element.children].map((child) => child.getBoundingClientRect())
    return {
      oneRow: Math.max(...boxes.map((box) => box.top)) < Math.min(...boxes.map((box) => box.bottom)),
      over: element.scrollWidth - element.clientWidth,
      parts: boxes.length,
    }
  })
  expect(foot).toEqual({ oneRow: true, over: 0, parts: 2 })
  await sheet(page).getByRole('button', { name: 'Back' }).click()
  await expect(sheet(page).locator('[data-index-sheet]')).toBeVisible()
})
