import { expect, test, type Locator, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, installEmptyDeletionFeed } from './demoApp'

// The question: does the search window find what a person means by a few
// letters (a session, a research, a document), whatever the case, accents
// or ß, and open it at its place with the keyboard alone? Does it open from
// anywhere, by the corner's lens and by its key, and close again without a
// trace? The sidebar's lists have no search of their own any more.

const SEARCH = '[data-window][data-size="search"]'
const SESSION = 'Digitaler Zwilling eines Batteriespeichers'
const RESEARCH = 'Sollen zahnärztliche Leistungen'
const DOCUMENT = 'EU AI Act – Open-Source-Modelle.md'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 800, width: 1_280 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
})

function searchWindow(page: Page): Locator {
  return page.locator(SEARCH)
}

function field(page: Page): Locator {
  return page.getByRole('combobox', { name: 'Suchen' })
}

function candidate(page: Page): Locator {
  return searchWindow(page).locator('[role="option"][aria-selected="true"]')
}

function lens(page: Page): Locator {
  return page.locator('[data-frame-corner] [data-frame-search]').filter({ visible: true })
}

async function openByLens(page: Page): Promise<void> {
  await lens(page).click()
  await expect(field(page)).toBeFocused()
}

/** Whether the keyboard is in what the frame shows, below the corner. */
function focusInContent(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const content = document.querySelector('[data-frame-content]')
    return Boolean(content && document.activeElement && content.contains(document.activeElement))
  })
}

/** The place of the candidate among the options. */
function candidateIndex(page: Page): Promise<number> {
  return searchWindow(page).getByRole('option')
    .evaluateAll((options) => options.findIndex((option) => option.getAttribute('aria-selected') === 'true'))
}

test('the lens and the key open the search over the app, and it closes without a trace', async ({ page }) => {
  // The lens names its key, for assistive technology too.
  await expect(lens(page)).toHaveAttribute('aria-keyshortcuts', 'Control+K')
  await openByLens(page)
  // Before anything is typed it shows what was worked on last, the first
  // of it chosen.
  const recent = searchWindow(page).getByRole('group', { name: 'Zuletzt' }).getByRole('option')
  await expect(recent).toHaveCount(5)
  await expect(candidate(page)).toHaveCount(1)
  await expect(recent.first()).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('Escape')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(lens(page)).toBeFocused()

  // The key opens it from a text field too, the same key closes it, and the
  // field gets the keyboard back. The query is gone the next time.
  const composer = page.getByRole('textbox').filter({ visible: true }).first()
  await composer.click()
  await page.keyboard.press('Control+k')
  await expect(field(page)).toBeFocused()
  await field(page).fill('maxwell')
  await page.keyboard.press('Control+k')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(composer).toBeFocused()
  await page.keyboard.press('Control+k')
  await expect(field(page)).toHaveValue('')

  // A key held down acts once: the second press repeats the first.
  await page.keyboard.press('Escape')
  await expect(searchWindow(page)).toHaveCount(0)
  await page.keyboard.down('Control')
  await page.keyboard.down('k')
  await page.keyboard.down('k')
  await page.keyboard.up('k')
  await page.keyboard.up('Control')
  await expect(field(page)).toBeFocused()
})

test('a key makes way for its window: a sidebar held over the view closes, and the focus comes back to its button', async ({ page }) => {
  // Below 1200 px the sidebar lies over the view; a click holds it there.
  await page.setViewportSize({ height: 800, width: 1_100 })
  const frame = page.locator('[data-frame]')
  await expect(frame).toHaveAttribute('data-sidebar', 'closed')
  await page.getByRole('button', { name: 'Seitenleiste einblenden' }).click()
  await expect(frame).toHaveAttribute('data-sidebar', 'floating')
  await page.locator('[data-frame-sidebar]').getByRole('button', { exact: true, name: 'Editor' }).focus()
  await page.keyboard.press('Control+k')
  await expect(field(page)).toBeFocused()
  await expect(frame).toHaveAttribute('data-sidebar', 'closed')
  await page.keyboard.press('Escape')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Seitenleiste einblenden' })).toBeFocused()
})

test('an index chosen over the form that creates one opens in its sheet', async ({ page }) => {
  // The form first, from the search's own action.
  await page.keyboard.press('Control+k')
  await field(page).fill('index erstellen')
  await expect(candidate(page)).toContainText('Index erstellen')
  await page.keyboard.press('Enter')
  const sheet = page.locator('[data-sheet="index"][data-state="open"]')
  await expect(sheet.getByRole('heading', { name: 'Index erstellen' })).toBeVisible()
  // Then an index over it.
  await page.keyboard.press('Control+k')
  await field(page).fill('eu-recht')
  await expect(candidate(page)).toContainText('EU-Recht')
  await page.keyboard.press('Enter')
  await expect(sheet.getByRole('heading', { name: 'EU-Recht' })).toBeVisible()
  await expect(sheet.getByRole('heading', { name: 'Index erstellen' })).toHaveCount(0)
})

test('finds a session, a research and a document by a few letters and opens each at its place with the keyboard alone', async ({ page }) => {
  // Upper case finds lower case: the session opens in the Agent Desk.
  await page.keyboard.press('Control+k')
  await field(page).fill('BATTERIE')
  await expect(candidate(page)).toContainText(SESSION)
  await page.keyboard.press('Enter')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await expect(page.getByRole('complementary', { name: 'Sitzungen' }).filter({ visible: true })
    .getByRole('button', { exact: true, name: SESSION })).toHaveAttribute('aria-pressed', 'true')
  // The keyboard went to what opened, not back to the lens.
  await expect.poll(() => focusInContent(page)).toBe(true)

  // An accent is found without it: the research opens on its page.
  await page.keyboard.press('Control+k')
  await field(page).fill('zahnarztliche')
  await expect(searchWindow(page).getByRole('group', { name: 'Deep Research' })).toBeVisible()
  await expect(candidate(page)).toContainText(RESEARCH)
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'deep-research')
  await expect(page.locator('[data-research-title]')).toContainText(RESEARCH)

  // A word inside a name finds it too: the document opens in the Editor.
  await page.keyboard.press('Control+k')
  await field(page).fill('source-modelle')
  await expect(candidate(page)).toContainText(DOCUMENT)
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')
  await expect(page.locator('[data-editor-topbar-title]').filter({ visible: true })).toContainText(DOCUMENT.replace(/\.md$/, ''))
})

test('on a narrow screen too the keyboard goes to what opened, and comes back there from the next search', async ({ page }) => {
  // Below 1024 px the corner with the lens stands in a row above the view.
  await page.setViewportSize({ height: 800, width: 800 })
  await openByLens(page)
  await field(page).fill('batterie')
  await expect(candidate(page)).toContainText(SESSION)
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await expect.poll(() => focusInContent(page)).toBe(true)
  // The key opens the next search from there, and Escape gives the keyboard
  // back to the same place.
  await page.keyboard.press('Control+k')
  await expect(field(page)).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect.poll(() => focusInContent(page)).toBe(true)
})

test('a window the search opens gives the keyboard back to the lens when it closes', async ({ page }) => {
  await openByLens(page)
  await field(page).fill('darstellung')
  await expect(candidate(page)).toContainText('Einstellungen')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-window]').getByRole('heading', { exact: true, level: 2, name: 'Darstellung' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-window]')).toHaveCount(0)
  await expect(lens(page)).toBeFocused()
})

test('the keys do nothing over another window or an open menu, and the browser does not take them either', async ({ page }) => {
  // What became of the last K that reached the page: whether anything had
  // kept the browser from acting on it.
  await page.evaluate(() => {
    window.addEventListener('keydown', (event) => {
      if (event.key.toLowerCase() === 'k') (window as unknown as { lastK: boolean }).lastK = event.defaultPrevented
    })
  })
  const lastK = () => page.evaluate(() => (window as unknown as { lastK?: boolean }).lastK)

  // Over the settings.
  await page.keyboard.press('Control+,')
  const windows = page.locator('[data-window]')
  await expect(windows.getByRole('heading', { exact: true, name: 'Allgemein' })).toBeVisible()
  await page.keyboard.press('Control+k')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(windows).toHaveCount(1)
  await expect.poll(lastK).toBe(true)
  await page.keyboard.press('Escape')
  await expect(windows).toHaveCount(0)

  // Over an open menu: the menu keeps the keyboard.
  await page.evaluate(() => {
    delete (window as unknown as { lastK?: boolean }).lastK
  })
  await page.locator('[data-account-trigger]').filter({ visible: true }).click()
  const menu = page.getByRole('menu')
  await expect(menu).toBeVisible()
  await page.keyboard.press('Control+k')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(menu).toBeVisible()
  await expect.poll(lastK).toBe(true)
  await page.keyboard.press('Escape')
  await expect(menu).toHaveCount(0)
})

test('over a panel that lies over the work on a narrow screen the keys work, as the lens beside it does, and the keyboard comes back to the panel', async ({ page }) => {
  // The Editor at 800 px with a document, its assistant in the panel that
  // lies over the text there.
  await page.setViewportSize({ height: 800, width: 800 })
  await page.keyboard.press('Control+k')
  await field(page).fill('source-modelle')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')
  await page.locator('[aria-controls="editor-comments-panel"]').filter({ visible: true }).first().click()
  const panel = page.locator('#editor-comments-panel[role="dialog"]')
  await expect(panel).toBeVisible()
  await expect.poll(() => panel.evaluate((element) => element.contains(document.activeElement))).toBe(true)
  // The control in the panel that has the keyboard now gets it back.
  const before = await page.evaluateHandle(() => document.activeElement)
  const backAgain = () => page.evaluate((element) => document.activeElement === element, before)

  await page.keyboard.press('Control+k')
  await expect(field(page)).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(panel).toBeVisible()
  await expect.poll(backAgain).toBe(true)

  await page.keyboard.press('Control+,')
  await expect(page.locator('[data-window]').getByRole('heading', { exact: true, name: 'Allgemein' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-window]')).toHaveCount(0)
  await expect(panel).toBeVisible()
  await expect.poll(backAgain).toBe(true)
})

test('a choice in a search over a panel that it closes leaves the keyboard in what opened, also once the panel has gone', async ({ page }) => {
  // The Agent Desk's canvas lies over the open session at 800 px; another
  // session, one without a canvas of its own, closes it, and it fades out.
  await page.setViewportSize({ height: 800, width: 800 })
  await page.locator('[aria-controls="agent-canvas-panel"]').filter({ visible: true }).first().click()
  const panel = page.locator('#agent-canvas-panel[role="dialog"]')
  await expect(panel).toBeVisible()
  await expect.poll(() => panel.evaluate((element) => element.contains(document.activeElement))).toBe(true)
  await page.keyboard.press('Control+k')
  await field(page).fill('darstellungsstandard')
  await expect(candidate(page)).toContainText('Darstellungsstandard')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await expect(panel).toHaveCount(0)
  await expect.poll(() => focusInContent(page)).toBe(true)
})

test('on a phone the key makes way from the drawer, as from a sidebar held over the view, and the keyboard comes back to its button', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  const button = page.locator('[data-frame-corner] button').first()
  await button.click()
  const drawer = page.locator('[data-frame-drawer]')
  await expect(drawer).toBeVisible()
  await expect.poll(() => drawer.evaluate((element) => element.contains(document.activeElement))).toBe(true)
  await page.keyboard.press('Control+k')
  await expect(field(page)).toBeFocused()
  await expect(drawer).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(button).toBeFocused()

  // The comma makes way too, for the settings.
  await button.click()
  await expect(drawer).toBeVisible()
  await expect.poll(() => drawer.evaluate((element) => element.contains(document.activeElement))).toBe(true)
  await page.keyboard.press('Control+,')
  await expect(page.locator('[data-window]')).toHaveCount(1)
  await expect(drawer).toHaveCount(0)
})

test('a click opens a row, and a click on „Alle n zeigen“ shows the rest and leaves the keyboard in the field', async ({ page }) => {
  await openByLens(page)
  await field(page).fill('e')
  const more = searchWindow(page).locator('[data-search-more]').first()
  await expect(more).toBeVisible()
  const group = await more.getAttribute('data-search-more')
  const rows = searchWindow(page).locator(`[data-search-group="${group}"] [data-search-item]`)
  await expect(rows).toHaveCount(5)
  await more.click()
  await expect(searchWindow(page).locator(`[data-search-more="${group}"]`)).toHaveCount(0)
  await expect.poll(() => rows.count()).toBeGreaterThan(5)
  await expect(field(page)).toBeFocused()
  // The keys go on working.
  const before = await candidateIndex(page)
  await page.keyboard.press('ArrowDown')
  await expect.poll(() => candidateIndex(page)).toBe(before + 1)

  await field(page).fill('batterie')
  await searchWindow(page).locator('[data-search-item]').filter({ hasText: SESSION }).click()
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await expect(page.getByRole('complementary', { name: 'Sitzungen' }).filter({ visible: true })
    .getByRole('button', { exact: true, name: SESSION })).toHaveAttribute('aria-pressed', 'true')
})

test('Page Down and Page Up move by what the list shows and stop at its ends; Home and End stay with the field', async ({ page }) => {
  await openByLens(page)
  await field(page).fill('e')
  const options = searchWindow(page).getByRole('option')
  await expect(options.nth(15)).toBeAttached()
  const last = (await options.count()) - 1
  await page.keyboard.press('PageDown')
  // More than a step, and still in sight.
  expect(await candidateIndex(page)).toBeGreaterThan(1)
  await expect(candidate(page)).toBeInViewport()
  for (let press = 0; press < 30; press += 1) await page.keyboard.press('PageDown')
  expect(await candidateIndex(page)).toBe(last)
  await page.keyboard.press('Home')
  expect(await candidateIndex(page)).toBe(last)
  await expect(field(page)).toHaveJSProperty('selectionStart', 0)
  for (let press = 0; press < 30; press += 1) await page.keyboard.press('PageUp')
  expect(await candidateIndex(page)).toBe(0)
  await page.keyboard.press('End')
  expect(await candidateIndex(page)).toBe(0)
})

test('the pointer chooses the row it moves over, not one that passes beneath it at rest', async ({ page }) => {
  await openByLens(page)
  await field(page).fill('e')
  const options = searchWindow(page).getByRole('option')
  await expect(options.nth(3)).toBeVisible()
  const box = (await options.nth(2).boundingBox())!
  const at = { x: Math.round(box.x + box.width / 2), y: Math.round(box.y + box.height / 2) }
  await page.mouse.move(at.x, at.y)
  await expect(options.nth(2)).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowDown')
  await expect(options.nth(3)).toHaveAttribute('aria-selected', 'true')
  // What a browser sends when the list moves beneath a pointer at rest: a
  // move to where the pointer already is.
  await options.nth(2).evaluate((row, point) => {
    row.dispatchEvent(new PointerEvent('pointermove', { bubbles: true, clientX: point.x, clientY: point.y }))
  }, at)
  // React draws what a pointer move changes a moment later than a key: two
  // frames on, the candidate is still the one the keyboard chose.
  await page.evaluate(() => new Promise<void>((done) => {
    requestAnimationFrame(() => requestAnimationFrame(() => done()))
  }))
  expect(await candidateIndex(page)).toBe(3)
})

test('while it fades out, the window keeps what it showed', async ({ page }) => {
  // Long enough to look at the window as it goes.
  await page.addStyleTag({ content: '.inqtrix-window-layer[data-state="closed"] { animation-duration: 3s !important; }' })
  await openByLens(page)
  await field(page).fill('batterie')
  await expect(candidate(page)).toContainText(SESSION)
  await page.keyboard.press('Enter')
  const going = page.locator('[data-window-layer][data-state="closed"]')
  await expect(going).toBeAttached()
  await expect(going.locator('[data-search-item]').filter({ hasText: SESSION })).toBeAttached()
  await expect(going.getByText(/Nichts gefunden/)).toHaveCount(0)
})

test('marks what it found, moves the candidate with the arrows and says when nothing matches', async ({ page }) => {
  await openByLens(page)
  await field(page).fill('ki')
  // What the query found stands out in the name.
  await expect(candidate(page).locator('mark').first()).toHaveText(/^ki$/i)
  // The arrows move the candidate through every group and come round again.
  const options = searchWindow(page).getByRole('option')
  await expect(options.nth(1)).toBeAttached()
  await page.keyboard.press('ArrowUp')
  await expect(options.last()).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowDown')
  await expect(options.first()).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('ArrowDown')
  await expect(options.nth(1)).toHaveAttribute('aria-selected', 'true')
  // The field names the candidate for assistive technology.
  const candidateId = await options.nth(1).getAttribute('id')
  await expect(field(page)).toHaveAttribute('aria-activedescendant', candidateId!)

  await field(page).fill('xyzxyz')
  await expect(searchWindow(page).getByText('Nichts gefunden für „xyzxyz“')).toBeVisible()
  await expect(options).toHaveCount(0)
  await expect(searchWindow(page).locator('[aria-live="polite"]')).toHaveText('0 Treffer')
})

test('a research says whole when it was asked, how long and how deep it went, beside a long question', async ({ page }) => {
  for (const size of [{ height: 800, width: 1_280 }, { height: 844, width: 390 }]) {
    await page.setViewportSize(size)
    await page.keyboard.press('Control+k')
    await expect(field(page)).toBeFocused()
    await field(page).fill('e')
    const hints = searchWindow(page).locator('[data-search-group="research"] .inqtrix-search-row-hint')
    await expect(hints.first()).toBeVisible()
    const seen = await hints.evaluateAll((spans) => spans.map((span) => ({
      text: span.textContent ?? '',
      whole: span.scrollWidth <= span.clientWidth,
    })))
    expect(seen.length, `${size.width}`).toBeGreaterThan(1)
    for (const one of seen) {
      expect(one.text, `${size.width}`).toMatch(/ · \d+ Min · Tief$/)
      expect(one.whole, `${size.width}: ${one.text}`).toBe(true)
    }
    await page.keyboard.press('Escape')
    await expect(searchWindow(page)).toHaveCount(0)
  }
})

test('a session opened from the search comes into sight in the sidebar, which rolls to it', async ({ page }) => {
  // Low enough that the six sessions of the demo do not fit the sidebar.
  await page.setViewportSize({ height: 320, width: 1_280 })
  const names = page.locator('[data-frame-sidebar] [data-explorer-name]')
  await expect(names.first()).toBeVisible()
  const last = (await names.allInnerTexts()).at(-1)!
  // Whether a name stands within the part of the list its scroll shows.
  const inSight = (name: string) => names.filter({ hasText: name }).first().evaluate((element) => {
    let box: HTMLElement | null = element.parentElement
    while (box && !(box.scrollHeight > box.clientHeight && /auto|scroll/.test(getComputedStyle(box).overflowY))) box = box.parentElement
    if (!box) return true
    box.dataset.probeScroll = String(box.scrollTop)
    const row = element.getBoundingClientRect()
    const view = box.getBoundingClientRect()
    return row.top >= view.top - 1 && row.bottom <= view.bottom + 1
  })
  // The list is taller than the window: the last session lies out of sight.
  expect(await inSight(last)).toBe(false)

  await page.keyboard.press('Control+k')
  await expect(field(page)).toBeFocused()
  await field(page).fill(last)
  await expect(candidate(page)).toContainText(last)
  await page.keyboard.press('Enter')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect.poll(() => inSight(last)).toBe(true)
  await expect(names.filter({ hasText: last }).first().locator('xpath=ancestor::button[1]')).toHaveAttribute('aria-pressed', 'true')
})

test('a file, an index, a template and a section of the settings open where they live', async ({ page }) => {
  // A file opens in its sheet among the resources. A text file, as the
  // browser of the tests' Firefox loses the page over a PDF.
  await page.keyboard.press('Control+k')
  await field(page).fill('markt-notizen')
  await expect(candidate(page)).toContainText('Markt-Notizen.txt')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'database')
  await expect(page.locator('[data-sheet][data-state="open"]')).toContainText('Markt-Notizen.txt')

  // An index opens in its sheet, under the knowledge.
  await page.keyboard.press('Control+k')
  await field(page).fill('eu-recht')
  await expect(searchWindow(page).getByRole('group', { name: 'Wissen' })).toBeVisible()
  await expect(candidate(page)).toContainText('EU-Recht')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-resources]')).toHaveAttribute('data-resources-tab', 'knowledge')
  await expect(page.locator('[data-sheet][data-state="open"]')).toContainText('EU-Recht')

  // A template opens in its sheet, found by the name one calls it by.
  await page.keyboard.press('Control+k')
  await field(page).fill('@rules:briefing')
  await expect(candidate(page)).toContainText('Executive Briefing')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'prompt-library')
  await expect(page.locator('[data-sheet][data-state="open"]').getByRole('textbox', { name: 'Titel' })).toHaveValue('Executive Briefing')

  // A section of the settings opens its window there.
  await page.keyboard.press('Control+k')
  await field(page).fill('darstellung')
  await expect(candidate(page)).toContainText('Darstellung')
  await expect(candidate(page)).toContainText('Einstellungen')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-window]').getByRole('heading', { exact: true, level: 2, name: 'Darstellung' })).toBeVisible()
})

test('a collection of the server is found under the knowledge and opens in its sheet, as its card opens it', async ({ page }) => {
  await installEmptyDeletionFeed(page)
  await page.route('**/v1/knowledge/indexing-jobs', route => (
    route.request().method() === 'GET' ? route.fulfill({ json: { data: [] } }) : route.fallback()
  ))
  // A server with knowledge and one collection of its own. The demo has no
  // knowledge, and loading the page again ends the demo.
  await page.route('**/v1/capabilities', (route) => route.fulfill({
    json: {
      algorithms: [],
      features: { embedding_provider: true, knowledge: true, multi_stack: false, openapi: false },
      timeouts: { chat_wait_seconds: 3_630, editor_wait_seconds: 630, text_wait_seconds: 630 },
    },
  }))
  await page.route(/\/v1\/knowledge\/collections(?:\?.*)?$/, (route) => (route.request().method() === 'GET'
    ? route.fulfill({
        json: {
          data: [{
            access: { mode: 'owner' },
            created_at: 1_795_100_000,
            document_count: 10,
            embedding_dim: 1_536,
            embedding_model: 'text-embedding-3-small',
            id: 'kc-rules',
            name: 'Richtlinien der Abteilung',
          }],
        },
      })
    : route.fallback()))
  await page.route(/\/v1\/knowledge\/collections\/[^/?]+\/documents(?:\?.*)?$/, (route) => route.fulfill({ json: { data: [], next_cursor: null } }))
  await page.reload({ waitUntil: 'domcontentloaded' })
  await expect(page.locator('[data-account-trigger]').filter({ visible: true })).toBeVisible()

  await page.keyboard.press('Control+k')
  await field(page).fill('richtlinien')
  const knowledge = searchWindow(page).getByRole('group', { name: 'Wissen' }).getByRole('option')
  await expect(knowledge).toHaveCount(1)
  await expect(knowledge).toContainText('Richtlinien der Abteilung')
  await expect(knowledge).toContainText('10 Dokumente')
  await expect(candidate(page)).toContainText('Richtlinien der Abteilung')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'database')
  await expect(page.locator('[data-resources]')).toHaveAttribute('data-resources-tab', 'knowledge')
  await expect(page.locator('[data-sheet][data-state="open"]')).toContainText('Richtlinien der Abteilung')
})

test('the actions do what they say, each with the handle the app has for it', async ({ page }) => {
  // Before anything is typed, the actions one reaches for most.
  await page.keyboard.press('Control+k')
  await expect(searchWindow(page).getByRole('group', { name: 'Aktionen' }).getByRole('option')).toHaveCount(5)
  // The appearance turns dark, and the action for the dark one is gone.
  await field(page).fill('dunkel')
  await expect(candidate(page)).toContainText('Darstellung: Dunkel')
  await page.keyboard.press('Enter')
  await expect(page.locator('html')).toHaveClass(/\bdark\b/)
  await page.keyboard.press('Control+k')
  await field(page).fill('dunkel')
  await expect(searchWindow(page).getByRole('option', { name: /Darstellung: Dunkel/ })).toHaveCount(0)
  await page.keyboard.press('Escape')

  // A new Deep Research opens the Agent Desk with the switch on it.
  await page.keyboard.press('Control+k')
  await field(page).fill('neue deep')
  await expect(candidate(page)).toContainText('Neue Deep Research')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'agent')
  await expect(page.locator('[data-research-start-switch]').getByRole('radio', { name: 'Deep Research' })).toHaveAttribute('aria-checked', 'true')

  // A new document opens the Editor with one document more.
  await page.locator('[data-frame]').getByRole('button', { exact: true, name: 'Editor' }).first().click()
  const documents = page.locator('[data-frame-slot] [data-editor-document-id]')
  await expect(documents.first()).toBeVisible()
  const before = await documents.count()
  await page.keyboard.press('Control+k')
  await field(page).fill('neues dokument')
  await expect(candidate(page)).toContainText('Neues Dokument')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')
  await expect(documents).toHaveCount(before + 1)

  // The language turns English, and back.
  await page.keyboard.press('Control+k')
  await field(page).fill('english')
  await expect(candidate(page)).toContainText('Sprache: English')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame-corner] [data-frame-search]').filter({ visible: true })).toHaveAttribute('aria-label', 'Search')
  await page.keyboard.press('Control+k')
  await page.getByRole('combobox', { name: 'Search' }).fill('deutsch')
  await expect(candidate(page)).toContainText('Language: Deutsch')
  await page.keyboard.press('Enter')
  await expect(page.locator('[data-frame-corner] [data-frame-search]').filter({ visible: true })).toHaveAttribute('aria-label', 'Suchen')
})

test('uploading from the search opens the chooser at once and brings the files to the resources', async ({ page }) => {
  // Waited for before the search opens: the browser intercepts a chooser
  // only once someone waits for one, and a single key press can be quicker.
  const chooser = page.waitForEvent('filechooser')
  await page.keyboard.press('Control+k')
  await field(page).fill('hochladen')
  await expect(candidate(page)).toContainText('Dateien hochladen')
  await page.keyboard.press('Enter')
  await (await chooser).setFiles({ buffer: Buffer.from('Ein kurzer Text.'), mimeType: 'text/plain', name: 'Notiz.txt' })
  // The resources ask where the file goes, as for their own button.
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'database')
  await expect(page.getByRole('dialog', { name: 'Wohin mit der Datei?' })).toBeVisible()
})

test('Control and the comma open the settings, but not over another window', async ({ page }) => {
  await page.keyboard.press('Control+,')
  await expect(page.locator('[data-window]').getByRole('heading', { exact: true, name: 'Allgemein' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-window]')).toHaveCount(0)
  // Over the search the key does nothing; the search offers the settings itself.
  await page.keyboard.press('Control+k')
  await page.keyboard.press('Control+,')
  await expect(searchWindow(page)).toBeVisible()
  await expect(page.locator('[data-window]')).toHaveCount(1)
  await field(page).fill('einstellungen')
  await expect(candidate(page)).toContainText('Einstellungen öffnen')
  await expect(candidate(page).locator('kbd')).toHaveText('Strg ,')
  await page.keyboard.press('Enter')
  await expect(searchWindow(page)).toHaveCount(0)
  await expect(page.locator('[data-window]').getByRole('heading', { exact: true, name: 'Allgemein' })).toBeVisible()
})

test('a section of the settings is found by the name of the group its window lists it under', async ({ page }) => {
  await page.keyboard.press('Control+k')
  await field(page).fill('konto')
  const sections = searchWindow(page).getByRole('group', { name: 'Einstellungen' }).getByRole('option')
  await expect(sections.first()).toContainText('Allgemein')
  await expect(sections.filter({ hasText: 'Sicherheit' })).toHaveCount(1)
  // „Darstellung“ stands under „App“.
  await expect(sections.filter({ hasText: 'Darstellung' })).toHaveCount(0)
})

test('the lists of the sidebar have no search of their own', async ({ page }) => {
  const slot = page.locator('[data-frame] [data-frame-slot]')
  await expect(slot.getByRole('complementary', { name: 'Sitzungen' })).toBeVisible()
  await expect(slot.getByRole('searchbox')).toHaveCount(0)
  await page.locator('[data-frame]').getByRole('button', { exact: true, name: 'Editor' }).first().click()
  await expect(slot.getByRole('complementary', { name: 'Dokumente' })).toBeVisible()
  await expect(slot.getByRole('searchbox')).toHaveCount(0)
})
