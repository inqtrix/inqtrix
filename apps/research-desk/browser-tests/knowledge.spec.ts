import { expect, test, type Locator, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: does the knowledge of the resources show what the agent can
// find as a gallery of cards? One card per index with a sentence on what is
// in it and its state as a dot and a word; the search narrows the cards; a
// build shows on its card how far it has come; and the last card creates an
// index. And does a card open its index in a sheet beside the cards that
// says what the state means, lists the files with how each stands, says how
// the index is built, and offers the one thing to do next?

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
  await page.setViewportSize({ height: 900, width: 1440 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Ressourcen')
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  await expect(cards(page).first()).toBeVisible()
  await page.mouse.move(2, 2)
})

const resources = (page: Page) => page.locator('[data-resources]')
const cards = (page: Page) => resources(page).locator('[data-knowledge-card]')
const card = (page: Page, title: string) => cards(page).filter({ has: page.locator('[data-card-title]', { hasText: title }) })
const fresh = (page: Page) => resources(page).locator('[data-knowledge-new]')
const path = (page: Page) => resources(page).locator('[data-knowledge-path]')
const search = (page: Page) => resources(page).getByRole('searchbox', { name: 'Wissen durchsuchen' })
const stateOf = (target: Locator) => target.locator('[data-index-state]')
const sheet = (page: Page) => page.locator('[data-sheet="index"]')
const title = (page: Page) => sheet(page).getByRole('heading', { level: 2 })
const files = (page: Page) => sheet(page).locator('[data-index-file]')
/** The choice of files to add, the collections it shows and the files on offer. */
const adding = (page: Page) => sheet(page).locator('[data-index-adding]')
const sets = (page: Page) => adding(page).locator('[data-choice-kind="collection"]')
const offered = (page: Page) => adding(page).locator('[data-choice-file]')
/** The sheet in which an index is created: its body, its steps and the button that leads on. */
const creating = (page: Page) => sheet(page).locator('[data-index-create]')
const steps = (page: Page) => sheet(page).locator('[data-create-steps]')
const next = (page: Page) => sheet(page).locator('[data-create-next]')

/** Waits until what glides in or out has come to rest: a sheet making room
 * changes the form of the page beside it, a closing menu leaves the page. */
async function atRest(page: Page) {
  await page.evaluate(() => Promise.all(
    document.getAnimations().map((animation) => animation.finished.catch(() => undefined)),
  ))
  await expect(page.getByRole('menu')).toHaveCount(0)
}

/** The colour of a state's dot, and the named colour it should be. */
function dot(state: Locator, named: string) {
  return state.evaluate((element, value) => {
    const probe = document.body.appendChild(document.createElement('span'))
    probe.style.backgroundColor = `var(${value})`
    const wanted = getComputedStyle(probe).backgroundColor
    probe.remove()
    const drawn = getComputedStyle(element, '::before')
    return { right: drawn.backgroundColor === wanted, size: `${drawn.width} ${drawn.height}` }
  }, named)
}

test('the knowledge is a gallery: a card per index says what is in it and how it stands', async ({ page }) => {
  await expect(resources(page).locator('[data-knowledge-intro]')).toContainText('Was der Agent in deinen Dateien finden kann.')
  await expect(resources(page).getByRole('img', { name: 'Kontingent für Einbettungen' })).toHaveText('900k von 2M Token')
  await expect(cards(page).locator('[data-card-title]')).toHaveText(['EU-Recht', 'Anbieter-Wissen'])
  // The cards are the whole page: no list stands beside them.
  await expect(resources(page).locator('[data-knowledge-list]')).toHaveCount(0)

  // One sentence: how many files, and from which collections.
  const law = card(page, 'EU-Recht')
  await expect(law.locator('[data-index-files]')).toHaveText('51 Dateien aus „Rechtliche Grundlagen“ und „Eigene Dokumente“')
  await expect(card(page, 'Anbieter-Wissen').locator('[data-index-files]')).toHaveText('3 Dateien aus „Anbieter & Markt“ und „Rechtliche Grundlagen“')

  // The state is a dot and a word: yellow where a file waits, green where
  // the index holds all of them.
  await expect(stateOf(law)).toHaveText('1 neue Datei fehlt')
  await expect(stateOf(law)).toHaveAttribute('data-index-state', 'missing')
  expect(await dot(stateOf(law), '--warning')).toEqual({ right: true, size: '6px 6px' })
  const vendors = card(page, 'Anbieter-Wissen')
  await expect(stateOf(vendors)).toHaveText('Aktuell')
  expect(await dot(stateOf(vendors), '--success')).toEqual({ right: true, size: '6px 6px' })

  // The last card creates an index; it stands in the same row, as high.
  await expect(fresh(page)).toHaveText('Index erstellen')
  const heights = await resources(page).locator('[data-knowledge-cards] > *').evaluateAll((all) => all.map((one) => Math.round(one.getBoundingClientRect().height)))
  expect(new Set(heights).size).toBe(1)
})

test('a card opens its index in a sheet beside the cards, and another card takes the sheet over', async ({ page }) => {
  await card(page, 'EU-Recht').click()
  await expect(sheet(page)).toBeVisible()
  await expect(title(page)).toHaveText('EU-Recht')
  // The cards stay where they are, and the open one is marked.
  await expect(resources(page).locator('[data-knowledge]')).toHaveAttribute('data-knowledge', 'cards')
  await expect(cards(page)).toHaveCount(2)
  await expect(path(page)).toHaveCount(0)
  await expect(cards(page).locator('xpath=self::*[@aria-current="true"]').locator('[data-card-title]')).toHaveText(['EU-Recht'])

  // The sheet is as wide as the sheet of a file and lies at the window's end.
  await atRest(page)
  const box = (await sheet(page).boundingBox())!
  expect(Math.round(box.width)).toBe(544)
  expect(Math.round(box.x + box.width)).toBe(1440)

  await card(page, 'Anbieter-Wissen').click()
  await expect(title(page)).toHaveText('Anbieter-Wissen')
  await expect(cards(page).locator('xpath=self::*[@aria-current="true"]').locator('[data-card-title]')).toHaveText(['Anbieter-Wissen'])

  // The cross closes it; no card is marked, and the switch of the page
  // still says where a person is.
  await sheet(page).locator('[data-sheet-close]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(cards(page).locator('xpath=self::*[@aria-current="true"]')).toHaveCount(0)
  await expect(cards(page)).toHaveCount(2)
  await expect(resources(page).getByRole('radio', { name: 'Wissen' })).toBeChecked()
  // Escape closes it as well.
  await card(page, 'EU-Recht').click()
  await expect(sheet(page)).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
})

test('the sheet says what the state means, and its foot carries the state and the one thing to do', async ({ page }) => {
  await card(page, 'EU-Recht').click()
  await expect(sheet(page).locator('[data-index-says]')).toHaveText('1 neue Datei ist noch nicht aufgenommen. Der Agent findet sie erst danach.')
  // The state stands once, in the foot, as on the card.
  const state = sheet(page).locator('[data-index-status]')
  await expect(state).toHaveCount(1)
  await expect(state).toHaveText('1 neue Datei fehlt')
  expect(await state.evaluate((element) => element.closest('footer') !== null)).toBe(true)
  expect(await dot(state, '--warning')).toEqual({ right: true, size: '6px 6px' })
  const main = sheet(page).locator('[data-index-main]')
  const fill = (button: Locator) => button.evaluate((element) => getComputedStyle(element).backgroundColor)
  await expect(main).toHaveText('1 Datei aufnehmen')
  // What is to be done next is the one filled button of the sheet.
  const add = sheet(page).getByRole('button', { name: 'Dateien hinzufügen' })
  await expect(add).toBeEnabled()
  const due = await fill(main)
  expect(due).not.toBe(await fill(add))

  // An index that is up to date says nothing above its files.
  await card(page, 'Anbieter-Wissen').click()
  await expect(title(page)).toHaveText('Anbieter-Wissen')
  await expect(sheet(page).locator('[data-index-part="status"]')).toHaveCount(0)
  await expect(state).toHaveText('Aktuell')
  expect((await dot(state, '--success')).right).toBe(true)
  // Nothing is to be done: the button says what a press does, and it is as
  // quiet as the other buttons of the sheet.
  await expect(main).toHaveText('Neu aufbauen')
  expect(await fill(main)).toBe(await fill(add))
  expect(await fill(main)).not.toBe(due)

  // How it is built, and its last builds with how each ended.
  await expect(sheet(page).locator('[data-index-part] h3')).toHaveText(['Enthält · 3', 'Verfahren', 'Verlauf'])
  await expect(sheet(page).locator('[data-index-model]')).toHaveText('text-embedding-3-small')
  await expect(sheet(page).locator('[data-fact="dimensions"]')).toHaveText('1.536')
  await expect(sheet(page).locator('[data-fact="sections"]')).toContainText(/^etwa 309/)
  await expect(sheet(page).locator('[data-fact="built"]')).toHaveText('Vorführung ohne Server')
  const results = sheet(page).locator('[data-history-result]')
  await expect(results).toHaveText(['Aufgebaut', 'Abgebrochen', 'Gescheitert'])
  expect((await dot(results.nth(0), '--success')).right).toBe(true)
  expect((await dot(results.nth(1), '--muted-foreground')).right).toBe(true)
  expect((await dot(results.nth(2), '--warning')).right).toBe(true)
})

test('the sheet lists first what is not taken in, shows the beginning of a long list and all of it on demand', async ({ page }) => {
  await card(page, 'EU-Recht').click()
  await expect(sheet(page).locator('[data-index-part="files"] h3')).toHaveText('Enthält · 51')
  await expect(files(page)).toHaveCount(8)
  // The file that waits stands first, grey; those taken in follow, green.
  await expect(files(page).first().locator('[data-list-title]')).toHaveText('Rechtsgutachten-Entwurf.docx')
  await expect(files(page).first().locator('[data-list-detail]')).toHaveCount(0)
  const waiting = files(page).first().locator('[data-member-state]')
  await expect(waiting).toHaveText('Vorgemerkt')
  expect((await dot(waiting, '--muted-foreground')).right).toBe(true)
  const taken = files(page).nth(1).locator('[data-member-state]')
  await expect(taken).toHaveText('Aufgenommen')
  expect((await dot(taken, '--success')).right).toBe(true)

  const all = sheet(page).locator('[data-index-all]')
  await expect(all).toHaveText('Alle 51 zeigen')
  await all.click()
  await expect(files(page)).toHaveCount(51)
  await expect(all).toHaveText('Weniger zeigen')
  await expect(all).toHaveAttribute('aria-expanded', 'true')
  await all.click()
  await expect(files(page)).toHaveCount(8)
  await all.click()
  await expect(files(page)).toHaveCount(51)

  // A short index shows whole, without a search and without a way to more.
  await card(page, 'Anbieter-Wissen').click()
  await expect(files(page)).toHaveCount(3)
  await expect(sheet(page).getByRole('searchbox')).toHaveCount(0)
  await expect(all).toHaveCount(0)

  // A sheet starts afresh with every index: the long list shows its
  // beginning again, not all that it showed when it was left.
  await card(page, 'EU-Recht').click()
  await expect(files(page)).toHaveCount(8)
  await expect(all).toHaveText('Alle 51 zeigen')
})

test('a file of the index opens in place with what there is to know and to do about it', async ({ page }) => {
  await card(page, 'EU-Recht').click()
  const detail = sheet(page).locator('[data-index-file-detail]')
  await expect(detail).toHaveCount(0)
  const first = files(page).first().locator('[data-list-name]')
  await first.click()
  await expect(first).toHaveAttribute('aria-expanded', 'true')
  await expect(detail).toHaveCount(1)
  await expect(detail).toContainText('SammlungEigene Dokumente')
  await expect(detail).toContainText('Größe313 KB')
  await expect(detail.locator('[data-member-meaning]')).toHaveText('Noch nicht aufgenommen. Der Agent findet die Datei erst danach.')
  // The demonstration takes files in only with the whole index.
  await expect(detail.locator('[data-member-index]')).toHaveCount(0)

  // Another row takes the place over; a file taken in names its sections.
  await files(page).nth(1).locator('[data-list-name]').click()
  await expect(detail).toHaveCount(1)
  await expect(first).toHaveAttribute('aria-expanded', 'false')
  await expect(detail).toContainText(/Abschnitteetwa \d+/)
  await expect(detail.locator('[data-member-meaning]')).toHaveCount(0)

  // Taken out of the index, the file is gone from the list, the count and the card.
  await detail.locator('[data-member-remove]').click()
  await expect(sheet(page).locator('[data-index-part="files"] h3')).toHaveText('Enthält · 50')
  await expect(detail).toHaveCount(0)
  await expect(sheet(page).getByText('EU-AI-Act-Volltext.pdf')).toHaveCount(0)
  await expect(card(page, 'EU-Recht').locator('[data-index-files]')).toContainText('50 Dateien')
})

test('the menu of the sheet renames the index and deletes it only after a question', async ({ page }) => {
  await card(page, 'Anbieter-Wissen').click()
  const more = sheet(page).locator('[data-index-more]')
  await expect(more).toHaveAttribute('aria-label', 'Mehr zum Index „Anbieter-Wissen“')
  await more.click()
  await expect(page.getByRole('menuitem')).toHaveText(['Umbenennen', 'Index löschen'])
  await page.getByRole('menuitem', { name: 'Umbenennen' }).click()
  const rename = page.getByRole('dialog', { name: 'Index umbenennen' })
  const field = rename.getByRole('textbox', { name: 'Name' })
  await expect(field).toBeFocused()
  await expect(field).toHaveValue('Anbieter-Wissen')
  await field.fill('Anbieter 2026')
  await page.keyboard.press('Enter')
  await expect(rename).toHaveCount(0)
  await expect(title(page)).toHaveText('Anbieter 2026')
  await expect(card(page, 'Anbieter 2026')).toHaveCount(1)
  await expect(more).toBeFocused()

  await more.click()
  await page.getByRole('menuitem', { name: 'Index löschen' }).click()
  const ask = page.getByRole('dialog', { name: 'Index „Anbieter 2026“ löschen?' })
  await expect(ask).toContainText('Die Dateien bleiben in ihren Sammlungen.')
  // The answer comes once the menu has left: while it fades it still hands
  // the focus to its button by itself, whatever the question does.
  await atRest(page)
  await ask.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(ask).toHaveCount(0)
  await expect(sheet(page)).toBeVisible()
  // The question gives the focus back to where it was asked from.
  await expect(more).toBeFocused()

  // The menu that asked has left the page before it is opened again.
  await atRest(page)
  await more.click()
  await page.getByRole('menuitem', { name: 'Index löschen' }).click()
  await ask.locator('[data-index-delete-confirm]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(cards(page).locator('[data-card-title]')).toHaveText(['EU-Recht'])
})

test('the search narrows the cards and leaves an open sheet alone; a long index has a search of its own', async ({ page }) => {
  await search(page).fill('anb')
  await expect(cards(page).locator('[data-card-title]')).toHaveText(['Anbieter-Wissen'])
  // While a search narrows the cards, the card for a new index steps aside.
  await expect(fresh(page)).toHaveCount(0)

  await search(page).fill('zzz')
  await expect(cards(page)).toHaveCount(0)
  await expect(resources(page).locator('[data-knowledge-none]')).toContainText('Kein Index gefunden')

  // The search of the page narrows the cards, not the files of the index.
  await search(page).fill('recht')
  await card(page, 'EU-Recht').click()
  await expect(search(page)).toHaveValue('recht')
  await expect(cards(page)).toHaveCount(1)
  await expect(files(page)).toHaveCount(8)

  // The search of the index looks through all its files, also those the
  // list has not shown yet.
  const within = sheet(page).getByRole('searchbox', { name: 'In diesem Index suchen' })
  await within.fill('transparenz')
  await expect(files(page).locator('[data-list-title]')).toHaveText(['AI-Act-Transparenzpflichten.pdf'])
  await expect(sheet(page).locator('[data-index-all]')).toHaveCount(0)
  await within.fill('zzz')
  await expect(files(page)).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-files-none]')).toHaveText('Keine Datei passt zu dieser Suche.')
  await within.fill('')
  await expect(files(page)).toHaveCount(8)

  // Closing the sheet leaves the page's search as it was.
  await sheet(page).locator('[data-sheet-close]').click()
  await expect(search(page)).toHaveValue('recht')
  await expect(cards(page)).toHaveCount(1)
})

test('"Dateien hinzufügen" shows the choice of files in the sheet, and what is chosen joins the index', async ({ page }) => {
  await card(page, 'EU-Recht').click()
  await sheet(page).locator('[data-index-add]').click()
  // The choice stands in the place of what the sheet says about the index,
  // under the same head.
  await expect(adding(page).locator('h3')).toHaveText('Dateien hinzufügen')
  await expect(sheet(page).locator('[data-index-part]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-status]')).toHaveCount(0)
  await expect(title(page)).toHaveText('EU-Recht')

  // On offer are the files the index does not hold: eight in two
  // collections, few enough to show at once.
  await expect(sets(page).locator('[data-list-title]')).toHaveText(['Anbieter & Markt', 'Eigene Dokumente'])
  await expect(sets(page).locator('[data-choice-count]')).toHaveText(['4 Dateien', '4 Dateien'])
  await expect(offered(page)).toHaveCount(8)
  // A file on offer is named by its name; its short name stands in its sheet.
  await expect(offered(page).locator('[data-list-detail]')).toHaveCount(0)
  await expect(adding(page).getByText('EU-AI-Act-Volltext.pdf')).toHaveCount(0)
  const confirm = sheet(page).locator('[data-index-add-confirm]')
  await expect(confirm).toHaveText('Hinzufügen')
  await expect(confirm).toBeDisabled()

  // A press on a row chooses its file; its collection and the foot follow.
  const notes = offered(page).filter({ hasText: 'Markt-Notizen.txt' })
  await notes.locator('[data-list-name]').click()
  await expect(notes.getByRole('checkbox')).toBeChecked()
  await expect(notes).toHaveAttribute('aria-selected', 'true')
  await expect(sets(page).first().locator('[data-choice-count]')).toHaveText('1 von 4')
  await expect(sets(page).first().getByRole('checkbox')).toHaveAttribute('aria-checked', 'mixed')
  await expect(confirm).toHaveText('1 Datei hinzufügen')
  // The check of a collection takes all its files, and lets go of them again.
  const own = sets(page).nth(1).getByRole('checkbox')
  await own.click()
  await expect(confirm).toHaveText('5 Dateien hinzufügen')
  await expect(sets(page).nth(1).locator('[data-choice-count]')).toHaveText('4 von 4')
  await expect(own).toBeChecked()
  await own.click()
  await expect(confirm).toHaveText('1 Datei hinzufügen')
  // The check of the head takes the whole choice.
  const all = adding(page).locator('.inqtrix-list-head').getByRole('checkbox')
  await expect(all).toHaveAttribute('aria-checked', 'mixed')
  await all.click()
  await expect(confirm).toHaveText('8 Dateien hinzufügen')
  await all.click()
  await expect(confirm).toBeDisabled()

  // Two files chosen and added: the sheet says about the index again and
  // takes them in at once, with the file that had waited; the card counts
  // them, and nothing is left waiting.
  await notes.getByRole('checkbox').click()
  await offered(page).filter({ hasText: 'Demo-1.docx' }).locator('[data-list-name]').click()
  await expect(confirm).toHaveText('2 Dateien hinzufügen')
  await confirm.click()
  await expect(adding(page)).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-part="files"] h3')).toHaveText('Enthält · 53')
  await expect(sheet(page).locator('[data-index-status]')).toHaveText('Wird aufgebaut')
  await expect(sheet(page).locator('[data-index-progress]')).toHaveText(/^[0-3] von 3$/)
  await expect(card(page, 'EU-Recht').locator('[data-index-files]')).toContainText('53 Dateien')
  await expect(sheet(page).locator('[data-index-status]')).toHaveText('Aktuell', { timeout: 10_000 })
  await expect(files(page).locator('[data-member-state="waiting"]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-main]')).toHaveText('Neu aufbauen')
  // What was added is not on offer a second time.
  await sheet(page).locator('[data-index-add]').click()
  await expect(offered(page)).toHaveCount(6)
  await expect(adding(page).getByText('Markt-Notizen.txt')).toHaveCount(0)
})

test('the choice finds a file by its name, says when it is in already, and "Abbrechen" adds nothing', async ({ page }) => {
  await card(page, 'EU-Recht').click()
  await sheet(page).locator('[data-index-add]').click()
  const find = adding(page).getByRole('searchbox', { name: 'Dateien suchen' })
  const confirm = sheet(page).locator('[data-index-add-confirm]')
  await find.fill('demo')
  await expect(offered(page).locator('[data-list-title]')).toHaveText(['Demo-1.docx', 'Demo-2.docx'])
  // The collection counts what the search shows, and its check covers that.
  await expect(sets(page).locator('[data-choice-count]')).toHaveText(['2 Dateien'])
  await sets(page).first().getByRole('checkbox').click()
  await expect(confirm).toHaveText('2 Dateien hinzufügen')

  // A file the index holds is not on offer; the choice says where it is.
  await find.fill('volltext')
  await expect(adding(page).locator('[data-choice-list]')).toHaveCount(0)
  await expect(adding(page).locator('[data-choice-none]')).toHaveText('1 Datei zu dieser Suche ist schon im Index.')
  await find.fill('zzz')
  await expect(adding(page).locator('[data-choice-none]')).toHaveText('Keine Datei passt zu dieser Suche.')
  // Where a search names files of both kinds, it shows the one and counts the other.
  await find.fill('.pdf')
  await expect(offered(page)).toHaveCount(2)
  await expect(adding(page).locator('[data-choice-taken]')).toHaveText(/^\d+ Dateien zu dieser Suche sind schon im Index\.$/)

  // What was chosen stays chosen through a search.
  await find.fill('')
  await expect(offered(page)).toHaveCount(8)
  await expect(adding(page).locator('[data-choice-taken]')).toHaveCount(0)
  await expect(confirm).toHaveText('2 Dateien hinzufügen')
  await expect(offered(page).filter({ hasText: 'Demo-2.docx' }).getByRole('checkbox')).toBeChecked()

  // "Abbrechen" leads back and adds nothing; the next choice starts empty.
  await sheet(page).locator('[data-index-add-cancel]').click()
  await expect(adding(page)).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-part="files"] h3')).toHaveText('Enthält · 51')
  await sheet(page).locator('[data-index-add]').click()
  await expect(confirm).toBeDisabled()
  await expect(adding(page).getByRole('checkbox', { checked: true })).toHaveCount(0)
})

test('a long choice shows its collections, and each opens its files on demand', async ({ page }) => {
  await card(page, 'Anbieter-Wissen').click()
  await sheet(page).locator('[data-index-add]').click()
  await expect(sets(page).locator('[data-list-title]')).toHaveText(['Rechtliche Grundlagen', 'Anbieter & Markt', 'Eigene Dokumente'])
  await expect(sets(page).locator('[data-choice-count]')).toHaveText(['49 Dateien', '2 Dateien', '5 Dateien'])
  await expect(offered(page)).toHaveCount(0)

  const market = sets(page).nth(1)
  await market.locator('[data-list-name]').click()
  await expect(market.locator('[data-list-name]')).toHaveAttribute('aria-expanded', 'true')
  await expect(offered(page).locator('[data-list-title]')).toHaveText(['Anbieter-Vergleich-2026.xlsx', 'Markt-Notizen.txt'])
  await market.locator('[data-list-name]').click()
  await expect(offered(page)).toHaveCount(0)

  // A group stands in its collection with a check of its own; its files
  // stand in further than those that lie in no group.
  const law = sets(page).first()
  const confirm = sheet(page).locator('[data-index-add-confirm]')
  await law.locator('[data-list-name]').click()
  const groups = adding(page).locator('[data-choice-kind="group"]')
  await expect(groups.locator('[data-list-title]')).toHaveText([
    'EU AI Act',
    'Datenschutz & Grundrechte',
    'Standards & Sicherheit',
    'Rechtsprechung',
    'Aufsicht & Umsetzung',
  ])
  const group = groups.first()
  const inGroup = Number((await group.locator('[data-choice-count]').innerText()).split(' ')[0])
  expect(inGroup).toBeGreaterThan(1)
  await group.getByRole('checkbox').click()
  await expect(confirm).toHaveText(`${inGroup} Dateien hinzufügen`)
  await expect(group.locator('[data-choice-count]')).toHaveText(`${inGroup} von ${inGroup}`)
  await expect(law.getByRole('checkbox')).toHaveAttribute('aria-checked', 'mixed')
  const steps = await adding(page).evaluate((element) => {
    const left = (row: Element) => Math.round(row.querySelector('[data-list-name]')!.getBoundingClientRect().left)
    const rows = [...element.querySelectorAll('[data-list-row]')]
    const groupAt = rows.findIndex((row) => row.getAttribute('data-choice-kind') === 'group')
    // The first row is the collection; the row after the group is its first file.
    return { file: left(rows[groupAt + 1]) - left(rows[groupAt]), group: left(rows[groupAt]) - left(rows[0]) }
  })
  expect(steps.group).toBeGreaterThan(0)
  expect(steps.file).toBe(16)
  // A press on the row of the group lets go of its files again.
  await group.locator('[data-list-name]').click()
  await expect(confirm).toBeDisabled()
  await law.locator('[data-list-name]').click()
  await expect(offered(page)).toHaveCount(0)

  // The check of a closed collection takes all of it.
  await sets(page).first().getByRole('checkbox').click()
  await expect(sheet(page).locator('[data-index-add-confirm]')).toHaveText('49 Dateien hinzufügen')
  await expect(sets(page).first().locator('[data-choice-count]')).toHaveText('49 von 49')
  // A search shows what it finds, also in a collection that is closed.
  await adding(page).getByRole('searchbox', { name: 'Dateien suchen' }).fill('glossar')
  await expect(offered(page).locator('[data-list-title]')).toHaveText(['Glossar-DE-EN.xlsx'])
})

test('a build shows on its card and in its sheet how far it has come and ends as current', async ({ page }) => {
  await card(page, 'Anbieter-Wissen').click()
  await sheet(page).locator('[data-index-main]').click()

  // In the sheet: the line, the numbers, the files at work first, and the
  // one thing to do is to cancel.
  await expect(sheet(page).locator('[data-index-status]')).toHaveText('Wird aufgebaut')
  await expect(sheet(page).locator('[data-index-main]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-cancel]')).toHaveText('Aufbau abbrechen')
  await expect(sheet(page).locator('[data-index-part="status"] [data-build-share]')).toBeVisible()
  await expect(sheet(page).locator('[data-index-progress]')).toHaveText(/^[0-3] von 3$/)
  await expect(files(page).first().locator('[data-member-state]')).toHaveText('Wird aufgenommen')
  await expect(sheet(page).locator('[data-index-model]')).toBeDisabled()

  const vendors = card(page, 'Anbieter-Wissen')
  await expect(stateOf(vendors)).toHaveText('Wird aufgebaut')
  expect((await dot(stateOf(vendors), '--brand')).right).toBe(true)
  // A line with the share of the files, and the numbers at the foot's end.
  const line = vendors.locator('[data-build-share]')
  await expect(line).toBeVisible()
  await expect(vendors.locator('[data-index-note]')).toHaveText(/^[0-3] von 3$/)
  await expect(vendors.locator('[data-index-note]')).toHaveText('2 von 3')
  const share = await line.evaluate((element) => {
    const fill = getComputedStyle(element, '::before')
    return Number.parseFloat(fill.width) / element.getBoundingClientRect().width
  })
  expect(share).toBeGreaterThan(0.3)
  expect(share).toBeLessThan(1)

  // Done: the card is current again, and the line is gone; the sheet offers
  // to build anew, and its history has one build more.
  await expect(stateOf(vendors)).toHaveText('Aktuell', { timeout: 10_000 })
  await expect(line).toHaveCount(0)
  await expect(vendors.locator('[data-index-note]')).not.toHaveText(/von/)
  await expect(sheet(page).locator('[data-index-status]')).toHaveText('Aktuell')
  await expect(sheet(page).locator('[data-index-part="status"]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-main]')).toHaveText('Neu aufbauen')
  await expect(sheet(page).locator('[data-history-result]')).toHaveText(['Aufgebaut', 'Aufgebaut', 'Abgebrochen', 'Gescheitert'])
})

test('a build that a person cancels stops, and the index says what is left to take in', async ({ page }) => {
  await card(page, 'EU-Recht').click()
  await sheet(page).locator('[data-index-main]').click()
  await expect(sheet(page).locator('[data-index-status]')).toHaveText('Wird aufgebaut')
  await sheet(page).locator('[data-index-cancel]').click()
  await expect(sheet(page).locator('[data-index-cancel]')).toHaveCount(0)
  await expect(sheet(page).locator('[data-index-status]')).not.toHaveText('Wird aufgebaut')
  await expect(sheet(page).locator('[data-index-main]')).toBeEnabled()
  await expect(sheet(page).locator('[data-history-result]').first()).toHaveText('Abgebrochen')
})

test('the last card creates an index in three steps, and the index is built at once', async ({ page }) => {
  await fresh(page).click()
  await expect(title(page)).toHaveText('Index erstellen')
  await expect(fresh(page)).toHaveAttribute('aria-current', 'true')
  // Nothing is created before the last step says so.
  await expect(cards(page)).toHaveCount(2)
  await expect(creating(page)).toHaveAttribute('data-index-create', 'content')
  await expect(steps(page).locator('li')).toHaveText(['Inhalt', 'Verfahren', 'Prüfen'])
  await expect(steps(page).locator('[aria-current="step"]')).toHaveText('Inhalt')
  await expect(steps(page).getByRole('button')).toHaveCount(0)

  // The content: a name that is there to be replaced, and the whole library.
  const name = sheet(page).getByRole('textbox', { name: 'Name' })
  await expect(name).toBeFocused()
  await expect(name).toHaveValue('Neuer Index')
  await page.keyboard.type('Markt und Anbieter')
  await expect(name).toHaveValue('Markt und Anbieter')
  await expect(creating(page).locator('[data-choice-count]')).toHaveText(['50 Dateien', '4 Dateien', '5 Dateien'])
  const says = sheet(page).locator('[data-create-says-foot]')
  await expect(says).toHaveText('Wähle mindestens eine Datei.')
  await expect(next(page)).toHaveText('Weiter')
  await expect(next(page)).toBeDisabled()
  await creating(page).locator('[data-choice-kind="collection"]').nth(1).getByRole('checkbox').click()
  await expect(says).toHaveText('4 Dateien gewählt')
  await expect(next(page)).toBeEnabled()
  // Without a name the step does not go on, and says so.
  await name.fill('  ')
  await expect(says).toHaveText('Gib dem Index einen Namen.')
  await expect(next(page)).toBeDisabled()
  await name.fill('Markt und Anbieter')
  await next(page).click()

  // The method: the first model is chosen; another one can be.
  await expect(creating(page)).toHaveAttribute('data-index-create', 'method')
  await expect(steps(page).locator('[aria-current="step"]')).toHaveText('Verfahren')
  const model = sheet(page).locator('[data-create-model]')
  await expect(model).toHaveText('text-embedding-3-large')
  await expect(sheet(page).locator('[data-fact="dimensions"]')).toHaveText('3.072')
  await expect(sheet(page).locator('[data-fact="built"]')).toHaveText('Vorführung ohne Server')
  await expect(sheet(page).locator('[data-create-model-note]')).toHaveCount(0)
  await model.click()
  await page.getByRole('option', { name: 'text-embedding-3-small' }).click()
  await expect(sheet(page).locator('[data-fact="dimensions"]')).toHaveText('1.536')
  // A step that lies behind leads back, and nothing said so far is lost.
  await steps(page).getByRole('button', { name: 'Inhalt' }).click()
  await expect(name).toHaveValue('Markt und Anbieter')
  await expect(says).toHaveText('4 Dateien gewählt')
  await next(page).click()
  await expect(model).toHaveText('text-embedding-3-small')
  await next(page).click()

  // The review: what the index will be.
  await expect(creating(page)).toHaveAttribute('data-index-create', 'review')
  await expect(sheet(page).locator('[data-create-says]')).toHaveText('„Index erstellen“ legt den Index an und baut ihn auf.')
  const review = sheet(page).locator('[data-create-review]')
  await expect(review.locator('[data-fact="name"]')).toHaveText('Markt und Anbieter')
  await expect(review.locator('[data-fact="files"]')).toHaveText('4 Dateien aus „Anbieter & Markt“')
  await expect(review.locator('[data-fact="sections"]')).toContainText(/^etwa \d+/)
  await expect(review.locator('[data-fact="model"]')).toHaveText('text-embedding-3-small')
  await sheet(page).locator('[data-create-back]').click()
  await expect(creating(page)).toHaveAttribute('data-index-create', 'method')
  await next(page).click()
  await expect(next(page)).toHaveText('Index erstellen')
  await next(page).click()

  // The index is there, open in its sheet, and being built.
  await expect(title(page)).toHaveText('Markt und Anbieter')
  await expect(cards(page)).toHaveCount(3)
  const created = card(page, 'Markt und Anbieter')
  await expect(created).toHaveAttribute('aria-current', 'true')
  await expect(fresh(page)).not.toHaveAttribute('aria-current', 'true')
  await expect(created.locator('[data-index-files]')).toHaveText('4 Dateien aus „Anbieter & Markt“')
  await expect(sheet(page).locator('[data-index-status]')).toHaveText('Wird aufgebaut')
  await expect(sheet(page).locator('[data-index-status]')).toHaveText('Aktuell', { timeout: 10_000 })
  await expect(sheet(page).locator('[data-index-model]')).toHaveText('text-embedding-3-small')
  await expect(files(page).locator('[data-member-state="in"]')).toHaveCount(4)
})

test('the sheet in which an index is created gives way without creating one', async ({ page }) => {
  await fresh(page).click()
  await expect(title(page)).toHaveText('Index erstellen')
  await sheet(page).locator('[data-sheet-close]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(cards(page)).toHaveCount(2)
  await expect(fresh(page)).not.toHaveAttribute('aria-current', 'true')

  // The card of an index takes the sheet over, and the other way round.
  await fresh(page).click()
  await card(page, 'EU-Recht').click()
  await expect(title(page)).toHaveText('EU-Recht')
  await expect(fresh(page)).not.toHaveAttribute('aria-current', 'true')
  await fresh(page).click()
  await expect(title(page)).toHaveText('Index erstellen')
  await expect(card(page, 'EU-Recht')).not.toHaveAttribute('aria-current', 'true')
  // A draft that was left starts afresh.
  await sheet(page).getByRole('textbox', { name: 'Name' }).fill('Entwurf')
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await fresh(page).click()
  await expect(sheet(page).getByRole('textbox', { name: 'Name' })).toHaveValue('Neuer Index')

  // The other part of the page closes it too, and it does not come back.
  await atRest(page)
  await resources(page).getByRole('radio', { name: 'Dateien' }).click()
  await expect(sheet(page)).toHaveCount(0)
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  await expect(cards(page)).toHaveCount(2)
  await expect(sheet(page)).toHaveCount(0)
})

test('the cards answer the keyboard: the arrows move among them and Enter opens one', async ({ page }) => {
  await card(page, 'EU-Recht').focus()
  await page.keyboard.press('ArrowRight')
  await expect(card(page, 'Anbieter-Wissen')).toBeFocused()
  await page.keyboard.press('ArrowRight')
  await expect(fresh(page)).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await page.keyboard.press('Enter')
  await expect(title(page)).toHaveText('Anbieter-Wissen')
})

test('in a narrow window the cards stand one below the other, and the quota steps back', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
  await expect(cards(page)).toHaveCount(2)
  const boxes = await resources(page).locator('[data-knowledge-cards] > *').evaluateAll((all) => all.map((one) => {
    const box = one.getBoundingClientRect()
    return { left: Math.round(box.left), right: Math.round(box.right), top: Math.round(box.top) }
  }))
  expect(new Set(boxes.map((box) => box.left)).size).toBe(1)
  expect(boxes[0].left).toBe(16)
  expect(boxes[0].right).toBe(374)
  expect(boxes[1].top).toBeGreaterThan(boxes[0].top)
  await expect(resources(page).getByRole('img', { name: 'Kontingent für Einbettungen' })).toBeHidden()
  // The sentence of a card is not cut: it breaks into a second line.
  const sentence = card(page, 'EU-Recht').locator('[data-index-files]')
  expect(await sentence.evaluate((element) => (
    element.scrollHeight <= element.clientHeight + 1 && element.scrollWidth <= element.clientWidth + 1
  ))).toBe(true)
})

test('in a narrow window the sheet of an index takes the whole place, with the way back at its head', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
  await card(page, 'EU-Recht').click()
  await expect(sheet(page)).toBeVisible()
  await atRest(page)
  const box = (await sheet(page).boundingBox())!
  expect(Math.round(box.x)).toBe(0)
  expect(Math.round(box.width)).toBe(390)
  await expect(sheet(page).locator('[data-sheet-back]')).toBeVisible()
  await expect(sheet(page).locator('[data-sheet-close]')).toBeHidden()

  // Nothing reaches beyond the window, and the sheet does not scroll sideways.
  const beyond = await sheet(page).evaluate((element) => ({
    scroll: [...element.querySelectorAll('*')].filter((one) => one.scrollWidth > one.clientWidth + 1 && getComputedStyle(one).overflowX !== 'hidden').length,
    wide: [...element.querySelectorAll('*')].filter((one) => {
      const found = one.getBoundingClientRect()
      return found.width > 0 && (found.right > 390.5 || found.left < -0.5)
    }).length,
  }))
  expect(beyond).toEqual({ scroll: 0, wide: 0 })
  // The name of a file gives way to its state: the state is said whole.
  const word = files(page).first().locator('[data-member-state] > span')
  await expect(word).toHaveText('Vorgemerkt')
  expect(await word.evaluate((element) => element.scrollWidth <= element.clientWidth + 1)).toBe(true)
  // The foot keeps the state and the action in one row.
  const foot = await sheet(page).evaluate((element) => {
    const state = element.querySelector('[data-index-status]')!.getBoundingClientRect()
    const action = element.querySelector('[data-index-main]')!.getBoundingClientRect()
    return { apart: state.right <= action.left, level: Math.abs((state.top + state.bottom) / 2 - (action.top + action.bottom) / 2) }
  })
  expect(foot.apart).toBe(true)
  expect(foot.level).toBeLessThanOrEqual(1)

  // In the choice of files a file's name has its row to the end, though the
  // rows of the collections end with a count; both buttons of the foot fit.
  await sheet(page).locator('[data-index-add]').click()
  await expect(offered(page)).toHaveCount(8)
  const chosen = await sheet(page).evaluate((element) => {
    const row = element.querySelector('[data-choice-file]')!
    const name = row.querySelector('[data-list-name]')!.getBoundingClientRect()
    const buttons = [...element.querySelectorAll('footer button')].map((button) => button.getBoundingClientRect())
    return {
      fits: buttons.every((button) => button.left >= 15.5 && button.right <= 374.5),
      reach: Math.round(row.getBoundingClientRect().right - name.right),
      width: Math.round(name.width),
    }
  })
  expect(chosen.fits).toBe(true)
  expect(chosen.reach).toBeLessThanOrEqual(8)
  expect(chosen.width).toBeGreaterThan(230)
  await sheet(page).locator('[data-index-add-cancel]').click()

  await sheet(page).locator('[data-sheet-back]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(cards(page)).toHaveCount(2)
})

test('in a narrow window the sheet in which an index is created keeps its steps and its foot in one row each', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
  await fresh(page).click()
  await expect(creating(page)).toHaveAttribute('data-index-create', 'content')
  await atRest(page)
  const box = (await sheet(page).boundingBox())!
  expect(Math.round(box.x)).toBe(0)
  expect(Math.round(box.width)).toBe(390)
  await expect(sheet(page).locator('[data-sheet-back]')).toBeVisible()

  // The path of the steps stands in one row; its first word begins where
  // the words below it begin (the words are measured, not their boxes).
  const path = await sheet(page).evaluate((element) => {
    const words = (found: Element) => {
      const range = document.createRange()
      range.selectNodeContents(found)
      return range.getBoundingClientRect()
    }
    const items = [...element.querySelectorAll('[data-create-steps] li')].map((item) => item.getBoundingClientRect())
    const first = words(element.querySelector('[data-create-steps] [aria-current="step"]')!)
    const label = words(element.querySelector('[data-sheet-field] label')!)
    return {
      flush: Math.round(first.left - label.left),
      rows: new Set(items.map((item) => Math.round(item.top))).size,
      within: items.every((item) => item.right <= 374.5),
    }
  })
  expect(path).toEqual({ flush: 0, rows: 1, within: true })

  // On the last step the foot has two buttons; both fit, and nothing
  // reaches beyond the window.
  await creating(page).locator('[data-choice-kind="collection"]').nth(1).getByRole('checkbox').click()
  await next(page).click()
  await next(page).click()
  await expect(creating(page)).toHaveAttribute('data-index-create', 'review')
  const last = await sheet(page).evaluate((element) => ({
    buttons: [...element.querySelectorAll('footer button')].map((button) => {
      const found = button.getBoundingClientRect()
      return found.left >= 15.5 && found.right <= 374.5
    }),
    wide: [...element.querySelectorAll('*')].filter((one) => {
      const found = one.getBoundingClientRect()
      return found.width > 0 && (found.right > 390.5 || found.left < -0.5)
    }).length,
  }))
  expect(last).toEqual({ buttons: [true, true], wide: 0 })
  // The way back at the head leaves without creating.
  await sheet(page).locator('[data-sheet-back]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(cards(page)).toHaveCount(2)
})
