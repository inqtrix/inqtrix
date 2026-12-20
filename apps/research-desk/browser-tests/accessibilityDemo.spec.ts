import { writeFile } from 'node:fs/promises'

import { expect, test, type Page, type TestInfo } from '@playwright/test'
import axe from 'axe-core'

import {
  adminWindow,
  chooseLanguage,
  closeSettings,
  enableDemoMode,
  installBackendFreeDiscoveryRoutes,
  installEmptyDeletionFeed,
  openAdmin,
  openSettings,
  openView,
  settingsWindow,
  settleLayout,
} from './demoApp'

const WORKSPACES = [
  'Agent Desk',
  'Editor',
  'Vorlagen',
  'Ressourcen',
  'Deep Research',
] as const

/** The settings are a window over the app; the scan opens it at this section. */
const SETTINGS = 'Einstellungen'
const SETTINGS_SECTION = 'Allgemein'

const VIEWPORTS = [
  { height: 900, label: 'desktop', width: 1_440 },
  { height: 844, label: 'mobile', width: 390 },
] as const

type AxeViolation = {
  help: string
  helpUrl: string
  id: string
  impact: string | null
  nodes: Array<{
    failureSummary: string | null
    target: string[]
  }>
  tags: string[]
}

type SurfaceViolation = AxeViolation & {
  surface: string
  viewport: string
}

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.clear()
    window.sessionStorage.clear()
    // These specs address the UI by its German labels, so they state the
    // language instead of inheriting whatever the first-render fallback is.
    // That fallback is English (it matches the server account default), and
    // an unstated dependency on it breaks silently the day it changes.
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await installBackendFreeDiscoveryRoutes(page)
})

test('demo workspaces have no automated WCAG A or AA violations', async ({ page }, testInfo) => {
  test.setTimeout(180_000)
  await page.setViewportSize(VIEWPORTS[0])
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await installAxe(page)

  const violations: SurfaceViolation[] = []
  for (const viewport of VIEWPORTS) {
    await page.setViewportSize(viewport)
    for (const workspace of WORKSPACES) {
      await openView(page, workspace)
      await settleLayout(page)
      if (testInfo.project.name === 'chromium') {
        await captureSurfaceScreenshot(page, testInfo, viewport.label, workspace)
      }
      violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
        ...violation,
        surface: workspace,
        viewport: viewport.label,
      })))
    }
    await openSettings(page, SETTINGS_SECTION)
    await settleLayout(page)
    if (testInfo.project.name === 'chromium') {
      await captureSurfaceScreenshot(page, testInfo, viewport.label, SETTINGS)
    }
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: SETTINGS,
      viewport: viewport.label,
    })))
    await closeSettings(page)
  }

  // The search, at rest and with matches in many groups: its field is a
  // combobox that names its candidate, its matches a list of named groups,
  // its rows carry hints and keys.
  await page.setViewportSize(VIEWPORTS[0])
  await page.keyboard.press('Control+k')
  const search = page.locator('[data-window][data-size="search"]')
  await expect(search).toBeVisible()
  for (const [query, surface] of [['', 'Search at rest'], ['e', 'Search with matches']] as const) {
    await page.getByRole('combobox', { name: 'Suchen' }).fill(query)
    await expect(search.getByRole('option').first()).toBeVisible()
    // Read once the window has faded in: while it does, its letters are
    // fainter than they stay.
    await search.evaluate((element) => Promise.all(
      element.closest('[data-window-layer]')!.getAnimations({ subtree: true }).map((animation) => animation.finished),
    ))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface,
      viewport: VIEWPORTS[0].label,
    })))
  }
  await page.keyboard.press('Escape')
  await expect(search).toHaveCount(0)

  // A skill opens in a sheet beside the gallery of the templates, so the
  // workspace loop above never showed its form — once the one place in the
  // app with unnamed controls. Scanning it is both the fix's proof and the
  // guard against the next form that forgets its labels. The form's parts
  // fold, and a folded part scans nothing: all of them are opened.
  await page.setViewportSize(VIEWPORTS[0])
  await openView(page, 'Vorlagen')
  await page.locator('[data-template^="skill:"]').first().click()
  const skillSheet = page.locator('[data-sheet]')
  await expect(skillSheet).toBeVisible()
  const folded = skillSheet.locator('[data-fold]:not([open]) > summary')
  while (await folded.count() > 0) await folded.first().click()
  await skillSheet.evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)))
  await settleLayout(page)
  if (testInfo.project.name === 'chromium') {
    await captureSurfaceScreenshot(page, testInfo, VIEWPORTS[0].label, 'Skills')
  }
  violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
    ...violation,
    surface: 'Skills',
    viewport: VIEWPORTS[0].label,
  })))

  // In a window of medium width the gallery beside the open sheet is the
  // list one picks from, under a head with the search behind its lens: a
  // form neither the desktop nor the phone shows.
  await page.setViewportSize({ height: 768, width: 1_024 })
  await expect(page.locator('[data-templates]').getByRole('button', { name: 'Vorlagen durchsuchen' })).toBeVisible()
  await settleLayout(page)
  violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
    ...violation,
    surface: 'Templates beside the sheet',
    viewport: 'medium',
  })))

  // A report of a research opens as a page of "Deep Research": its figures
  // with their bars, the report, the outline at its side.
  await page.setViewportSize({ height: 1_080, width: 1_920 })
  await openView(page, 'Deep Research')
  await page.locator('[data-research-group] [data-card]').first().click()
  await expect(page.locator('[data-research-outline]')).toBeVisible()
  await settleLayout(page)
  violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
    ...violation,
    surface: 'Report of a research',
    viewport: 'wide',
  })))
  // Beside it the sheet: its overview, then the sources opened at a citation.
  await page.locator('[data-figure="confidence"]').click()
  await expect(page.locator('[data-research-overview]')).toBeVisible()
  await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
  violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
    ...violation,
    surface: 'Overview of a research',
    viewport: 'wide',
  })))
  await page.locator('[data-research-report] a[href="#kref-E13"]').first().click()
  await expect(page.locator('[data-research-source="E13"]')).toHaveAttribute('data-focused', '')
  violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
    ...violation,
    surface: 'Sources of a research',
    viewport: 'wide',
  })))
  await page.keyboard.press('Escape')

  // A research of the Agent Desk: the question it asks back on its page, then
  // its report with the passage the review marked, and that statement in the
  // sheet.
  await page.getByRole('navigation', { name: 'Pfad' }).getByRole('button', { name: 'Deep Research' }).click()
  await page.locator('[data-research-new]').click()
  await page.locator('.agent-inline-input').first().click()
  await page.keyboard.type('Welche Pflichten bringt der EU AI Act für den Mittelstand?')
  await page.keyboard.press('Enter')
  const gate = page.locator('[data-research-gate]')
  await expect(gate).toBeVisible({ timeout: 10_000 })
  await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
  violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
    ...violation,
    surface: 'A research asking back',
    viewport: 'wide',
  })))
  await gate.locator('[data-research-gate-answer] input').fill('Nur EU')
  await gate.locator('[data-research-gate-answer]').getByRole('button', { name: 'Antworten' }).click()
  await expect(page.locator('[data-research-report] .claim-mark[data-claim-first]')).toBeVisible({ timeout: 40_000 })
  await page.locator('[data-research-report] .claim-mark[data-claim-first]').click()
  await expect(page.locator('[data-research-mark][data-focused]')).toBeVisible()
  await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
  violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
    ...violation,
    surface: 'Report of a research of the Agent Desk with its marked statement',
    viewport: 'wide',
  })))
  await page.keyboard.press('Escape')

  // A file opens in a sheet beside the list of the resources, and from
  // there as large as the screen allows: its pages with what steers them,
  // the switch to its text, its facts and, in the window, the strip of all
  // pages and the way to save it. The test browser's Firefox loses the page
  // once a PDF document starts to load; there a file without pages is
  // scanned, with its text alone.
  const drawsPdf = testInfo.project.name !== 'firefox'
  await page.setViewportSize(VIEWPORTS[0])
  await openView(page, 'Ressourcen')
  await page.locator('[data-resources] [data-list-row]')
    .filter({ hasText: drawsPdf ? 'Datenminimierung-KI.pdf' : 'Demo-1.docx' })
    .locator('[data-list-name]')
    .click()
  const fileSheet = page.locator('[data-sheet="file"]')
  await expect(fileSheet.locator('[data-file-facts]')).toBeVisible()
  if (drawsPdf) await expect(fileSheet.locator('[data-pdf-page] canvas').first()).toBeVisible()
  await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
  await settleLayout(page)
  violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
    ...violation,
    surface: 'File beside the list',
    viewport: VIEWPORTS[0].label,
  })))
  await fileSheet.locator('[data-file-large]').click()
  const fileWindow = page.locator('[data-window][data-size="full"]')
  await expect(fileWindow.getByRole('heading')).toBeVisible()
  if (drawsPdf) await expect(fileWindow.locator('[data-pdf-thumb] canvas').first()).toBeVisible()
  await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
  violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
    ...violation,
    surface: 'File, large',
    viewport: VIEWPORTS[0].label,
  })))
  await page.keyboard.press('Escape')
  await expect(fileWindow).toHaveCount(0)

  // The knowledge of the resources is a gallery of cards, each with a
  // sentence and its state, and a card that creates an index. It is scanned
  // on the desktop and on a phone.
  for (const viewport of VIEWPORTS) {
    await page.setViewportSize(viewport)
    await openView(page, 'Ressourcen')
    await page.keyboard.press('Escape')
    await page.locator('[data-resources]').getByRole('radio', { name: 'Wissen' }).click()
    await expect(page.locator('[data-knowledge-card]')).toHaveCount(2)
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge as cards',
      viewport: viewport.label,
    })))
    // The sheet of an index: what its state means, its files with a row
    // open in place, how it is built, and its foot.
    await page.locator('[data-knowledge-card]').first().click()
    const indexSheet = page.locator('[data-sheet="index"]')
    await indexSheet.locator('[data-index-file] [data-list-name]').first().click()
    await expect(indexSheet.locator('[data-index-file-detail]')).toBeVisible()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge: the sheet of an index',
      viewport: viewport.label,
    })))
    // The menu of the sheet, open.
    await indexSheet.locator('[data-index-more]').click()
    violations.push(...(await scanOpenMenu(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge: the menu of an index',
      viewport: viewport.label,
    })))
    await closeMenu(page)
    // The choice of files to add, with one file chosen.
    await indexSheet.locator('[data-index-add]').click()
    await indexSheet.locator('[data-choice-file] [data-list-check]').first().click()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge: the choice of files',
      viewport: viewport.label,
    })))
    await page.keyboard.press('Escape')
    await expect(indexSheet).toHaveCount(0)
    // Creating an index: its first step with a collection chosen, and the
    // last one, which says what the index will be.
    await page.locator('[data-knowledge-new]').click()
    await indexSheet.locator('[data-choice-kind="collection"]').nth(1).getByRole('checkbox').click()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge: creating an index, the content',
      viewport: viewport.label,
    })))
    await indexSheet.locator('[data-create-next]').click()
    await indexSheet.locator('[data-create-next]').click()
    await expect(indexSheet.locator('[data-create-review]')).toBeVisible()
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge: creating an index, the review',
      viewport: viewport.label,
    })))
    await page.keyboard.press('Escape')
    await expect(indexSheet).toHaveCount(0)
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await page.locator('[data-resources]').getByRole('radio', { name: 'Dateien' }).click()
    // A file checked: the bar of the selection with what it offers, as
    // signs alone on a phone.
    await page.locator('[data-resources] [data-list-row]').first().getByRole('checkbox').click()
    const selectionBar = page.locator('[data-selection-bar]')
    await expect(selectionBar.getByRole('button', { name: 'Zum Wissen' })).toBeVisible()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Files: the bar of the selection',
      viewport: viewport.label,
    })))
    // What the bar offers opens in menus: the indexes that can take the
    // files, and the places they can be moved to.
    for (const [opener, surface] of [
      ['[data-selection-knowledge]', 'Files: the menu to the knowledge'],
      ['[data-selection-move]', 'Files: the menu of places to move to'],
    ] as const) {
      await selectionBar.locator(opener).click()
      violations.push(...(await scanOpenMenu(page)).map((violation) => ({
        ...violation,
        surface,
        viewport: viewport.label,
      })))
      await closeMenu(page)
    }
    await selectionBar.locator('[data-selection-clear]').click()
    await expect(selectionBar).toHaveCount(0)
    // The menu of a row, where a row shows one.
    const firstRow = page.locator('[data-resources] [data-list-row]').first()
    const rowMore = firstRow.locator('[data-file-more], [data-level-more]')
    await firstRow.hover()
    if (await rowMore.isVisible()) {
      await rowMore.click()
      violations.push(...(await scanOpenMenu(page)).map((violation) => ({
        ...violation,
        surface: 'Files: the menu of a row',
        viewport: viewport.label,
      })))
      await closeMenu(page)
    }
  }

  // What the page offers once an uploaded file is ready: a band above the
  // list with what it says and its two buttons, on the desktop and on a phone.
  await page.setViewportSize(VIEWPORTS[0])
  await page.locator('[data-resources] [data-files-levels] .inqtrix-level-name').nth(2).click()
  const [chooser] = await Promise.all([
    page.waitForEvent('filechooser'),
    page.locator('[data-resources] [data-files-upload]').click(),
  ])
  await chooser.setFiles([{ buffer: Buffer.from('Ein Vermerk zur Sache.\n', 'utf8'), mimeType: 'text/plain', name: 'vermerk.txt' }])
  await expect(page.locator('[data-upload-hint]')).toBeVisible()
  for (const viewport of VIEWPORTS) {
    await page.setViewportSize(viewport)
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Files: the offer after an upload',
      viewport: viewport.label,
    })))
  }
  await page.locator('[data-upload-hint-later]').click()

  // The accounts of the administration are a list in a window, and the row
  // of an account opens in place with what one sets about it. The list and
  // an open row are scanned, in the window and on a phone.
  for (const viewport of VIEWPORTS) {
    await page.setViewportSize(viewport)
    await openAdmin(page, 'Benutzer')
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: the accounts',
      viewport: viewport.label,
    })))
    await adminWindow(page).locator('[data-admin-users-list] [data-list-name]').first().click()
    const account = adminWindow(page).locator('[data-list-expansion]')
    await expect(account.getByRole('combobox')).toBeVisible()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: an open account',
      viewport: viewport.label,
    })))
    await closeSettings(page)

    // The workspaces are a list too; a workspace opens in a sheet of the
    // window with its members, the search that adds a person and a
    // member's open row. List and sheet are scanned.
    await openAdmin(page, 'Arbeitsbereiche')
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: the workspaces',
      viewport: viewport.label,
    })))
    await adminWindow(page).locator('[data-admin-workspaces-list] [data-list-name]').nth(1).click()
    const workspace = adminWindow(page).locator('[data-sheet="workspace"]')
    await workspace.locator('[data-workspace-members] [data-list-name]').first().click()
    await expect(workspace.locator('[data-list-expansion]').getByRole('combobox')).toBeVisible()
    await workspace.getByRole('searchbox').fill('in')
    await expect(workspace.locator('[data-workspace-add-matches]')).toBeVisible()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: an open workspace',
      viewport: viewport.label,
    })))
    // The key clears the search, then closes the sheet, then the window.
    await workspace.getByRole('searchbox').press('Escape')
    await page.keyboard.press('Escape')
    await expect(workspace).toHaveCount(0)
    await closeSettings(page)

    // The quotas: the list with the share of each limit, and a person's
    // open row with the fields of the limits.
    await openAdmin(page, 'Kontingente')
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: the quotas',
      viewport: viewport.label,
    })))
    await adminWindow(page).locator('[data-admin-quotas-list] [data-quota-subject] [data-list-name]').first().click()
    await expect(adminWindow(page).locator('[data-list-expansion]').getByRole('textbox')).toHaveCount(4)
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: an open quota',
      viewport: viewport.label,
    })))
    await closeSettings(page)

    // The system: its groups of facts with their states, and a function
    // whose row is open.
    await openAdmin(page, 'System')
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: the system',
      viewport: viewport.label,
    })))
    const functions = adminWindow(page).locator('[data-system-feature-list]')
    await functions.scrollIntoViewIfNeeded()
    await functions.locator('[data-list-name]').first().click()
    await expect(functions.locator('[data-list-expansion]')).toBeVisible()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: an open function of the system',
      viewport: viewport.label,
    })))
    await closeSettings(page)

    // The audit trail: the list with its filters, an entry open in place,
    // and the run behind it in the sheet of the window.
    await openAdmin(page, 'Protokoll')
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: the audit trail',
      viewport: viewport.label,
    })))
    const trail = adminWindow(page).locator('[data-admin-audit-list]')
    await trail.locator('[data-list-name]').nth(1).click()
    await expect(trail.locator('[data-list-expansion]')).toBeVisible()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: an open entry of the audit trail',
      viewport: viewport.label,
    })))
    await trail.locator('[data-list-expansion]').getByRole('button', { name: 'Ablauf' }).click()
    const run = adminWindow(page).locator('[data-sheet="audit-run"]')
    await expect(run.locator('[data-audit-step]').first()).toBeVisible()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Admin: the run behind an entry',
      viewport: viewport.label,
    })))
    // The key closes the sheet first, then the window.
    await page.keyboard.press('Escape')
    await expect(run).toHaveCount(0)
    await closeSettings(page)
  }

  // The sheet of a collection on the server. The demonstration has no
  // server: the collection comes from the test page of the knowledge, with
  // its documents served here. Scanned with a document open in place and
  // with the choice of files to add, in an own collection and in one of
  // another person, on the desktop and on a phone.
  await page.route(
    (url) => url.pathname.startsWith('/v1/knowledge/'),
    async (route) => {
      const { pathname } = new URL(route.request().url())
      const listed = pathname.match(/^\/v1\/knowledge\/collections\/(kc_fix|kc_shared)\/documents$/)
      if (listed) {
        await route.fulfill({
          json: {
            data: ['a.pdf', 'b.pdf'].map((title, number) => ({
              chunk_count: 12,
              collection_id: listed[1],
              created_at: 1_760_000_000,
              id: `kd_${number}`,
              metadata: number === 1 ? { _chunk_context_omitted: { chunks: 4, reason: 'content_filter' } } : {},
              title,
            })),
            next_cursor: null,
          },
        })
      } else if (pathname === '/v1/knowledge/indexing-jobs') {
        await route.fulfill({ json: { data: [] } })
      } else {
        await route.fulfill({ json: {}, status: 404 })
      }
    },
  )
  await installEmptyDeletionFeed(page)
  for (const viewport of VIEWPORTS) {
    await page.setViewportSize(viewport)
    await page.goto('/browser-tests/fixtures/index-pause.html?embedded=file-a&own=1&placed=1')
    await installAxe(page)
    await page.getByRole('button', { name: 'Verträge 3' }).click()
    const collectionSheet = page.locator('[data-sheet="index"]')
    await collectionSheet.locator('[data-index-more]').click()
    await page.getByRole('menuitem', { name: 'Sammlung auf dem Server ansehen' }).click()
    await collectionSheet.locator('[data-collection-document]').nth(1).locator('[data-list-name]').click()
    await expect(collectionSheet.locator('[data-member-meaning]')).toBeVisible()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge: the sheet of a collection',
      viewport: viewport.label,
    })))
    // The menu of its owner, open.
    await collectionSheet.locator('[data-collection-more]').click()
    violations.push(...(await scanOpenMenu(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge: the menu of a collection',
      viewport: viewport.label,
    })))
    await closeMenu(page)
    await collectionSheet.locator('[data-index-add]').click()
    await collectionSheet.locator('[data-choice-file] [data-list-check]').first().click()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge: adding files to a collection',
      viewport: viewport.label,
    })))
    // In the collection of another person, what adding means stands above
    // the choice.
    await page.goto('/browser-tests/fixtures/index-pause.html?shared=edit&placed=1')
    await installAxe(page)
    await page.getByRole('button', { name: /Geteilt/ }).click()
    await collectionSheet.locator('[data-index-add]').click()
    await expect(collectionSheet.locator('[data-collection-notice="adding"]')).toBeVisible()
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    await settleLayout(page)
    violations.push(...(await scanVisibleSurface(page)).map((violation) => ({
      ...violation,
      surface: 'Knowledge: adding files to the collection of another person',
      viewport: viewport.label,
    })))
  }

  const deduplicated = deduplicateViolations(violations)
  if (deduplicated.length > 0) {
    const evidencePath = testInfo.outputPath('axe-wcag-a-aa-violations.json')
    await writeFile(evidencePath, `${JSON.stringify(deduplicated, null, 2)}\n`, {
      encoding: 'utf8',
      mode: 0o600,
    })
    await testInfo.attach('axe-wcag-a-aa-violations', {
      contentType: 'application/json',
      path: evidencePath,
    })
  }
  expect(
    deduplicated,
    accessibilityFailureMessage(testInfo, deduplicated),
  ).toEqual([])
})

test('the Agent Desk execution menu meets the contrast of the reading surface', async ({ page }) => {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Agent Desk')
  await installAxe(page)
  await openSettings(page, 'Allgemein')
  await settleLayout(page)
  await expect(settingsWindow(page).getByText('Kontingent', { exact: true })).toBeVisible()
  expect(await scanVisibleSurface(page)).toEqual([])
  await closeSettings(page)
  for (const viewport of VIEWPORTS) {
    await page.setViewportSize(viewport)
    await page.getByTestId('agent-composer-input').getByRole('textbox').focus()
    await page.locator('.agent-model-trigger').click()
    await page.getByRole('menuitem').filter({ hasText: 'Claude Opus' }).click()
    await expect(page.getByRole('slider', { name: 'Denktiefe' })).toHaveCount(0)
    expect(await scanOpenMenu(page)).toEqual([])
    await closeMenu(page)
    await page.getByRole('button', { exact: true, name: 'Ausführung' }).click()
    await expect(page.getByRole('menu').getByText('Arbeitsweise', { exact: true })).toBeVisible()
    expect(await scanOpenMenu(page)).toEqual([])
    await page.getByRole('menuitem', { name: /Lauf-Übersicht/ }).click()
    await expect(page.getByText('Nächster Auftrag', { exact: true })).toBeVisible()
    expect(await scanOpenMenu(page)).toEqual([])
    await closeMenu(page)
    await page.getByRole('button', { name: /^Berechtigung/ }).click()
    await expect(page.getByRole('menu').getByText('Berechtigung', { exact: true })).toBeVisible()
    expect(await scanOpenMenu(page)).toEqual([])
    await closeMenu(page)
  }
})

test('an open menu keeps the keyboard to itself', async ({ page }) => {
  // The scan of an open menu leaves one finding out (scanOpenMenu): the page
  // behind the menu is marked as hidden while its controls could take the
  // focus. This holds to why that is no barrier: no key moves the focus out
  // of the menu, and closing it gives the focus back to its button.
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await page.setViewportSize(VIEWPORTS[0])
  await openView(page, 'Ressourcen')
  await page.keyboard.press('Escape')
  await page.locator('[data-resources] [data-list-row]').first().getByRole('checkbox').click()
  const opener = page.locator('[data-selection-bar] [data-selection-knowledge]')
  await opener.click()
  const menu = page.getByRole('menu')
  await expect(menu).toBeVisible()
  const focusInMenu = () => page.evaluate(() => Boolean(document.activeElement?.closest('[role="menu"]')))
  await expect.poll(focusInMenu, { message: 'the menu takes the focus' }).toBe(true)
  for (const key of ['Tab', 'Tab', 'Shift+Tab', 'ArrowDown', 'Tab', 'Shift+Tab', 'Shift+Tab', 'End', 'Tab', 'Home', 'Shift+Tab']) {
    await page.keyboard.press(key)
    expect(await focusInMenu(), `the focus after ${key}`).toBe(true)
  }
  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
  await expect(opener).toBeFocused()
})

test('appearance presets save each choice and keep a fixed brand mark', async ({ page }) => {
  test.setTimeout(90_000)
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openSettings(page, 'Darstellung')
  await expect(page.locator('html')).toHaveAttribute('data-theme-preset', 'petrol')
  await installAxe(page)
  for (const [label, preset] of [
    ['Inqtrix Blue', 'standard'], ['Slate', 'slate'], ['Graphite', 'graphite'],
    ['Sage', 'sage'], ['Inqtrix Petrol', 'petrol'],
  ]) {
    await settingsWindow(page).getByRole('radio', { exact: true, name: label }).click()
    await expect(page.locator('html')).toHaveAttribute('data-theme-preset', preset)
    expect(await page.evaluate(() => localStorage.getItem('inqtrix.researchDesk.themePreset'))).toBe(preset)
    // The mark keeps the artwork's own colours in every preset: only the theme
    // (light, dark, high contrast) picks them, never the accent preset.
    const glyph = page.locator('[data-frame-corner] .inqtrix-brand-glyph')
    await expect(glyph).toBeVisible()
    expect(await glyph.evaluate((svg) => [...svg.querySelectorAll('path')].map((path) => getComputedStyle(path).fill)))
      .toEqual(['rgb(19, 37, 54)', 'rgb(8, 104, 109)'])
    await settleLayout(page)
    expect(await scanVisibleSurface(page)).toEqual([])
  }
  // Every preset is within reach on a phone and names itself in full once
  // chosen, in both UI languages.
  await closeSettings(page)
  for (const [language, section] of [['DE', 'Darstellung'], ['EN', 'Appearance']] as const) {
    await page.setViewportSize({ width: 1_280, height: 720 })
    await chooseLanguage(page, language)
    await page.setViewportSize({ width: 375, height: 812 })
    await openSettings(page, section)
    await settleLayout(page)
    for (const label of ['Inqtrix Petrol', 'Inqtrix Blue', 'Slate', 'Graphite', 'Sage']) {
      const swatch = settingsWindow(page).getByRole('radio', { exact: true, name: label })
      await expect(swatch).toBeInViewport({ ratio: 1 })
      await swatch.click()
      const name = swatch.locator('xpath=../..').locator('[data-swatch-name]')
      await expect(name, `${language} ${label} at 375px`).toHaveText(label)
      expect.soft(
        await name.evaluate((node) => node.scrollWidth > node.clientWidth),
        `${language} ${label} at 375px`,
      ).toBe(false)
    }
    await closeSettings(page)
  }
})

async function captureSurfaceScreenshot(
  page: Page,
  testInfo: TestInfo,
  viewport: string,
  workspace: string,
): Promise<void> {
  const surface = workspace.toLowerCase().replaceAll(/[^a-z0-9]+/g, '-')
  const name = `${viewport}-${surface}`
  const evidencePath = testInfo.outputPath(`${name}.png`)
  await page.screenshot({ animations: 'disabled', path: evidencePath })
  await testInfo.attach(name, { contentType: 'image/png', path: evidencePath })
}

async function installAxe(page: Page): Promise<void> {
  await page.addScriptTag({ content: axe.source })
  await expect.poll(
    () => page.evaluate(() => typeof (window as Window & { axe?: unknown }).axe),
    { message: 'The versioned axe runtime must be available in the browser.' },
  ).toBe('object')
}

async function scanVisibleSurface(page: Page): Promise<AxeViolation[]> {
  return await page.evaluate(async () => {
    const runtime = (window as Window & {
      axe?: {
        run: (
          context: Document,
          options: Record<string, unknown>,
        ) => Promise<{ violations: AxeViolation[] }>
      }
    }).axe
    if (!runtime) throw new Error('axe is unavailable in the browser context.')
    const result = await runtime.run(document, {
      resultTypes: ['violations'],
      runOnly: {
        type: 'tag',
        values: ['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'],
      },
    })
    return result.violations.map((violation) => ({
      help: violation.help,
      helpUrl: violation.helpUrl,
      id: violation.id,
      impact: violation.impact,
      nodes: violation.nodes.map((node) => ({
        failureSummary: node.failureSummary,
        target: node.target.map(String),
      })),
      tags: violation.tags,
    }))
  })
}

/**
 * A surface with a menu open on it. While a menu is open the page behind it
 * is marked as hidden, and the scan reports that its controls could still
 * take the focus (`aria-hidden-focus` on the root of the app). They cannot
 * be reached: the keys stay in the menu, which the test "an open menu keeps
 * the keyboard to itself" holds to. That one finding on that one node is
 * left out; everything else in the menu and around it counts.
 */
async function scanOpenMenu(page: Page): Promise<AxeViolation[]> {
  await expect(page.getByRole('menu')).toBeVisible()
  await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
  return (await scanVisibleSurface(page)).filter((violation) => !(
    violation.id === 'aria-hidden-focus'
    && violation.nodes.every((node) => node.target.join(' ') === '#root')
  ))
}

/** Closes the open menu with the key and waits until it has left the page. */
async function closeMenu(page: Page): Promise<void> {
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)
}

function deduplicateViolations(violations: SurfaceViolation[]): SurfaceViolation[] {
  const unique = new Map<string, SurfaceViolation>()
  for (const violation of violations) {
    const key = JSON.stringify([
      violation.viewport,
      violation.surface,
      violation.id,
      violation.nodes.map((node) => node.target),
    ])
    unique.set(key, violation)
  }
  return [...unique.values()]
}

function accessibilityFailureMessage(
  testInfo: TestInfo,
  violations: readonly SurfaceViolation[],
): string {
  if (violations.length === 0) return ''
  const summary = violations.map((violation) => (
    `${violation.viewport}/${violation.surface}: ${violation.id} `
    + `(${violation.impact ?? 'unknown'}) on `
    + violation.nodes.map((node) => node.target.join(' ')).join(', ')
  ))
  return [
    `${testInfo.project.name} reported ${violations.length} WCAG A/AA violations.`,
    ...summary,
  ].join('\n')
}
