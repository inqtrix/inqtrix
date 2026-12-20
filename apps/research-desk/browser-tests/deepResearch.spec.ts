import { expect, test, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openAccountMenu, openView } from './demoApp'

// The question: does the place "Deep Research" list the demo's reports of the
// earlier research surface with the figures their runs reported, does a card
// open a report's page, and does that page draw the report in the document
// style without its separating lines, with an outline that follows the
// reading, at a wide and at a middling width?

const DENTAL = 'Sollen zahnärztliche Leistungen zukünftig privatisiert werden? In welche Richtung gehen die Diskussionen?'
const SHARED = 'Welche aktuellen Neuigkeiten gibt es zum Thema KI in den letzten 7 Tagen'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 1_080, width: 1_920 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Deep Research')
})

function cards(page: Page) {
  return page.locator('[data-deep-research] [data-research-group] [data-card]')
}

function card(page: Page, title: string) {
  return cards(page).filter({ has: page.locator('[data-card-title]', { hasText: title }) })
}

async function openDental(page: Page) {
  await card(page, DENTAL).click()
  await expect(page.locator('[data-research-page]')).toBeVisible()
}

test('the place lists the earlier reports newest first, by own and shared, by a search, as cards or as a list', async ({ page }) => {
  await expect(cards(page)).toHaveCount(5)
  await expect(page.locator('[data-research-group="earlier"] h2')).toHaveText('Früher')
  await expect(cards(page).first().locator('[data-card-title]')).toContainText('digitalen Kleiderschrank')
  await expect(page.locator('[data-research-count]')).toHaveText('5 Recherchen')
  // The one shared with the demo user says so; the switch parts it from the own.
  await expect(card(page, SHARED).locator('[data-research-shared]')).toHaveText('geteilt')
  await page.getByRole('radio', { name: 'Geteilt' }).click()
  await expect(cards(page)).toHaveCount(1)
  await expect(page.locator('[data-research-count]')).toHaveText('1 Recherche')
  await page.getByRole('radio', { name: 'Eigene' }).click()
  await expect(cards(page)).toHaveCount(4)
  await expect(card(page, SHARED)).toHaveCount(0)
  await page.getByRole('radio', { name: 'Alle' }).click()
  // A search looks through title and question; a query nothing matches says so.
  const search = page.getByRole('searchbox', { name: 'Recherchen durchsuchen' })
  await search.fill('zahnärztliche')
  await expect(cards(page)).toHaveCount(1)
  await search.fill('kein solches Wort')
  await expect(page.locator('[data-research-none]')).toBeVisible()
  await page.getByRole('button', { name: 'Filter aufheben' }).click()
  await expect(cards(page)).toHaveCount(5)
  // The list shows the same researches with the same figures.
  await page.getByRole('button', { exact: true, name: 'Liste' }).click()
  const rows = page.locator('[data-research-list] [data-list-row]')
  await expect(rows).toHaveCount(5)
  const dental = rows.filter({ hasText: 'zahnärztliche' })
  await expect(dental.locator('[data-research-attention="weak"]')).toHaveText('32 nicht ausreichend belegt')
  await dental.getByRole('button').first().click()
  await expect(page.getByRole('heading', { level: 1, name: DENTAL })).toBeVisible()
})

test('a card names the figures its run reported, and the bar of its statements says its parts in words', async ({ page }) => {
  const dental = card(page, DENTAL)
  await expect(dental.locator('[data-card-detail]')).toContainText('7 Min · Tief')
  await expect(dental.locator('[data-research-figures] > span')).toHaveText(['Konfidenz 6/10', '23 Quellen', '39 Aussagen'])
  await expect(dental.locator('[data-bar="claims"]')).toHaveAttribute('aria-label', '7 vom Anbieter zugeschrieben, 32 nicht ausreichend belegt')
  await expect(dental.locator('[data-research-attention="weak"]')).toHaveText('32 nicht ausreichend belegt')
  // Its gist is the summary's first paragraph, without the citations.
  await expect(dental.locator('.inqtrix-card-text')).toContainText('Stand 17. Mai 2026 liegt weder ein Gesetzentwurf')
  await expect(dental.locator('.inqtrix-card-text')).not.toContainText('E13')
})

test('the opened report copies Markdown with one source list and without file metadata', async ({ page }) => {
  await page.evaluate(() => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: async (value: string) => { document.documentElement.dataset.testCopy = value } },
      configurable: true,
    })
  })
  await openDental(page)
  const menu = await openMenu(page, page.locator('[data-page-head]'))
  await menu.getByRole('menuitem', { exact: true, name: 'Markdown kopieren' }).click()
  const value = await page.locator('html').getAttribute('data-test-copy')
  expect(value).toContain('## Executive Summary')
  expect(value).not.toContain('ai_producer:')
  expect(value).not.toContain('#kref-')
  expect(value?.match(/^## Quellen$/gm)).toHaveLength(1)
  expect(value?.match(/^- \[\d+\] /gm)).toHaveLength(17)
  expect(value).toContain('https://www.llv.li/')
})

test('a report opens as a page: the four figures under the question, the report in the document style without separating lines', async ({ page }) => {
  await openDental(page)
  const path = page.getByRole('navigation', { name: 'Pfad' })
  await expect(path.getByRole('button', { name: 'Deep Research' })).toBeVisible()
  await expect(path.locator('[aria-current="page"]')).toHaveText(DENTAL)
  await expect(page.locator('[data-research-facts]')).toContainText('7 Min · Tief')
  const figure = (key: string) => page.locator(`[data-figure="${key}"]`)
  await expect(figure('confidence')).toContainText('6/10')
  await expect(figure('confidence')).toContainText('nach 2 Runden')
  await expect(figure('confidence').locator('[data-bar="meter"]')).toHaveAttribute('aria-label', 'Konfidenz 6 von 10')
  await expect(figure('confidence').locator('[data-bar="meter"] > i[data-on]')).toHaveCount(6)
  await expect(figure('claims')).toContainText('39')
  await expect(figure('claims')).toHaveAttribute('data-tone', 'attention')
  await expect(figure('claims').locator('.inqtrix-fig-line')).toHaveText('32 nicht ausreichend belegt')
  await expect(figure('sources')).toContainText('23')
  await expect(figure('sources').locator('.inqtrix-fig-line')).toHaveText('17 im Bericht zitiert')
  await expect(figure('sources').locator('[data-bar="sources"]')).toHaveAttribute(
    'aria-label', '5 primär, 1 etabliert, 3 interessengeleitet, 14 nicht eingeordnet',
  )
  await expect(figure('searches')).toContainText('12')
  await expect(figure('searches').locator('[data-bar="ticks"] > i')).toHaveCount(12)
  await expect(figure('searches').locator('.inqtrix-fig-line')).toHaveText('2 Runden · 7 Min')
  // The four stand in one row, each as high as the others.
  const boxes = await page.locator('[data-figure]').evaluateAll((cells) => cells.map((cell) => {
    const box = cell.getBoundingClientRect()
    return { height: Math.round(box.height), top: Math.round(box.top) }
  }))
  expect(new Set(boxes.map((box) => box.top)).size).toBe(1)
  expect(new Set(boxes.map((box) => box.height)).size).toBe(1)
  await expect(page.locator('[data-research-earlier]')).toBeVisible()

  // The report in the document style; its separating lines are room, no line.
  const report = page.locator('[data-research-report]')
  await expect(report.getByRole('heading', { level: 2, name: 'Executive Summary' })).toBeVisible()
  const lines = report.locator('hr')
  expect(await lines.count()).toBeGreaterThan(0)
  const colours = await lines.evaluateAll((items) => [...new Set(items.map((item) => getComputedStyle(item).borderTopColor))])
  expect(colours).toEqual(['rgba(0, 0, 0, 0)'])

  // The path leads back to the list.
  await path.getByRole('button', { name: 'Deep Research' }).click()
  await expect(cards(page)).toHaveCount(5)
})

test('the outline stands beside a wide report and follows the reading; in a middling window it waits behind "Inhalt"', async ({ page }) => {
  await openDental(page)
  const outline = page.getByRole('navigation', { name: 'Gliederung des Berichts' })
  await expect(outline).toBeVisible()
  await expect(page.locator('[data-research-contents]')).toBeHidden()
  await expect(outline.locator('button').first()).toHaveText('Executive Summary')
  await expect(outline.locator('button').first()).toHaveAttribute('aria-current', 'true')
  await outline.getByRole('button', { exact: true, name: 'Risiken / Unsicherheiten' }).click()
  await expect(outline.getByRole('button', { exact: true, name: 'Risiken / Unsicherheiten' })).toHaveAttribute('aria-current', 'true')
  const risks = page.locator('[data-research-report]').getByRole('heading', { name: 'Risiken / Unsicherheiten' })
  await expect.poll(() => risks.evaluate((heading) => {
    const scroller = heading.closest('[data-research-page]')!
    return Math.round(heading.getBoundingClientRect().top - scroller.getBoundingClientRect().top)
  })).toBe(16)
  // Rolling back up, the outline follows the reading.
  await page.locator('[data-research-page]').evaluate((scroller) => scroller.scrollTo({ top: 0 }))
  await expect(outline.locator('button').first()).toHaveAttribute('aria-current', 'true')

  await page.setViewportSize({ height: 768, width: 1_366 })
  await expect(outline).toBeHidden()
  const contents = page.locator('[data-research-contents]')
  await expect(contents).toBeVisible()
  await contents.click()
  await page.getByRole('menuitem', { name: 'Analyse', exact: true }).click()
  await expect(page.getByRole('menu')).toHaveCount(0)
  const analyse = page.locator('[data-research-report]').getByRole('heading', { exact: true, name: 'Analyse' })
  // The page rolls there; the heading comes to rest near the top and holds the keyboard.
  await expect.poll(() => analyse.evaluate((heading) => {
    const scroller = heading.closest('[data-research-page]')!
    return Math.round(heading.getBoundingClientRect().top - scroller.getBoundingClientRect().top)
  })).toBe(16)
  await expect(analyse).toBeFocused()
})

test('the cards go with the arrow keys, Enter opens one, and the place is a tile of the account menu as well', async ({ page }) => {
  const first = cards(page).first()
  await first.focus()
  await page.keyboard.press('ArrowRight')
  await expect(cards(page).nth(1)).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-research-page]')).toBeVisible()
  await openAccountMenu(page)
  const tiles = page.locator('[data-account-place]')
  await expect(tiles).toHaveText(['Ressourcen', 'Deep Research', 'Vorlagen'])
  await expect(tiles.nth(1)).toHaveAttribute('aria-current', 'page')
})

function sheet(page: Page) {
  return page.locator('[data-sheet]')
}

test('a figure opens its view in the sheet and stays marked; the views say the figures in words, and the sheet keeps its view', async ({ page }) => {
  await openDental(page)
  const confidence = page.locator('[data-figure="confidence"]')
  await confidence.click()
  await expect(sheet(page)).toBeVisible()
  await expect(confidence).toHaveAttribute('aria-pressed', 'true')
  await expect(sheet(page).getByRole('radio', { name: 'Überblick' })).toHaveAttribute('aria-checked', 'true')
  const overview = sheet(page).locator('[data-research-overview]')
  await expect(overview.locator('[data-research-part="confidence"] h3')).toContainText('6 von 10')
  await expect(overview).toContainText('Abgeschlossen nach 2 Runden.')
  await expect(overview.locator('[data-research-coverage]')).toContainText('100')
  await expect(overview.locator('[data-legend="claims"] li')).toHaveText(['vom Anbieter zugeschrieben7', 'nicht ausreichend belegt32'])
  await expect(overview.locator('[data-legend="sources"] li')).toHaveText(['primär5', 'etabliert1', 'interessengeleitet3', 'nicht eingeordnet14'])
  await expect(overview.locator('[data-research-quality]')).toHaveText('Quellenqualität 0,52 · 17 im Bericht zitiert')
  await expect(overview.locator('[data-research-part="effort"]')).toContainText('269.353')
  // With the sheet beside it the page is narrower: the outline waits behind "Inhalt".
  await expect(page.locator('[data-research-contents]')).toBeVisible()

  await page.locator('[data-figure="claims"]').click()
  await expect(confidence).toHaveAttribute('aria-pressed', 'false')
  await expect(page.locator('[data-figure="claims"]')).toHaveAttribute('aria-pressed', 'true')
  const claims = sheet(page).locator('[data-research-claims] [data-research-claim]')
  expect(await claims.count()).toBeGreaterThan(0)
  await expect(claims.first().locator('.inqtrix-state')).toHaveText(/vom Anbieter zugeschrieben|nicht ausreichend belegt|verifiziert|widersprüchlich/)

  await sheet(page).getByRole('radio', { name: 'Ablauf' }).click()
  await expect(sheet(page).locator('[data-research-steps] li').first()).toContainText('Analysiere Frage')
  await expect(page.locator('[data-figure="searches"]')).toHaveAttribute('aria-pressed', 'true')

  // Closed and opened again from the head, the sheet shows the view it showed last.
  await sheet(page).locator('[data-sheet-close]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(page.locator('[data-figure][aria-pressed="true"]')).toHaveCount(0)
  await page.locator('[data-research-sheet-toggle]').click()
  await expect(sheet(page).getByRole('radio', { name: 'Ablauf' })).toHaveAttribute('aria-checked', 'true')
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
})

test('a citation opens its source in the sheet with the straight mark, its marks light in the report, and the page stays', async ({ page }) => {
  await openDental(page)
  const address = page.url()
  const report = page.locator('[data-research-report]')
  await report.getByRole('link', { exact: true, name: '[1]' }).first().click()
  await expect(sheet(page).getByRole('radio', { name: 'Quellen' })).toHaveAttribute('aria-checked', 'true')
  expect(page.url()).toBe(address)
  const row = sheet(page).locator('[data-research-source="E13"]')
  await expect(row).toHaveAttribute('data-focused', '')
  await expect(row).toContainText('llv.li')
  await expect(row).toContainText('nicht eingeordnet · 9× zitiert')
  expect(await row.evaluate((element) => getComputedStyle(element).backgroundImage)).toContain('linear-gradient')
  await expect(row.getByRole('link', { name: 'Seite öffnen' })).toHaveAttribute('href', /llv\.li/)
  const lit = report.locator('a[data-cited-lit]')
  await expect(lit).toHaveCount(9)
  expect(new Set(await lit.allTextContents())).toEqual(new Set(['[1]']))
  // Another source takes the mark and the lights; another view puts them out.
  await sheet(page).locator('[data-research-source="E2"] button').first().click()
  await expect(sheet(page).locator('[data-research-source="E2"]')).toHaveAttribute('data-focused', '')
  await expect(row).not.toHaveAttribute('data-focused', '')
  await expect.poll(async () => [...new Set(await lit.allTextContents())]).toEqual(['[2]'])
  await sheet(page).getByRole('radio', { name: 'Überblick' }).click()
  await expect(lit).toHaveCount(0)
})

test('on a phone the sheet takes the place and its way back returns to the report', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await openDental(page)
  await page.locator('[data-figure="sources"]').click()
  await expect(sheet(page)).toBeVisible()
  await expect.poll(async () => Math.round((await sheet(page).boundingBox())?.width ?? 0)).toBe(390)
  await sheet(page).locator('[data-sheet-back]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(page.locator('[data-research-report]')).toBeVisible()
})

async function openMenu(page: Page, scope: ReturnType<Page['locator']>) {
  // A menu still fading out swallows a click on its trigger.
  await expect(page.getByRole('menu')).toHaveCount(0)
  await scope.locator('[data-research-more]').first().click()
  const menu = page.getByRole('menu')
  await expect(menu).toBeVisible()
  return menu
}

test('the menu of a report exports it as Markdown with its notice and switches its offer under "@"', async ({ page }) => {
  await openDental(page)
  const head = page.locator('[data-page-head]')
  let menu = await openMenu(page, head)
  // "Dazu fragen" has its button in the head; the menu does not say it twice.
  await expect(menu.getByRole('menuitem')).toHaveText(['Markdown kopieren', 'Markdown exportieren', 'Word exportieren', 'Freigeben', 'Löschen'])
  await expect(head.locator('[data-research-ask]')).toBeVisible()
  const offer = menu.getByRole('menuitemcheckbox', { name: 'Im @-Menü anbieten' })
  await expect(offer).toHaveAttribute('aria-checked', 'true')
  const [download] = await Promise.all([
    page.waitForEvent('download'),
    menu.getByRole('menuitem', { name: 'Markdown exportieren' }).click(),
  ])
  expect(download.suggestedFilename()).toMatch(/^20260101_.*\.md$/)
  const file = await (await download.createReadStream()).toArray()
  const text = Buffer.concat(file).toString('utf8')
  expect(text).toMatch(/^---\nai_generated: true/)
  expect(text).toContain('## Executive Summary')
  // The offer under "@" switches and keeps its state; the menu stays open for it.
  menu = await openMenu(page, head)
  await menu.getByRole('menuitemcheckbox', { name: 'Im @-Menü anbieten' }).click()
  await expect(menu.getByRole('menuitemcheckbox', { name: 'Im @-Menü anbieten' })).toHaveAttribute('aria-checked', 'false')
  await page.keyboard.press('Escape')
  menu = await openMenu(page, head)
  await expect(menu.getByRole('menuitemcheckbox', { name: 'Im @-Menü anbieten' })).toHaveAttribute('aria-checked', 'false')
})

test('"Dazu fragen" opens a new conversation in the Agent Desk with the report attached', async ({ page }) => {
  await openDental(page)
  await page.locator('[data-research-ask]').click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  const capsule = page.locator('[data-command-pill-kind="report"]')
  await expect(capsule).toHaveCount(1)
  await expect(capsule).toHaveAttribute('data-command-pill-label', DENTAL)
})

test('the share of a research is set from the blocks: its controls stand at the three heights, a name keeps its room, and the keyboard is in it', async ({ page }) => {
  for (const size of [{ height: 800, width: 1_280 }, { height: 844, width: 390 }]) {
    await page.setViewportSize(size)
    await page.waitForTimeout(300)
    const own = page.locator('.inqtrix-research-card-place').filter({ hasNot: page.locator('[data-research-shared]') }).first()
    const menu = await openMenu(page, own)
    await menu.getByRole('menuitem', { name: 'Freigeben' }).click()
    const dialog = page.getByRole('dialog', { name: 'Freigeben' })
    await expect(dialog.locator('[data-share-record]').first()).toBeVisible()
    const seen = await dialog.evaluate((element) => ({
      // Every control of the dialog stands at one of the three heights; the
      // fields of a switch lie within its track.
      heights: [...element.querySelectorAll('button:not([role="radio"]), input, [role="radiogroup"]')]
        .filter((control) => (control as HTMLElement).offsetParent !== null)
        .map((control) => `${control.getAttribute('aria-label') ?? control.textContent?.trim()}: ${Math.round(control.getBoundingClientRect().height)}`)
        .filter((entry) => !/: (26|30|34)$/.test(entry)),
      // A shared person's name stands whole beside the controls of the row.
      cut: [...element.querySelectorAll('[data-share-record] .t-list')]
        .filter((name) => name.scrollWidth > name.clientWidth)
        .map((name) => name.textContent),
      // Where the row is too narrow for both, its controls go to a second
      // line instead of reaching out of the row.
      out: [...element.querySelectorAll('[data-share-record]')]
        .filter((row) => row.querySelector('[data-share-record-controls]')!.getBoundingClientRect().right > row.getBoundingClientRect().right + 1)
        .map((row) => row.querySelector('.t-list')?.textContent),
    }))
    expect(seen, `${size.width}`).toEqual({ cut: [], heights: [], out: [] })
    // Opened from a menu, it takes the keyboard into its search, though the
    // menu hands the focus back to its button as it closes; Escape closes it.
    await expect(dialog.getByRole('textbox', { name: 'Personen suchen (Name oder E-Mail)…' })).toBeFocused()
    await page.keyboard.press('Escape')
    await expect(dialog).toHaveCount(0)
  }
})

test('a research is deleted only after the question, and a shared one cannot be deleted from here', async ({ page }) => {
  const dental = page.locator('.inqtrix-research-card-place').filter({ hasText: 'zahnärztliche' })
  let menu = await openMenu(page, dental)
  // On a card the menu opens the research and asks about it as well.
  await expect(menu.getByRole('menuitem')).toHaveText(['Öffnen', 'Dazu fragen', 'Markdown exportieren', 'Word exportieren', 'Freigeben', 'Löschen'])
  await menu.getByRole('menuitem', { name: 'Löschen' }).click()
  const question = page.getByRole('dialog', { name: 'Recherche löschen?' })
  await expect(question).toContainText(DENTAL)
  await question.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(question).toHaveCount(0)
  await expect(cards(page)).toHaveCount(5)
  // The keyboard is back on the menu's button before it opens again.
  await expect(dental.locator('[data-research-more]')).toBeFocused()
  menu = await openMenu(page, dental)
  await menu.getByRole('menuitem', { name: 'Löschen' }).click()
  await page.getByRole('dialog', { name: 'Recherche löschen?' }).locator('[data-research-delete]').click()
  await expect(cards(page)).toHaveCount(4)
  await expect(card(page, DENTAL)).toHaveCount(0)
  // Someone else's research: no way to delete it or to share it on.
  menu = await openMenu(page, page.locator('.inqtrix-research-card-place').filter({ hasText: SHARED }))
  await expect(menu.getByRole('menuitem', { name: 'Löschen' })).toHaveCount(0)
  await expect(menu.getByRole('menuitem', { name: 'Freigeben' })).toHaveCount(0)
})

const QUESTION = 'Welche Pflichten bringt der EU AI Act für den Mittelstand?'

/** Answers the question a research asks back first, in the field under the
 * tray: free words, as the input of the Agent Desk takes them. */
async function answerGate(page: Page) {
  const gate = page.locator('[data-research-gate]')
  await expect(gate.getByText('Sollen auch Nicht-EU-Märkte betrachtet werden?')).toBeVisible({ timeout: 10_000 })
  await expect(gate.getByText('… oder unten frei antworten')).toBeVisible()
  const field = gate.locator('[data-research-gate-answer]')
  await field.getByRole('textbox', { name: 'Frei antworten …' }).fill('Nur EU, vor allem Pflichten und Fristen')
  await field.getByRole('button', { name: 'Antworten' }).click()
  await expect(gate).toHaveCount(0)
}

/** Starts a research from the place; its page opens. */
async function startResearch(page: Page) {
  await page.locator('[data-research-new]').click()
  await page.locator('.agent-inline-input').first().click()
  await page.keyboard.type(QUESTION)
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'deep-research')
}

test('a Deep Research starts from the switch of a new session, runs on its page with what its run reports, and ends with its report, never among the sessions', async ({ page }) => {
  test.setTimeout(90_000)
  await page.locator('[data-research-new]').click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  const kind = page.locator('[data-research-start-switch]')
  await expect(kind.getByRole('radio', { name: 'Deep Research' })).toHaveAttribute('aria-checked', 'true')
  await expect(page.getByRole('heading', { name: 'Welche Frage soll der Bericht beantworten?' })).toBeVisible()
  // A Deep Research goes at least "Gründlich".
  await expect(page.locator('[data-agent-composer], form').getByText(/Gründlich|Tief/).first()).toBeVisible()
  const input = page.locator('.agent-inline-input').first()
  await input.click()
  await page.keyboard.type(QUESTION)
  await page.keyboard.press('Enter')

  // Its page follows it. Like "Gründlich" it asks back first, on its page,
  // with the tray of the Agent Desk and the field its hint names below it.
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'deep-research')
  const now = page.locator('[data-research-now]')
  await expect(now).toContainText('wartet auf dich')
  await answerGate(page)
  // Then what the run does now, the figures, the course.
  await expect(now).toBeVisible()
  await expect(now.locator('[data-research-clock]')).toHaveText(/^\d+:\d\d$/)
  await expect(page.locator('[data-course-step="round"]')).toHaveCount(2, { timeout: 20_000 })
  await expect(page.locator('[data-course-step="round"]').first()).toContainText('4 Suchanfragen · 9 Quellen · 6 Aussagen · Konfidenz 5/10')
  // Every figure has its words while it runs: the sources say how many are primary.
  await expect(page.locator('[data-figure="sources"]')).toContainText('primär')
  await expect(page.locator('[data-research-now] [role="img"]')).toHaveAttribute('aria-label', /Fortschritt nach der Schätzung des Laufs: \d+ %/)
  await expect(page.locator('[data-research-report-later]')).toBeVisible()
  // Done, the report stands alone; the line and the course have gone.
  const report = page.locator('[data-research-report]')
  await expect(report.getByRole('heading', { name: 'Kernaussagen' })).toBeVisible({ timeout: 30_000 })
  await expect(now).toHaveCount(0)
  await expect(page.locator('[data-research-course]')).toHaveCount(0)
  await expect(page.locator('[data-figure="confidence"]')).toContainText('8/10')
  await expect(page.locator('[data-figure="sources"]')).toContainText('15')
  // It finished on the screen: it is no news for the sidebar.
  await expect(page.locator('[data-research-sidebar]')).toHaveCount(0)

  // It never stands among the sessions; it stands in the place, and the next
  // new session starts a conversation again.
  await expect(page.locator('[data-frame-sidebar]').getByRole('button', { name: /EU AI Act für den Mittelstand/ })).toHaveCount(0)
  await page.getByRole('navigation', { name: 'Pfad' }).getByRole('button', { name: 'Deep Research' }).click()
  await expect(page.locator('[data-research-group="week"] [data-card]')).toHaveCount(1)
  await expect(cards(page)).toHaveCount(6)
  await page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Neue Sitzung' }).click()
  await expect(page.locator('[data-research-start-switch]').getByRole('radio', { name: 'Gespräch' })).toHaveAttribute('aria-checked', 'true')
  await expect(page.getByRole('heading', { name: 'Welche Frage soll der Bericht beantworten?' })).toHaveCount(0)
})

test('a running research stands above the sessions and in the Editor\'s activity, and finished it stays until its report is opened', async ({ page }) => {
  test.setTimeout(90_000)
  await page.locator('[data-research-new]').click()
  await page.locator('.agent-inline-input').first().click()
  await page.keyboard.type(QUESTION)
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'deep-research')
  await answerGate(page)
  // Elsewhere the sidebar says it runs, in two lines, with its ring.
  await openView(page, 'Ressourcen')
  const sidebar = page.locator('[data-research-sidebar]')
  await expect(sidebar.getByRole('region', { name: 'Läuft gerade' })).toBeVisible()
  const row = sidebar.locator('[data-research-sidebar-item]')
  await expect(row).toHaveCount(1)
  await expect(row.locator('[data-research-sidebar-line]')).toHaveText(/^(Runde \d · )?(ordnet die Frage ein|plant die Suche|sucht|bewertet die Funde|beginnt)$/)
  await openAccountMenu(page)
  await expect(page.locator('[data-account-place][data-attention]')).toHaveText('Deep Research')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)
  // In the Editor the sidebar belongs to the files: the research is a row of the activity.
  await openView(page, 'Editor')
  await expect(page.locator('[data-research-activity-row]')).toHaveText('1 Recherche läuft')
  // The Agent Desk holds no research: it opens without one, for a conversation.
  await openView(page, 'Agent Desk')
  await expect(page.locator('[data-research-start-switch]').getByRole('radio', { name: 'Gespräch' })).toHaveAttribute('aria-checked', 'true')
  // Finished while elsewhere, it stays as "Fertig" until its report is opened.
  await openView(page, 'Ressourcen')
  await expect(sidebar.getByRole('region', { name: 'Fertig' })).toBeVisible({ timeout: 30_000 })
  await expect(row.locator('[data-research-sidebar-line]')).toHaveText('Bericht fertig')
  await row.click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'deep-research')
  await expect(page.locator('[data-research-report]')).toBeVisible()
  await expect(sidebar).toHaveCount(0)
})

test('the bars of the statements on cards side by side stand at one height, with a note beside them or without', async ({ page }) => {
  const cardsAndBars = page.locator('[data-research-group="earlier"] [data-card]')
  await expect(cardsAndBars).toHaveCount(5)
  const placed = await cardsAndBars.evaluateAll((cards) => cards.map((card) => {
    const bar = card.querySelector('[data-research-bar] > .inqtrix-fbar')!.getBoundingClientRect()
    const box = card.getBoundingClientRect()
    return {
      fromFoot: Math.round(box.bottom - bar.bottom),
      note: card.querySelector('[data-research-attention]') !== null,
      row: Math.round(box.top),
      top: Math.round(bar.top),
    }
  }))
  // Cards with a note and cards without one are both there.
  expect(new Set(placed.map((card) => card.note))).toEqual(new Set([true, false]))
  // Every bar sits as far above its card's foot as every other one, so in a
  // row the bars stand at one height.
  expect(new Set(placed.map((card) => card.fromFoot)).size).toBe(1)
  for (const row of new Set(placed.map((card) => card.row))) {
    expect(new Set(placed.filter((card) => card.row === row).map((card) => card.top)).size).toBe(1)
  }
})

test('the report of a research of the Agent Desk opens its sources at a citation, the passage the review marked under "Aussagen", and the review in the overview', async ({ page }) => {
  test.setTimeout(90_000)
  await startResearch(page)
  await answerGate(page)
  const report = page.locator('[data-research-report]')
  const mark = report.locator('.claim-mark[data-claim-first]')
  await expect(mark).toHaveText(/kleinere Anbieter suchen Partnerschaften/, { timeout: 40_000 })
  // The passage carries a fine line at the margin of its paragraph.
  expect(await mark.evaluate((element) => getComputedStyle(element.closest('p')!, '::before').width)).toBe('2px')
  // The figure of the sources counts those the report cites.
  await expect(page.locator('[data-figure="sources"]')).toContainText('5 im Bericht zitiert')

  // A click opens the statement under "Aussagen", with the mark of a warning.
  await mark.click()
  const sheet = page.locator('[data-research-sheet]')
  await expect(sheet).toHaveAttribute('data-research-sheet', 'claims')
  await expect(sheet).toContainText('1 Stelle, die die Prüfung markiert hat.')
  const row = sheet.locator('[data-research-mark][data-focused]')
  await expect(row).toContainText('kleinere Anbieter suchen Partnerschaften mit etablierten Compliance-Plattformen')
  await expect(row).toContainText('nicht ausreichend belegt')
  await expect(row).not.toContainText('[W1]')
  // The statement brings its place in the report into view, with the focus.
  await row.getByRole('button').click()
  await expect(mark).toBeFocused()
  await expect(mark).toBeInViewport()

  // A citation opens its source; a passage of the knowledge says it is one.
  await report.locator('a[href="#kref-K2"]').first().click()
  await expect(sheet).toHaveAttribute('data-research-sheet', 'sources')
  const knowledge = sheet.locator('[data-research-source="K2"]')
  await expect(knowledge).toHaveAttribute('data-focused', '')
  await expect(knowledge).toContainText('Wissen · 2× zitiert')
  await expect(knowledge.getByRole('link')).toHaveCount(0)
  await expect(report.locator('a[data-cited-lit]')).toHaveCount(2)
  const web = sheet.locator('[data-research-source="W2"]')
  await web.getByRole('button').click()
  // The references name no level: none is claimed.
  await expect(web).toContainText('example.com · 1× zitiert')
  await expect(web).not.toContainText('nicht eingeordnet')
  await expect(web.getByRole('link', { name: 'Seite öffnen' })).toHaveAttribute('href', /^https:\/\//)

  // The overview names the review in the server's words, the course its steps.
  await page.locator('[data-figure="confidence"]').click()
  await expect(sheet.locator('[data-research-part="review"]')).toContainText('Geprüft · 5 Aussagen')
  // It is named as the review of the report, so that its count of statements
  // does not read as a second count of the research's own.
  await expect(sheet.locator('[data-research-part="review"]')).toContainText('Prüfung des Berichts')
  await expect(sheet.locator('[data-research-unreviewed]')).toHaveCount(0)
  await page.locator('[data-figure="searches"]').click()
  await expect(sheet.locator('[data-course-step="round"]')).toHaveCount(2)
  // In the narrow sheet a round keeps its name whole beside what it brought.
  for (const step of await sheet.locator('[data-course-step="round"]').all()) {
    const placed = await step.evaluate((row) => {
      const [, title, detail] = [...row.children] as HTMLElement[]
      const words = document.createRange()
      words.selectNodeContents(title)
      const name = words.getBoundingClientRect()
      const yielded = detail.getBoundingClientRect()
      return {
        crossing: name.right > yielded.left + 1 && name.bottom > yielded.top + 1 && yielded.bottom > name.top + 1,
        lines: words.getClientRects().length,
      }
    })
    expect(placed).toEqual({ crossing: false, lines: 1 })
  }
  // By key: Enter on the marked passage opens it as a click does.
  await mark.focus()
  await page.keyboard.press('Enter')
  await expect(sheet).toHaveAttribute('data-research-sheet', 'claims')
})

test('a research stopped at its question says so calmly, after a question, and "Erneut starten" puts its question into a new research, asking before it replaces a draft', async ({ page }) => {
  test.setTimeout(60_000)
  await startResearch(page)
  const gate = page.locator('[data-research-gate]')
  await expect(gate).toBeVisible({ timeout: 10_000 })
  // Stopping asks first; keeping it running changes nothing.
  await page.locator('[data-research-cancel]').click()
  const dialog = page.getByRole('dialog', { name: 'Recherche abbrechen?' })
  await expect(dialog).toContainText('Was sie bis jetzt gefunden hat, bleibt stehen; einen Bericht gibt es dann nicht.')
  await dialog.getByRole('button', { name: 'Weiterlaufen lassen' }).click()
  await expect(dialog).toHaveCount(0)
  await expect(gate).toBeVisible()
  await page.locator('[data-research-cancel]').click()
  await page.locator('[data-research-cancel-confirm]').click()
  const ended = page.locator('[data-research-ended-line="cancelled"]')
  await expect(ended).toContainText('Abgebrochen')
  await expect(gate).toHaveCount(0)
  await expect(page.locator('[data-research-cancel]')).toHaveCount(0)
  // Stopped by the person, it is no fault: the ground of a card, no colour of an error.
  const ground = (element: Element) => getComputedStyle(element).backgroundColor
  expect(await ended.evaluate(ground)).toBe(await page.locator('.inqtrix-figs').evaluate(ground))

  // A draft waits in the input of a new session of the Agent Desk.
  await openView(page, 'Agent Desk')
  await page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Neue Sitzung' }).click()
  await page.locator('.agent-inline-input').first().click()
  await page.keyboard.type('Mein Entwurf')
  await openView(page, 'Deep Research')
  await expect(ended).toBeVisible()
  await page.locator('[data-research-restart]').click()
  const replace = page.locator('[data-research-restart-replace]')
  await expect(replace).toContainText('Im Eingabefeld steht ein Entwurf.')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'deep-research')
  await replace.getByRole('button', { name: 'Ersetzen' }).click()
  // The Agent Desk opens a new research with the whole question in its input.
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await expect(page.locator('[data-research-start-switch]').getByRole('radio', { name: 'Deep Research' })).toHaveAttribute('aria-checked', 'true')
  await expect(page.locator('.agent-inline-input').first()).toHaveText(QUESTION)
})

test('a research stopped while it searches keeps its figures, says the round it stood in, and plays nothing more', async ({ page }) => {
  test.setTimeout(60_000)
  await startResearch(page)
  await answerGate(page)
  await expect(page.locator('[data-course-step="round"]')).toHaveCount(1, { timeout: 20_000 })
  await page.locator('[data-research-cancel]').click()
  await page.locator('[data-research-cancel-confirm]').click()
  const ended = page.locator('[data-research-ended-line="cancelled"]')
  await expect(ended).toContainText(/^Abgebrochen · in Runde \d/)
  await expect(page.locator('[data-figure="sources"]')).toContainText(/\d/)
  // What the run had still to do does not come: no report, no running line.
  await page.waitForTimeout(12_000)
  await expect(ended).toBeVisible()
  await expect(page.locator('[data-research-report]')).toHaveCount(0)
  await expect(page.locator('[data-research-now]')).toHaveCount(0)
})
