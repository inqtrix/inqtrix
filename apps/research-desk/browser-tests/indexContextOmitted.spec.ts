import { expect, test, type Page } from '@playwright/test'

const fixturePath = '/browser-tests/fixtures/index-pause.html'

/** The sheet of the open index. */
const sheet = (page: Page) => page.locator('[data-sheet="index"]')

/** One knowledge document as a collection lists it. `omitted` is the count
 * the server records when the content filter left chunks without context. */
type Doc = { fileId: string; id: string; omitted?: number; title: string }

type Server = {
  /** Documents each collection lists, read when the listing is requested. */
  documents: Record<string, () => Doc[]>
  failListing?: boolean
  /** Collection ids in the order their document listing was requested. */
  listings: string[]
  started: string[]
}

function documentInfo(collectionId: string, doc: Doc) {
  return {
    chunk_count: 12,
    collection_id: collectionId,
    created_at: 1_760_000_000,
    id: doc.id,
    metadata: {
      fileId: doc.fileId,
      ...(doc.omitted
        ? { _chunk_context_omitted: { chunks: doc.omitted, reason: 'content_filter' } }
        : {}),
    },
    title: doc.title,
  }
}

/** A document job that completed: job `ix_c` indexed `c.pdf` as `kd_c`. */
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

test.beforeEach(async ({ page }) => {
  page.on('pageerror', (error) => {
    throw error
  })
})

/** Routes the document listings and the indexing API. Every started document
 * job completes at once; everything else the workspace asks for is absent. */
async function serve(page: Page, server: Server) {
  await page.route(
    (url) => url.pathname.startsWith('/v1/') || url.pathname.startsWith('/api/'),
    async (route) => {
      const { pathname } = new URL(route.request().url())
      const method = route.request().method()
      const listing = pathname.match(/^\/v1\/knowledge\/collections\/([^/]+)\/documents$/)
      const events = pathname.match(/^\/v1\/knowledge\/indexing-jobs\/ix_([a-z])\/events$/)
      const single = pathname.match(/^\/v1\/knowledge\/indexing-jobs\/ix_([a-z])$/)
      if (listing && method === 'GET') {
        server.listings.push(listing[1])
        if (server.failListing) {
          await route.fulfill({ json: { detail: 'unavailable' }, status: 503 })
          return
        }
        const documents = (server.documents[listing[1]] ?? (() => []))()
        await route.fulfill({
          json: {
            data: documents.map((doc) => documentInfo(listing[1], doc)),
            next_cursor: null,
          },
        })
      } else if (pathname === '/v1/knowledge/indexing-jobs' && method === 'GET') {
        await route.fulfill({ json: { data: [] } })
      } else if (
        pathname === '/v1/knowledge/collections/kc_fix/document-revisions'
        && method === 'POST'
      ) {
        const { title } = route.request().postDataJSON() as { title: string }
        server.started.push(title)
        await route.fulfill({ json: completedJob(title.charAt(0)) })
      } else if (events) {
        await route.fulfill({
          body: '',
          headers: { 'content-type': 'text/event-stream' },
          status: 200,
        })
      } else if (single && method === 'GET') {
        await route.fulfill({ json: completedJob(single[1]) })
      } else {
        await route.fulfill({ json: {}, status: 404 })
      }
    },
  )
}

test('an indexed document names its chunks without context after a reload', async ({ page }) => {
  // The page loads with a and b indexed and c still pending; the server
  // recorded three chunks of a without context. The workspace reads the
  // collection once when it loads, to settle the pending member, and the view
  // reads it once more when it opens. The row says so, b's row stays plain.
  const server: Server = {
    documents: {
      kc_fix: () => [
        { fileId: 'file-a', id: 'kd_a', omitted: 3, title: 'a.pdf' },
        { fileId: 'file-b', id: 'kd_b', title: 'b.pdf' },
      ],
    },
    listings: [],
    started: [],
  }
  await serve(page, server)
  await page.goto(`${fixturePath}?embedded=file-a,file-b`)
  await expect.poll(() => server.listings.length).toBe(1)
  await page.getByRole('button', { name: 'Verträge 3' }).click()

  // The row counts them beside its state; opened, it says what they mean.
  await expect(page.getByText('3 without context')).toBeVisible()
  await expect(page.getByText('without context')).toHaveCount(1)
  const row = sheet(page).locator('[data-index-file]').filter({ hasText: '3 without context' })
  await expect(row.locator('[data-member-state]')).toHaveText('Taken in · 3 without context')
  await row.locator('[data-list-name]').click()
  await expect(sheet(page).locator('[data-member-meaning]')).toContainText('For 3 sections the provider’s content filter allowed no context.')
  // The check on load and the opening of the sheet; never one per render.
  expect(server.listings).toEqual(['kc_fix', 'kc_fix'])
})

test('a run that leaves chunks without context names them when it ends', async ({ page }) => {
  // c is indexed in this run and the server records two chunks without
  // context. The workspace reads the collection once when it loads, because
  // the index has pending members; the view lists it when it opens and again
  // when the run ends, never in between; c's row then names the count.
  const server: Server = {
    documents: {
      kc_fix: () => (
        server.started.length === 3
          ? [
              { fileId: 'file-a', id: 'kd_a', title: 'a.pdf' },
              { fileId: 'file-b', id: 'kd_b', title: 'b.pdf' },
              { fileId: 'file-c', id: 'kd_c', omitted: 2, title: 'c.pdf' },
            ]
          : []
      ),
    },
    listings: [],
    started: [],
  }
  await serve(page, server)
  await page.goto(fixturePath)
  await expect.poll(() => server.listings.length).toBe(1)
  await page.getByRole('button', { name: 'Verträge 3' }).click()
  await expect.poll(() => server.listings.length).toBe(2)

  await expect(sheet(page).locator('[data-index-main]')).toHaveText('Take in 3 files')
  await sheet(page).locator('[data-index-main]').click()

  await expect(page.getByText('2 without context')).toBeVisible()
  await expect(page.getByText('without context')).toHaveCount(1)
  // The check on load, opening the view, the run's own check for documents
  // already on the server, and the end of the run.
  expect(server.listings).toEqual(['kc_fix', 'kc_fix', 'kc_fix', 'kc_fix'])
})

test('a shared collection opens in a sheet beside the cards and names the sections a document holds without context', async ({ page }) => {
  const server: Server = {
    documents: {
      kc_shared: () => [{ fileId: 'file-x', id: 'kd_x', omitted: 4, title: 'Vertrag.pdf' }],
    },
    listings: [],
    started: [],
  }
  await serve(page, server)
  await page.goto(`${fixturePath}?shared=1`)
  // The sheet lies beside the cards and leaves the search that narrowed
  // them alone; the card of the open collection is marked.
  const search = page.getByRole('searchbox').first()
  await search.fill('geteilt')
  await expect(page.locator('[data-knowledge-card]')).toHaveCount(1)
  await page.getByRole('button', { name: /Geteilt/ }).click()
  await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText('Geteilt')
  await expect(search).toHaveValue('geteilt')
  await expect(page.locator('[data-knowledge-card]')).toHaveCount(1)
  await expect(page.locator('[data-knowledge-card]')).toHaveAttribute('aria-current', 'true')

  // The row counts the sections beside its state; opened, it says what
  // they mean and how many sections the document comes to.
  const row = sheet(page).locator('[data-collection-document]').filter({ hasText: 'Vertrag.pdf' })
  await expect(row.locator('[data-member-state]')).toHaveText('Taken in · 4 without context')
  await expect(page.getByText('without context')).toHaveCount(1)
  await row.locator('[data-list-name]').click()
  const detail = sheet(page).locator('[data-collection-document-detail]')
  await expect(detail).toContainText('Sections12')
  await expect(detail.locator('[data-member-meaning]')).toContainText('For 4 sections the provider’s content filter allowed no context.')

  // It is shared to look at: the sheet says so and offers nothing to change.
  await expect(sheet(page).locator('[data-index-status]')).toHaveText('Shared with me, view only')
  // The foot says it; the facts of the sheet do not say it a second time.
  await expect(sheet(page).locator('[data-fact="access"]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-add]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-main]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-member-remove]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-collection-more]')).toHaveCount(0)

  // Closing the sheet leaves the cards and the search as they were.
  await sheet(page).locator('[data-sheet-close]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(search).toHaveValue('geteilt')
  await expect(page.locator('[data-knowledge-card]')).toHaveCount(1)
  await expect(page.locator('[data-knowledge-card]')).not.toHaveAttribute('aria-current', 'true')
})

test('the sheet of an index leads to its collection on the server, and closing that leads back to the index', async ({ page }) => {
  const server: Server = {
    documents: { kc_fix: () => [{ fileId: 'file-a', id: 'kd_a', title: 'a.pdf' }] },
    listings: [],
    started: [],
  }
  await serve(page, server)
  await page.goto(`${fixturePath}?embedded=file-a&own=1`)
  // The collection is the storage of the index: it has no card of its own.
  await expect(page.locator('[data-knowledge-card]')).toHaveCount(1)
  await page.getByRole('button', { name: 'Verträge 3' }).click()
  await expect(sheet(page).locator('[data-index-sheet]')).toBeVisible()
  await sheet(page).locator('[data-index-more]').click()
  await page.getByRole('menuitem', { name: 'View the collection on the server' }).click()

  // The collection takes the sheet over, with its documents; the card of
  // the index it belongs to stays marked.
  const collection = sheet(page).locator('[data-collection-sheet]')
  await expect(collection).toBeVisible()
  await expect(sheet(page).locator('[data-index-sheet]')).toHaveCount(0)
  await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText('Verträge')
  await expect(collection.locator('[data-collection-document] [data-list-title]')).toHaveText(['a.pdf'])
  await expect(sheet(page).locator('[data-index-status]')).toHaveText('Own collection')
  await expect(page.locator('[data-knowledge-card]')).toHaveAttribute('aria-current', 'true')

  // Closing it leads to where it was opened from: the sheet of the index.
  await sheet(page).locator('[data-sheet-close]').click()
  await expect(sheet(page).locator('[data-index-sheet]')).toBeVisible()
  await expect(collection).toHaveCount(0)
  await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText('Verträge')
  await expect(page.locator('[data-knowledge-card]')).toHaveCount(1)
})

test('a listing that fails leaves the rows plain and says so in the console', async ({ page }) => {
  const warnings: string[] = []
  page.on('console', (message) => {
    if (message.type() === 'warning') warnings.push(message.text())
  })
  const server: Server = {
    documents: {},
    failListing: true,
    listings: [],
    started: [],
  }
  await serve(page, server)
  await page.goto(`${fixturePath}?embedded=file-a`)
  await page.getByRole('button', { name: 'Verträge 3' }).click()

  await expect.poll(
    () => warnings.some((text) => text.includes('Context omission counts could not be loaded')),
  ).toBe(true)
  await expect(sheet(page).locator('[data-member-state="in"]')).toHaveText(['Taken in'])
  await expect(page.getByText('without context')).toHaveCount(0)
})
