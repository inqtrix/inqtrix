import { expect, test, type Locator, type Page } from '@playwright/test'

import { adminWindow, enableDemoMode, installBackendFreeDiscoveryRoutes, openAdmin } from './demoApp'

// The question: are the quotas of the administration a list like every other
// list of the app, with the limit for everyone as its first row, and does a
// row open in place, so that an administrator sets a limit right under the
// column of its value, without leaving the list and without reading anything
// twice?

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.clear()
    window.sessionStorage.clear()
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 820, width: 1366 })
  // The demo's period begins at the moment the page loads; a fixed day keeps
  // the period this spec reads from following the calendar.
  await page.clock.setFixedTime(new Date('2026-11-20T10:00:00'))
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openAdmin(page, 'Kontingente')
})

const list = (page: Page) => adminWindow(page).locator('[data-admin-quotas-list]')
const row = (page: Page, name: string) => list(page).locator('[data-list-row]').filter({ hasText: name })
const nameOf = (page: Page, name: string) => row(page, name).locator('[data-list-name]')
const detail = (page: Page) => list(page).locator('[data-list-expansion]')
const share = (page: Page, name: string, dimension: string) => (
  row(page, name).locator(`[data-quota-share="${dimension}"]`).filter({ visible: true })
)
const state = (page: Page, name: string) => row(page, name).locator('[data-quota-state]')
const field = (page: Page, label: string) => detail(page).getByRole('textbox', { exact: true, name: label })
const members = (page: Page) => list(page).locator('[data-quota-subject] [data-list-title]')
const headers = (page: Page) => list(page).getByRole('columnheader').filter({ visible: true })

/** Where an element begins, from the start of the page. */
const startOf = (locator: Locator) => locator.evaluate((element) => element.getBoundingClientRect().left)

test('the quotas are a list: the limit for everyone first, then a person per row with each share and the state', async ({ page }) => {
  await expect(headers(page)).toHaveText(['Mitglied', 'Recherchen', 'LLM-Tokens', 'Embedding-Tokens', 'Speicher', 'Status'])
  await expect(list(page).locator('[data-list-row]')).toHaveCount(4)
  const standard = list(page).locator('[data-list-row]').first()
  await expect(standard.locator('[data-list-title]')).toHaveText('Standard für alle')
  await expect(standard.locator('[data-quota-standard-value]')).toHaveText(['200', '5M', '2M', '2 GB'])
  await expect(members(page)).toHaveText(['Ines Adesina', 'Olga Owner', 'Tomas Berg'])
  await expect(share(page, 'Ines Adesina', 'runs')).toHaveText('320 / 400')
  await expect(share(page, 'Tomas Berg', 'stored_bytes')).toHaveText('400.5 MB / 2 GB')
  await expect(state(page, 'Ines Adesina')).toHaveText('Eigene Grenze')
  await expect(state(page, 'Olga Owner')).toHaveText('Standard')
  await expect(state(page, 'Tomas Berg')).toHaveText('Ausgeschöpft')
  await expect(state(page, 'Tomas Berg')).toHaveAttribute('data-state-tone', 'attention')
  // The share is drawn too: full and red where the limit is reached.
  const line = share(page, 'Tomas Berg', 'runs').locator('.inqtrix-meter')
  await expect(line).toHaveAttribute('data-tone', 'critical')
  expect(await line.evaluate((element) => {
    const drawn = getComputedStyle(element, '::before')
    return { color: drawn.backgroundColor !== getComputedStyle(element).backgroundColor, full: Math.round(parseFloat(drawn.width)) === Math.round(element.getBoundingClientRect().width) }
  })).toEqual({ color: true, full: true })
  // Closed, a row holds nothing to mis-type into.
  await expect(list(page).getByRole('textbox')).toHaveCount(0)
  await expect(detail(page)).toHaveCount(0)
  await expect(adminWindow(page).locator('[data-quota-summary]')).toHaveText('3 Mitglieder · Verbrauch im November 2026, neu ab 1. Dezember')
  await expect(adminWindow(page).locator('table')).toHaveCount(0)
})

test('a row opens in place: the field of each limit stands under the column of its value, and the row is not said again', async ({ page }) => {
  await nameOf(page, 'Ines Adesina').click()
  await expect(nameOf(page, 'Ines Adesina')).toHaveAttribute('aria-expanded', 'true')
  await expect(detail(page)).toHaveCount(1)
  await expect(detail(page).getByRole('textbox')).toHaveCount(4)
  await expect(field(page, 'Eigene Grenze Recherchen: Ines Adesina')).toHaveValue('400')
  await expect(field(page, 'Eigene Grenze Speicher (GB): Ines Adesina')).toHaveValue('3')
  await expect(detail(page).locator('[data-quota-unit]')).toHaveText('GB')

  // Each field begins where the column of its value begins.
  const columns = await Promise.all([1, 2, 3, 4].map((index) => startOf(headers(page).nth(index))))
  const fields = await Promise.all([0, 1, 2, 3].map((index) => startOf(detail(page).locator('[data-quota-value]').nth(index))))
  fields.forEach((start, index) => expect(Math.abs(start - columns[index]), `field ${index}`).toBeLessThan(0.5))
  // What the fields are stands under the name, where the name begins.
  const lead = detail(page).locator('[data-quota-lead]')
  await expect(lead).toHaveText('Eigene Grenze')
  const leadText = await lead.evaluate((element) => {
    const range = document.createRange()
    range.selectNodeContents(element)
    return range.getBoundingClientRect().left
  })
  expect(Math.abs(leadText - await startOf(row(page, 'Ines Adesina').locator('[data-list-title]')))).toBeLessThan(0.5)
  // With that said once, an empty field stays empty.
  const placeholderInk = (label: string) => field(page, label).evaluate((element) => getComputedStyle(element, '::placeholder').color)
  expect(await placeholderInk('Eigene Grenze LLM-Tokens: Ines Adesina')).toBe('rgba(0, 0, 0, 0)')
  // The row says each value and its share; the open part does not repeat them.
  await expect(detail(page).locator('[data-quota-value-head]').filter({ visible: true })).toHaveCount(0)
  await expect(detail(page).locator('[data-quota-share]').filter({ visible: true })).toHaveCount(0)
  await expect(detail(page).locator('[data-quota-hint]').first()).toHaveText('Standard 200höchstens 500')
  // The row and what it shows read as one block.
  await expect.poll(() => row(page, 'Ines Adesina').evaluate((element) => (
    getComputedStyle(element).backgroundColor === getComputedStyle(element.nextElementSibling!).backgroundColor
  ))).toBe(true)

  // One row is open at a time, and its name closes it again.
  await nameOf(page, 'Olga Owner').click()
  await expect(detail(page)).toHaveCount(1)
  await expect(nameOf(page, 'Ines Adesina')).toHaveAttribute('aria-expanded', 'false')
  await expect(field(page, 'Eigene Grenze Recherchen: Olga Owner')).toHaveValue('')
  await nameOf(page, 'Olga Owner').click()
  await expect(detail(page)).toHaveCount(0)
})

test('a limit of one\'s own is set in its field and dropped with its cross', async ({ page }) => {
  await nameOf(page, 'Olga Owner').click()
  const runs = field(page, 'Eigene Grenze Recherchen: Olga Owner')
  await expect(detail(page).getByRole('button', { name: /entfernen$/ })).toHaveCount(0)
  await runs.fill('150')
  await runs.press('Enter')
  await expect(share(page, 'Olga Owner', 'runs')).toHaveText('142 / 150')
  await expect(share(page, 'Olga Owner', 'runs').locator('.inqtrix-meter')).toHaveAttribute('data-tone', 'critical')
  await expect(state(page, 'Olga Owner')).toHaveText('Eigene Grenze')
  await expect(runs).toHaveValue('150')

  // What is no number brings back what stood there and changes nothing.
  await runs.fill('viel')
  await runs.press('Enter')
  await expect(runs).toHaveValue('150')
  await expect(share(page, 'Olga Owner', 'runs')).toHaveText('142 / 150')

  // 0 means unlimited; the installation still lets nobody have more than 500.
  await runs.fill('0')
  await runs.press('Enter')
  await expect(share(page, 'Olga Owner', 'runs')).toHaveText('142 / 500')

  // A number its short form would round stays in digits, and leaving the
  // field untouched leaves the limit as it is.
  const tokens = field(page, 'Eigene Grenze LLM-Tokens: Olga Owner')
  await tokens.fill('4234567')
  await tokens.press('Enter')
  await expect(tokens).toHaveValue('4234567')
  await expect(share(page, 'Olga Owner', 'llm_tokens')).toHaveText('3.1M / 4.23M')
  await tokens.focus()
  await runs.focus()
  await expect(tokens).toHaveValue('4234567')
  await tokens.fill('3m')
  await tokens.press('Enter')
  await expect(tokens).toHaveValue('3M')
  await expect(share(page, 'Olga Owner', 'llm_tokens')).toHaveText('3.1M / 3M')
  await expect(state(page, 'Olga Owner')).toHaveText('Ausgeschöpft')

  // The cross of a field drops its limit; an emptied field does the same.
  await detail(page).getByRole('button', { name: 'Eigene Grenze LLM-Tokens: Olga Owner entfernen' }).click()
  await expect(share(page, 'Olga Owner', 'llm_tokens')).toHaveText('3.1M / 5M')
  await runs.fill('')
  await runs.press('Enter')
  await expect(share(page, 'Olga Owner', 'runs')).toHaveText('142 / 200')
  await expect(state(page, 'Olga Owner')).toHaveText('Standard')
  await expect(detail(page).getByRole('button', { name: /entfernen$/ })).toHaveCount(0)
})

test('the limit for everyone opens the same way and reaches everyone without a limit of their own', async ({ page }) => {
  const standard = list(page).locator('[data-quota-standard]')
  await standard.locator('[data-list-name]').click()
  await expect(detail(page).getByRole('textbox')).toHaveCount(4)
  await expect(detail(page).locator('[data-quota-lead]')).toHaveText('Grenze für alle')
  await expect(detail(page).locator('[data-quota-hint]').first()).toHaveText('Vorgabe 200höchstens 500')
  await expect(detail(page).locator('[data-quota-note]')).toContainText('0 heißt unbegrenzt')
  const runs = field(page, 'Standard für alle: Recherchen')
  await expect(runs).toHaveValue('')

  await runs.fill('300')
  await runs.press('Enter')
  await expect(standard.locator('[data-quota-standard-value="runs"]')).toHaveText('300')
  await expect(share(page, 'Olga Owner', 'runs')).toHaveText('142 / 300')
  // Tomas had used all 200; with 300 for everyone he has room again.
  await expect(share(page, 'Tomas Berg', 'runs')).toHaveText('200 / 300')
  await expect(state(page, 'Tomas Berg')).toHaveText('Standard')
  // Ines keeps her own limit.
  await expect(share(page, 'Ines Adesina', 'runs')).toHaveText('320 / 400')

  // More than the installation allows is capped where it holds.
  await runs.fill('900')
  await runs.press('Enter')
  await expect(runs).toHaveValue('900')
  await expect(standard.locator('[data-quota-standard-value="runs"]')).toHaveText('500')
  await expect(share(page, 'Olga Owner', 'runs')).toHaveText('142 / 500')

  await detail(page).getByRole('button', { name: 'Standard für alle: Recherchen entfernen' }).click()
  await expect(standard.locator('[data-quota-standard-value="runs"]')).toHaveText('200')
  await expect(state(page, 'Tomas Berg')).toHaveText('Ausgeschöpft')
})

test('the usage of the month starts again only after asking', async ({ page }) => {
  await nameOf(page, 'Tomas Berg').click()
  const reset = detail(page).getByRole('button', { name: 'Verbrauch zurücksetzen' })
  await reset.click()
  const question = page.getByRole('dialog', { name: 'Verbrauch von Tomas Berg zurücksetzen?' })
  await expect(question).toContainText('Der belegte Speicher bleibt.')
  await question.getByRole('button', { exact: true, name: 'Abbrechen' }).click()
  await expect(question).toHaveCount(0)
  await expect(share(page, 'Tomas Berg', 'runs')).toHaveText('200 / 200')

  await reset.click()
  await question.locator('[data-quota-reset-confirm]').click()
  await expect(question).toHaveCount(0)
  await expect(share(page, 'Tomas Berg', 'runs')).toHaveText('0 / 200')
  await expect(share(page, 'Tomas Berg', 'llm_tokens')).toHaveText('0 / 5M')
  await expect(share(page, 'Tomas Berg', 'embedding_tokens')).toHaveText('0 / 2M')
  // What is stored stays stored.
  await expect(share(page, 'Tomas Berg', 'stored_bytes')).toHaveText('400.5 MB / 2 GB')
  await expect(state(page, 'Tomas Berg')).toHaveText('Standard')
  // Nobody else starts again.
  await expect(share(page, 'Olga Owner', 'runs')).toHaveText('142 / 200')
})

test('the own limits of a person are dropped in one go', async ({ page }) => {
  await nameOf(page, 'Ines Adesina').click()
  await expect(detail(page).getByRole('button', { name: /entfernen$/ })).toHaveCount(2)
  await detail(page).getByRole('button', { name: 'Auf Standard zurücksetzen' }).click()
  await expect(share(page, 'Ines Adesina', 'runs')).toHaveText('320 / 200')
  await expect(share(page, 'Ines Adesina', 'stored_bytes')).toHaveText('1.3 GB / 2 GB')
  // With the limit for everyone she is over it.
  await expect(state(page, 'Ines Adesina')).toHaveText('Ausgeschöpft')
  await expect(detail(page).getByRole('button', { name: 'Auf Standard zurücksetzen' })).toHaveCount(0)
  await expect(detail(page).getByRole('button', { name: /entfernen$/ })).toHaveCount(0)
  await expect(field(page, 'Eigene Grenze Recherchen: Ines Adesina')).toHaveValue('')
})

test('a limit is set for somebody who is not in the list yet', async ({ page }) => {
  const open = adminWindow(page).getByRole('button', { name: 'Eigene Grenze setzen' })
  await open.click()
  const dialog = page.getByRole('dialog', { name: 'Eigene Grenze für eine Person' })
  const search = dialog.getByRole('searchbox', { name: 'Person suchen' })
  await expect(search).toBeFocused()
  const confirm = dialog.locator('[data-quota-add-confirm]')
  await expect(confirm).toBeDisabled()

  // Who is in the list already is not offered again.
  await search.fill('ines')
  await expect(dialog.locator('[data-quota-add-empty]')).toHaveText('Niemand gefunden, der nicht schon in der Liste steht.')
  // One letter does not search yet.
  await search.fill('m')
  await page.waitForTimeout(600)
  await expect(dialog.locator('[data-quota-add-matches]')).toHaveCount(0)
  await expect(dialog.locator('[data-quota-add-empty]')).toHaveCount(0)

  await search.fill('ma')
  await expect(dialog.locator('[data-candidate] [data-list-title]')).toHaveText(['Mara Lindqvist'])
  // Arrow down leads from the field to the match.
  await search.press('ArrowDown')
  await expect(dialog.getByRole('button', { name: 'Mara Lindqvist wählen' })).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(dialog.locator('[data-quota-add-person]')).toContainText('Mara Lindqvist')
  const limit = dialog.getByRole('textbox', { name: 'Grenze' })
  await expect(limit).toBeFocused()
  await expect(confirm).toBeDisabled()

  await dialog.getByRole('combobox', { name: 'Wofür' }).click()
  await page.getByRole('option', { name: 'LLM-Tokens' }).click()
  await limit.fill('1m')
  await expect(confirm).toBeEnabled()
  await confirm.click()
  await expect(dialog).toHaveCount(0)

  // She stands in the list now, with the limit and her row open.
  await expect(members(page)).toHaveText(['Ines Adesina', 'Mara Lindqvist', 'Olga Owner', 'Tomas Berg'])
  await expect(share(page, 'Mara Lindqvist', 'llm_tokens')).toHaveText('0 / 1M')
  await expect(share(page, 'Mara Lindqvist', 'runs')).toHaveText('0 / 200')
  await expect(state(page, 'Mara Lindqvist')).toHaveText('Eigene Grenze')
  await expect(nameOf(page, 'Mara Lindqvist')).toHaveAttribute('aria-expanded', 'true')
  await expect(field(page, 'Eigene Grenze LLM-Tokens: Mara Lindqvist')).toHaveValue('1M')
  await expect(adminWindow(page).locator('[data-quota-summary]')).toContainText('4 Mitglieder')

  // Another person can be chosen before the limit is set, and the dialog
  // gives the keyboard back to its button when it closes.
  await open.click()
  await search.fill('pa')
  await expect(dialog.locator('[data-quota-add-empty]')).toBeVisible()
  await page.keyboard.press('Escape')
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(open).toBeFocused()
})

test('the list filters by who and sorts by who has used the most', async ({ page }) => {
  const filter = adminWindow(page).getByRole('searchbox', { name: 'Mitglieder filtern' })
  await filter.fill('tom')
  await expect(members(page)).toHaveText(['Tomas Berg'])
  // The limit for everyone stays: every row reads against it.
  await expect(list(page).locator('[data-list-row]').first().locator('[data-list-title]')).toHaveText('Standard für alle')
  await expect(adminWindow(page).locator('[data-quota-summary]')).toContainText('1 Mitglied ·')

  await filter.fill('niemand')
  await expect(members(page)).toHaveCount(0)
  await expect(adminWindow(page).locator('[data-admin-quotas-empty]')).toHaveText('Kein Mitglied passt zum Filter.')
  await expect(list(page).locator('[data-list-row]')).toHaveCount(1)
  await filter.fill('')

  const sort = adminWindow(page).getByRole('combobox', { name: 'Sortieren nach' })
  await expect(sort).toHaveText('Name')
  await sort.click()
  await page.getByRole('option', { name: 'Verbrauch: Recherchen' }).click()
  await expect(members(page)).toHaveText(['Ines Adesina', 'Tomas Berg', 'Olga Owner'])
  await sort.click()
  await page.getByRole('option', { name: 'Verbrauch: Speicher' }).click()
  await expect(members(page)).toHaveText(['Ines Adesina', 'Olga Owner', 'Tomas Berg'])
  await expect(list(page).locator('[data-list-row]').first().locator('[data-list-title]')).toHaveText('Standard für alle')
})

test('where a row has room for one value, it names the one closest to its limit, and the open row says the rest', async ({ page }) => {
  await page.setViewportSize({ height: 768, width: 1024 })
  await expect(headers(page)).toHaveText(['Mitglied', 'Knappster Wert', 'Status'])
  await expect(share(page, 'Ines Adesina', 'llm_tokens')).toHaveText('LLM-Tokens 4.6M / 5M')
  await expect(share(page, 'Tomas Berg', 'runs')).toHaveText('Recherchen 200 / 200')
  await expect(row(page, 'Ines Adesina').locator('[data-quota-share]').filter({ visible: true })).toHaveCount(1)

  await nameOf(page, 'Ines Adesina').click()
  // Each value stands with its name and its share, two side by side.
  const values = detail(page).locator('[data-quota-value]')
  await expect(values.locator('[data-quota-value-head]').filter({ visible: true })).toHaveCount(4)
  await expect(values.first().locator('[data-quota-value-head]')).toHaveText('Recherchen320 / 400')
  await expect(detail(page).locator('[data-quota-lead]')).toBeHidden()
  // Without the lead an empty field says itself what it is.
  const empty = field(page, 'Eigene Grenze LLM-Tokens: Ines Adesina')
  await expect(empty).toHaveAttribute('placeholder', 'Eigene Grenze')
  expect(await empty.evaluate((element) => getComputedStyle(element, '::placeholder').color)).not.toBe('rgba(0, 0, 0, 0)')
  const boxes = await values.evaluateAll((elements) => elements.map((element) => {
    const box = element.getBoundingClientRect()
    return { left: Math.round(box.left), top: Math.round(box.top) }
  }))
  expect(boxes[0].top).toBe(boxes[1].top)
  expect(boxes[2].top).toBe(boxes[3].top)
  expect(boxes[0].left).toBe(boxes[2].left)
  expect(boxes[1].left).toBeGreaterThan(boxes[0].left)
  expect(boxes[2].top).toBeGreaterThan(boxes[0].top)
  // They begin where the name begins.
  expect(Math.abs(boxes[0].left - Math.round(await startOf(row(page, 'Ines Adesina').locator('[data-list-title]'))))).toBeLessThanOrEqual(1)
  // What holds without a limit and what caps it stand in one line.
  const hint = await detail(page).locator('[data-quota-hint]').first().evaluate((element) => ({
    lines: new Set([...element.children].map((part) => Math.round(part.getBoundingClientRect().top))).size,
    separated: getComputedStyle(element.children[1], '::before').content,
  }))
  expect(hint).toEqual({ lines: 1, separated: '" · "' })
})

test('on a phone a row says who and in which state, and the open row everything else, one below the other', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(headers(page)).toHaveText(['Mitglied', 'Status'])
  expect(await list(page).evaluate((element) => getComputedStyle(element).getPropertyValue('--list-columns'))).toBe('minmax(0, 1fr) auto')
  await expect(row(page, 'Ines Adesina').locator('[data-quota-share]').filter({ visible: true })).toHaveCount(0)
  await expect(state(page, 'Tomas Berg')).toHaveText('Ausgeschöpft')
  // The filter has the width of the place, the sorting stands below it.
  const tools = await adminWindow(page).locator('[data-quota-members]').evaluate((element) => {
    const filter = element.querySelector('[data-search-field]')!.getBoundingClientRect()
    const sort = element.querySelector('[role="combobox"]')!.getBoundingClientRect()
    const place = element.getBoundingClientRect()
    return { below: sort.top >= filter.bottom, filter: Math.round(filter.width), place: Math.round(place.width), sort: Math.round(sort.width) }
  })
  expect(tools.below).toBe(true)
  expect(tools.filter).toBe(tools.place)
  expect(tools.sort).toBe(tools.place)

  await nameOf(page, 'Ines Adesina').click()
  const values = detail(page).locator('[data-quota-value]')
  await expect(values.locator('[data-quota-value-head]').filter({ visible: true })).toHaveCount(4)
  const boxes = await values.evaluateAll((elements) => elements.map((element) => {
    const box = element.getBoundingClientRect()
    return { left: Math.round(box.left), right: Math.round(box.right), top: Math.round(box.top) }
  }))
  expect(new Set(boxes.map((box) => box.left)).size).toBe(1)
  expect(boxes.map((box) => box.top)).toEqual([...boxes.map((box) => box.top)].sort((a, b) => a - b))
  // Nothing reaches past the place.
  const within = await detail(page).evaluate((element) => {
    const edge = element.closest('[data-list]')!.getBoundingClientRect().right
    return [...element.querySelectorAll('input, button, [data-quota-hint]')].every((part) => part.getBoundingClientRect().right <= edge + 0.5)
  })
  expect(within).toBe(true)
  await field(page, 'Eigene Grenze LLM-Tokens: Ines Adesina').fill('6m')
  await field(page, 'Eigene Grenze LLM-Tokens: Ines Adesina').press('Enter')
  await expect(values.nth(1).locator('[data-quota-value-head]')).toHaveText('LLM-Tokens4.6M / 6M')
})
