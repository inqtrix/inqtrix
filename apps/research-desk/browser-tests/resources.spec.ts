import { expect, test, type Locator, type Page } from '@playwright/test'

import { chooseLanguage, enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: do the resources show a person's files as one list they can
// find their way in? Where they are, the collections and groups of that
// level as cards, and for every file whether the agent can find it. Can
// files be checked without a mode, and moved, renamed and deleted only after
// a question? And does the knowledge keep what it could do?

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.clear()
    window.sessionStorage.clear()
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
    // What a click on "copy" hands to the clipboard, kept for the test.
    const copied = window as unknown as { copied?: string }
    Object.defineProperty(navigator, 'clipboard', {
      configurable: true,
      value: { writeText: async (text: string) => { copied.copied = text } },
    })
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 900, width: 1440 })
})

/** Opens the resources of the demo: 59 files in three collections, two
 * indexes. */
async function open(page: Page) {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Ressourcen')
  await expect(resources(page)).toBeVisible()
  await page.mouse.move(2, 2)
}

const resources = (page: Page) => page.locator('[data-resources]')
const count = (page: Page) => resources(page).locator('[data-files-count]')
const path = (page: Page) => resources(page).getByRole('navigation', { name: 'Wo du bist' })
const levels = (page: Page) => resources(page).locator('[data-files-levels] [data-level]')
const level = (page: Page, name: string) => resources(page).locator('[data-files-levels] [data-level]').filter({
  has: page.getByRole('button', { exact: true, name }),
})
const list = (page: Page) => resources(page).getByRole('table', { name: 'Dateien' })
const rows = (page: Page) => list(page).locator('[data-list-row]')
const row = (page: Page, file: string) => rows(page).filter({ has: page.locator('[data-list-title]', { hasText: file }) })
const titles = (page: Page) => rows(page).locator('[data-list-title]').allTextContents()
const bar = (page: Page) => page.locator('[data-selection-bar]')
const ask = (page: Page, title: string) => page.getByRole('dialog', { name: title })
const moreOf = (target: Locator) => target.locator('[data-file-more], [data-level-more]')
const sheet = (page: Page) => page.locator('[data-sheet="file"]')
const large = (page: Page) => page.locator('[data-window][data-size="full"]')
const drawnPages = (within: Locator) => within.locator('[data-pdf-page]')
/** Why the pages of a file are looked at in two of the three browsers. What
 * a sheet does besides drawing pages is tested in all three, with a file
 * that has no pages to draw. */
const NO_PDF_PAGES = "the test browser's Firefox loses the page once a PDF document starts to load"
/** Waits until what glides in or out has come to rest: a sheet making room
 * changes the form of the page beside it, a closing menu leaves the page. */
async function atRest(page: Page) {
  await page.evaluate(() => Promise.all(
    document.getAnimations().map((animation) => animation.finished.catch(() => undefined)),
  ))
  await expect(page.getByRole('menu')).toHaveCount(0)
}

test('the files are one list under the collections, and every row says whether the agent can find its file', async ({ page }) => {
  await open(page)
  await expect(path(page)).toHaveText('Alle Dateien')
  await expect(count(page)).toHaveText('59 Dateien')
  await expect(resources(page).getByRole('img', { name: 'Belegter Speicher' })).toContainText('von 500')

  // The collections of this level as cards, with how much each holds, and
  // the card that makes a new one.
  expect(await levels(page).evaluateAll((cards) => cards.map((card) => (card.textContent ?? '').replace(/\s+/g, ' ').trim()))).toEqual([
    'Rechtliche Grundlagen50 Dateien',
    'Anbieter & Markt4 Dateien',
    'Eigene Dokumente5 Dateien',
  ])
  await expect(resources(page).locator('[data-level-new]')).toHaveText('Neue Sammlung')

  // One list with a head row.
  await expect(list(page).getByRole('columnheader')).toHaveText(['Name', 'Sammlung', 'Größe', 'Hinzugefügt', 'Im Wissen'])
  await expect(rows(page)).toHaveCount(59)
  // A row names its file; the short name stands in the file's sheet only.
  const first = rows(page).first()
  await expect(first.locator('[data-list-detail]')).toHaveCount(0)
  // A page with files has its button to upload in its head, and only there.
  await expect(resources(page).locator('[data-files-upload]')).toHaveCount(1)
  await expect(resources(page).locator('[data-files-empty]')).toHaveCount(0)

  // Whether the agent finds a file: the index that holds it, or that none
  // does. A state is a dot and its words, not a label: green where the agent
  // finds the file, the quiet grey where it does not.
  const found = row(page, 'AI-Act-Annex-III.pdf').locator('[data-file-state="in"]')
  await expect(found).toHaveText('EU-Recht')
  const outside = rows(page).locator('[data-file-state="none"]')
  expect(await outside.count()).toBeGreaterThan(0)
  await expect(outside.first()).toHaveText('Nicht im Wissen')
  const look = (state: Locator) => state.evaluate((element) => {
    const dot = getComputedStyle(element, '::before')
    const named = (value: string) => {
      const probe = document.body.appendChild(document.createElement('span'))
      probe.style.backgroundColor = `var(${value})`
      const colour = getComputedStyle(probe).backgroundColor
      probe.remove()
      return colour
    }
    return {
      dot: `${dot.width} ${dot.height}`,
      green: dot.backgroundColor === named('--success'),
      grey: dot.backgroundColor === named('--muted-foreground'),
      // A label has a border and a ground of its own.
      label: [element, ...element.querySelectorAll('*')].some((node) => {
        const style = getComputedStyle(node)
        return style.borderTopWidth !== '0px' || style.backgroundColor !== 'rgba(0, 0, 0, 0)'
      }),
    }
  })
  expect(await look(found)).toEqual({ dot: '6px 6px', green: true, grey: false, label: false })
  expect(await look(outside.first())).toEqual({ dot: '6px 6px', green: false, grey: true, label: false })
  // In a wide place a state stands whole, the longest of the demo as well.
  const waiting = row(page, 'Rechtsgutachten-Entwurf.docx').locator('[data-file-words]')
  await expect(waiting).toHaveText('Vorgemerkt für „EU-Recht“')
  expect(await waiting.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
})

test('a card leads into its collection and from there into a group, and the path leads back', async ({ page }) => {
  await open(page)
  await level(page, 'Rechtliche Grundlagen').getByRole('button', { exact: true, name: 'Rechtliche Grundlagen' }).click()
  await expect(path(page)).toHaveText('Alle DateienRechtliche Grundlagen')
  await expect(count(page)).toHaveText('50 Dateien')
  await expect(rows(page)).toHaveCount(50)
  // Inside a collection the list names the group a file lies in, not the
  // collection a person is in.
  const placeHead = resources(page).locator('[data-files-place-column]')
  await expect(placeHead).toHaveText('Gruppe')
  await expect(resources(page).getByRole('columnheader', { name: 'Sammlung' })).toHaveCount(0)
  await expect(resources(page).locator('[data-file-place]').filter({ hasText: 'EU AI Act' })).toHaveCount(11)

  // In a collection its groups are the cards; a group is called like a file.
  await expect(levels(page)).toHaveCount(5)
  const group = level(page, 'EU AI Act')
  await expect(group).toContainText('11 Dateien')
  await expect(group).toContainText('@filegroups:')
  await expect(resources(page).locator('[data-level-new]')).toHaveText('Neue Gruppe')
  await group.getByRole('button', { exact: true, name: 'EU AI Act' }).click()
  await expect(path(page)).toHaveText('Alle DateienRechtliche GrundlagenEU AI Act')
  await expect(count(page)).toHaveText('11 Dateien')
  await expect(rows(page)).toHaveCount(11)
  await expect(levels(page)).toHaveCount(0)
  // Inside a group every file lies there: the column goes.
  await expect(placeHead).toHaveCount(0)
  await expect(resources(page).locator('[data-file-place]')).toHaveCount(0)

  // Each step of the path but the last leads back to its level.
  await path(page).getByRole('button', { name: 'Rechtliche Grundlagen' }).click()
  await expect(count(page)).toHaveText('50 Dateien')
  await path(page).getByRole('button', { name: 'Alle Dateien' }).click()
  await expect(count(page)).toHaveText('59 Dateien')
  await expect(levels(page)).toHaveCount(3)
})

test('the search looks through every file whatever the level, the order follows the choice, and tiles show the same files', async ({ page }) => {
  await open(page)
  // A search leaves the level's cards out: what it finds may lie anywhere.
  const search = resources(page).getByRole('searchbox', { name: 'Dateien durchsuchen' })
  await search.fill('annex')
  await expect(rows(page)).toHaveCount(1)
  await expect(resources(page).locator('[data-files-levels]')).toHaveCount(0)
  await search.fill('')
  await expect(levels(page)).toHaveCount(3)

  // From within a collection it finds a file of another one.
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()
  await expect(rows(page)).toHaveCount(5)
  // A collection without groups: no row lies elsewhere, so no column says where.
  await expect(resources(page).locator('[data-files-place-column]')).toHaveCount(0)
  await search.fill('annex')
  await expect(rows(page)).toHaveCount(1)
  // A search looks through every collection: the column names it again.
  await expect(resources(page).locator('[data-files-place-column]')).toHaveText('Sammlung')
  await expect(rows(page).locator('[data-list-title]')).toHaveText('AI-Act-Annex-III.pdf')
  await expect(resources(page).locator('[data-files-levels]')).toHaveCount(0)
  await search.fill('nichts-davon')
  await expect(resources(page).locator('[data-files-none]')).toContainText('Keine Datei gefunden')
  await search.fill('')
  await expect(rows(page)).toHaveCount(5)

  // By name, the files stand in the order of the alphabet.
  await resources(page).locator('[data-files-sort]').click()
  await page.getByRole('menuitemradio', { name: 'Name (A–Z)' }).click()
  await expect(page.getByRole('menu')).toHaveCount(0)
  const byName = await titles(page)
  expect(byName).toEqual([...byName].sort((a, b) => a.localeCompare(b, 'de')))
  await expect(resources(page).locator('[data-files-sort]')).toHaveAccessibleName('Sortierung: Name (A–Z)')

  // The tiles show the same files; the list returns.
  await resources(page).getByRole('button', { exact: true, name: 'Kacheln' }).click()
  await expect(resources(page).locator('[data-files-tiles] [data-card]')).toHaveCount(5)
  await expect(resources(page).locator('[data-files-tiles] [data-card-title]').first()).toHaveText(byName[0])
  await expect(list(page)).toHaveCount(0)
  await resources(page).getByRole('button', { exact: true, name: 'Liste' }).click()
  await expect(rows(page)).toHaveCount(5)
})

test('files are checked without a mode, and the bar moves them or deletes them after a question', async ({ page }) => {
  await open(page)
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()
  await expect(rows(page)).toHaveCount(5)
  const names = await titles(page)

  // A check checks its row; with shift it checks every row up to it.
  await rows(page).nth(0).getByRole('checkbox').click()
  await expect(page.getByRole('toolbar', { name: '1 ausgewählt' })).toBeVisible()
  await rows(page).nth(2).getByRole('checkbox').click({ modifiers: ['Shift'] })
  await expect(page.getByRole('toolbar', { name: '3 ausgewählt' })).toBeVisible()
  await expect(list(page).locator('[data-list-row][aria-selected="true"]')).toHaveCount(3)
  await rows(page).nth(1).getByRole('checkbox').click()
  await expect(page.getByRole('toolbar', { name: '2 ausgewählt' })).toBeVisible()

  // Moving puts the checked files where the menu says.
  await bar(page).locator('[data-selection-move]').click()
  await page.getByRole('menuitem', { exact: true, name: 'Anbieter & Markt' }).click()
  await expect(rows(page)).toHaveCount(3)
  await expect(bar(page)).toHaveCount(0)
  await path(page).getByRole('button', { name: 'Alle Dateien' }).click()
  await expect(row(page, names[0]).getByRole('cell').nth(2)).toHaveText('Anbieter & Markt')
  await expect(level(page, 'Anbieter & Markt')).toContainText('6 Dateien')

  // Deleting asks first: no leaves everything, yes removes the files.
  await row(page, names[0]).getByRole('checkbox').click()
  await row(page, names[2]).getByRole('checkbox').click()
  await bar(page).locator('[data-selection-delete]').click()
  const question = ask(page, '2 Dateien löschen?')
  await expect(question).toBeVisible()
  await question.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(question).toHaveCount(0)
  await expect(count(page)).toHaveText('59 Dateien')
  await expect(page.getByRole('toolbar', { name: '2 ausgewählt' })).toBeVisible()
  await bar(page).locator('[data-selection-delete]').click()
  await ask(page, '2 Dateien löschen?').locator('[data-ask-confirm]').click()
  await expect(count(page)).toHaveText('57 Dateien')
  await expect(row(page, names[0])).toHaveCount(0)
  await expect(bar(page)).toHaveCount(0)

  // The head's check checks every file of the list, and Escape lets go.
  await list(page).getByRole('checkbox', { name: 'Alle Dateien der Liste auswählen' }).click()
  await expect(page.getByRole('toolbar', { name: '57 ausgewählt' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(bar(page)).toHaveCount(0)
})

/** The indexes a menu offers files to, each with whether it can take any. */
const targets = (page: Page) => page.getByRole('menu').locator('[data-knowledge-target]').evaluateAll((items) => items.map((item) => ({
  name: item.querySelector('span')?.textContent ?? '',
  off: item.hasAttribute('data-disabled'),
  says: item.querySelector('[data-knowledge-target-has]')?.textContent ?? '',
})))

test('the bar takes checked files to the knowledge: an index takes them in at once, and their rows say so', async ({ page }) => {
  await open(page)
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()
  await expect(rows(page)).toHaveCount(5)
  const draft = row(page, 'Rechtsgutachten-Entwurf.docx')
  const demo = row(page, 'Demo-1.docx')
  await expect(draft.locator('[data-file-state]')).toHaveAttribute('data-file-state', 'waiting')

  // The bar offers the knowledge first, then to move and to delete.
  await draft.getByRole('checkbox').click()
  await expect(bar(page).locator('.inqtrix-selection-action')).toHaveText(['Zum Wissen', 'Verschieben', 'Löschen', ''])
  // The menu names the indexes; one that holds every checked file says so
  // and takes nothing. Below them: an index of its own for the files.
  await bar(page).locator('[data-selection-knowledge]').click()
  await expect(page.getByRole('menu')).toContainText('Index wählen')
  expect(await targets(page)).toEqual([
    { name: 'EU-Recht', off: true, says: 'enthalten' },
    { name: 'Anbieter-Wissen', off: false, says: '' },
  ])
  await expect(page.getByRole('menu').locator('[data-knowledge-target-new]')).toHaveText('Index erstellen')
  // Escape closes the menu and leaves the files checked.
  await page.keyboard.press('Escape')
  await atRest(page)
  await expect(page.getByRole('toolbar', { name: '1 ausgewählt' })).toBeVisible()

  // With a file the index lacks, it takes the files.
  await demo.getByRole('checkbox').click()
  await bar(page).locator('[data-selection-knowledge]').click()
  expect(await targets(page)).toEqual([
    { name: 'EU-Recht', off: false, says: '' },
    { name: 'Anbieter-Wissen', off: false, says: '' },
  ])
  await page.getByRole('menuitem', { name: 'EU-Recht' }).click()
  // The selection is given up, and both rows say that they are taken in:
  // the new file and the one that had waited.
  await expect(bar(page)).toHaveCount(0)
  await expect(demo.locator('[data-file-state]')).toHaveText('Wird aufgenommen')
  await expect(draft.locator('[data-file-state]')).toHaveText('Wird aufgenommen')
  // The frame says that something runs, wherever a person goes.
  await expect(page.locator('[data-frame-activity-row]')).toHaveText('1 Vorgang läuft')
  // Done: the agent finds both files, and the rest of the list is as it was.
  await expect(demo.locator('[data-file-state="in"]')).toHaveText('EU-Recht', { timeout: 10_000 })
  await expect(draft.locator('[data-file-state="in"]')).toHaveText('EU-Recht')
  await expect(rows(page).locator('[data-file-state="none"]')).toHaveCount(3)
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  const law = resources(page).locator('[data-knowledge-card]').filter({ hasText: 'EU-Recht' })
  await expect(law.locator('[data-index-files]')).toContainText('52 Dateien')
  await expect(law.locator('[data-index-state]')).toHaveText('Aktuell')
})

test('the sheet of a file leads into the knowledge: into an index, or into one created with the file', async ({ page }) => {
  await open(page)
  const demo = row(page, 'Demo-2.docx')
  await demo.locator('[data-list-name]').click()
  const fact = sheet(page).locator('[data-fact="knowledge"]')
  await expect(fact.locator('[data-file-state]')).toHaveText('Nicht im Wissen')
  // Beside whether the agent finds the file stands the way into the knowledge.
  const way = fact.locator('[data-file-to-knowledge]')
  await expect(way).toHaveText('Zum Wissen')
  await way.click()
  expect(await targets(page)).toEqual([
    { name: 'EU-Recht', off: false, says: '' },
    { name: 'Anbieter-Wissen', off: false, says: '' },
  ])
  await page.getByRole('menuitem', { name: 'Anbieter-Wissen' }).click()
  // The sheet and the row say the same, while the file is taken in and after.
  await expect(fact.locator('[data-file-state]')).toHaveText('Wird aufgenommen')
  await expect(demo.locator('[data-file-state]')).toHaveText('Wird aufgenommen')
  await expect(fact.locator('[data-file-state="in"]')).toHaveText('Anbieter-Wissen', { timeout: 10_000 })
  await expect(demo.locator('[data-file-state="in"]')).toHaveText('Anbieter-Wissen')
  // The index that holds the file now says so; the other still takes it.
  await atRest(page)
  await way.click()
  expect(await targets(page)).toEqual([
    { name: 'EU-Recht', off: false, says: '' },
    { name: 'Anbieter-Wissen', off: true, says: 'enthalten' },
  ])

  // An index of its own: the sheet in which one is created opens with the
  // file chosen and its collection open, in the knowledge.
  await page.getByRole('menuitem', { name: 'Index erstellen' }).click()
  await expect(resources(page)).toHaveAttribute('data-resources-tab', 'knowledge')
  await expect(sheet(page)).toHaveCount(0)
  const create = page.locator('[data-sheet="index"]')
  await expect(create.getByRole('heading', { level: 2 })).toHaveText('Index erstellen')
  await expect(create.locator('[data-create-says-foot]')).toHaveText('1 Datei gewählt')
  const own = create.locator('[data-choice-kind="collection"]').filter({ hasText: 'Eigene Dokumente' })
  await expect(own.locator('[data-choice-count]')).toHaveText('1 von 5')
  await expect(own.locator('[data-list-name]')).toHaveAttribute('aria-expanded', 'true')
  await expect(create.locator('[data-choice-file]').filter({ hasText: 'Demo-2.docx' }).getByRole('checkbox')).toBeChecked()
  await expect(create.locator('[data-choice-file]').filter({ hasText: 'Demo-1.docx' }).getByRole('checkbox')).not.toBeChecked()
  // A collection without a chosen file stays closed.
  const law = create.locator('[data-choice-kind="collection"]').filter({ hasText: 'Rechtliche Grundlagen' })
  await expect(law.locator('[data-list-name]')).toHaveAttribute('aria-expanded', 'false')
  await expect(create.locator('[data-create-next]')).toBeEnabled()

  // Back with the files no sheet comes back, and nothing was created. The
  // sheet has left before the switch is pressed: it stands elsewhere then.
  await create.locator('[data-sheet-close]').click()
  await expect(create).toHaveCount(0)
  await atRest(page)
  await resources(page).getByRole('radio', { name: 'Dateien' }).click()
  await expect(sheet(page)).toHaveCount(0)
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  await expect(resources(page).locator('[data-knowledge-card]')).toHaveCount(2)
})

test('checked files go into an index created with them', async ({ page }) => {
  await open(page)
  await row(page, 'Demo-1.docx').getByRole('checkbox').click()
  await row(page, 'Glossar-DE-EN.xlsx').getByRole('checkbox').click()
  await bar(page).locator('[data-selection-knowledge]').click()
  await page.getByRole('menuitem', { name: 'Index erstellen' }).click()
  const create = page.locator('[data-sheet="index"]')
  await expect(create.locator('[data-create-says-foot]')).toHaveText('2 Dateien gewählt')
  await expect(bar(page)).toHaveCount(0)
  await create.getByRole('textbox', { name: 'Name' }).fill('Eigenes')
  await create.locator('[data-create-next]').click()
  await create.locator('[data-create-next]').click()
  await expect(create.locator('[data-fact="files"]')).toHaveText('2 Dateien aus „Eigene Dokumente“')
  await create.locator('[data-create-next]').click()
  // The index opens in its sheet, is built at once and ends as current.
  await expect(create.getByRole('heading', { level: 2 })).toHaveText('Eigenes')
  await expect(create.locator('[data-index-status]')).toHaveText('Aktuell', { timeout: 10_000 })
  // Back with the files, nothing is checked, and the rows name the index.
  await atRest(page)
  await resources(page).getByRole('radio', { name: 'Dateien' }).click()
  await expect(bar(page)).toHaveCount(0)
  await expect(row(page, 'Demo-1.docx').locator('[data-file-state="in"]')).toHaveText('Eigenes')
  await expect(row(page, 'Glossar-DE-EN.xlsx').locator('[data-file-state="in"]')).toHaveText('Eigenes')
})

test("a row's menu changes how its file is called, moves the file and deletes it after a question", async ({ page }) => {
  await open(page)
  await level(page, 'Anbieter & Markt').getByRole('button', { exact: true, name: 'Anbieter & Markt' }).click()
  await expect(rows(page)).toHaveCount(4)
  const name = (await titles(page))[0]
  const target = row(page, name)

  // How the file is called, and where that name works: in an instruction in
  // the editor. The agent gets a file through the knowledge.
  await target.hover()
  await moreOf(target).click()
  await page.getByRole('menuitem', { name: 'Kürzel ändern' }).click()
  const rename = ask(page, 'Kürzel ändern')
  const field = rename.getByRole('textbox', { name: 'Kürzel' })
  await expect(field).toBeFocused()
  await field.fill('marktblick')
  await expect(rename).toContainText('Mit dem Kürzel erwähnst du die Datei in einer Anweisung im Editor: @files:marktblick')
  await page.keyboard.press('Enter')
  await expect(rename).toHaveCount(0)

  // An empty name is not saved.
  await target.hover()
  await moreOf(target).click()
  await page.getByRole('menuitem', { name: 'Kürzel ändern' }).click()
  // The new short name was kept: the question offers it again.
  await expect(ask(page, 'Kürzel ändern').getByRole('textbox', { name: 'Kürzel' })).toHaveValue('marktblick')
  await ask(page, 'Kürzel ändern').getByRole('textbox', { name: 'Kürzel' }).fill('  ')
  await expect(ask(page, 'Kürzel ändern').locator('[data-ask-confirm]')).toBeDisabled()
  await page.keyboard.press('Escape')

  // Moving takes the file out of this collection.
  await target.hover()
  await moreOf(target).click()
  await page.getByRole('menuitem', { name: 'Verschieben' }).click()
  await page.getByRole('menuitem', { exact: true, name: 'Eigene Dokumente' }).click()
  await expect(rows(page)).toHaveCount(3)
  await expect(target).toHaveCount(0)

  // Deleting asks by the file's name.
  const next = rows(page).first()
  const nextName = (await titles(page))[0]
  await next.hover()
  await moreOf(next).click()
  await page.getByRole('menuitem', { name: 'Datei löschen' }).click()
  const question = ask(page, 'Datei löschen?')
  await expect(question).toContainText(nextName)
  // The question says what goes with the file, in the words of the sheets.
  await expect(question).toContainText('wird gelöscht und aus allen Indexen entfernt. Der Agent kann die Datei danach nicht mehr öffnen.')
  await question.locator('[data-ask-confirm]').click()
  await expect(rows(page)).toHaveCount(2)
  await expect(row(page, nextName)).toHaveCount(0)
})

test('a collection and a group are named, renamed and removed after a question', async ({ page }) => {
  await open(page)
  // A new collection asks for its name first; the name it proposes is
  // chosen, so typing replaces it.
  await resources(page).locator('[data-level-new]').click()
  const naming = ask(page, 'Neue Sammlung')
  await expect(naming.getByRole('textbox', { name: 'Name' })).toHaveValue('Neue Sammlung')
  await expect(naming.getByRole('textbox', { name: 'Name' })).toBeFocused()
  await page.keyboard.type('Entwürfe')
  await naming.locator('[data-ask-confirm]').click()
  await expect(levels(page)).toHaveCount(4)
  const fresh = level(page, 'Entwürfe')
  await expect(fresh).toContainText('0 Dateien')

  await moreOf(fresh).click()
  await page.getByRole('menuitem', { name: 'Umbenennen' }).click()
  const rename = ask(page, 'Sammlung umbenennen')
  await rename.getByRole('textbox', { name: 'Name' }).fill('Verträge')
  await rename.locator('[data-ask-confirm]').click()
  const named = level(page, 'Verträge')
  await expect(named).toBeVisible()

  // In it: a group, called like a file, which is dissolved again.
  await named.getByRole('button', { exact: true, name: 'Verträge' }).click()
  await expect(resources(page).locator('[data-files-empty]')).toContainText('Diese Sammlung ist noch leer.')
  // An empty page has one button to upload, in its middle.
  await expect(resources(page).locator('[data-files-upload]')).toHaveCount(1)
  await expect(resources(page).locator('[data-files-empty] [data-files-upload]')).toBeEnabled()
  // The empty page says how a file reaches the agent, and promises no mention in a task.
  await expect(resources(page).locator('[data-files-empty]')).toContainText('Dem Agenten gibst du eine Datei über das Wissen: Er kann in den Sammlungen suchen, die du in einer Sitzung wählst.')
  await expect(resources(page).locator('[data-files-empty]')).not.toContainText('Auftrag')
  // A group asks as well; taken as proposed, it keeps the proposed name.
  await resources(page).locator('[data-level-new]').click()
  await ask(page, 'Neue Gruppe').locator('[data-ask-confirm]').click()
  const group = level(page, 'Neue Gruppe')
  await expect(group).toContainText('@filegroups:neue-gruppe')
  await moreOf(group).click()
  await page.getByRole('menuitem', { name: 'Gruppe auflösen' }).click()
  // The question's own sentence does not say its title a second time.
  await expect(ask(page, 'Gruppe auflösen?').locator('p')).toHaveText('Die Dateien bleiben und rücken in „Ohne Gruppe“.')
  await ask(page, 'Gruppe auflösen?').locator('[data-ask-confirm]').click()
  await expect(levels(page)).toHaveCount(0)

  // The collection's own menu stands at the end of the path's row.
  await moreOf(resources(page).locator('[data-files-path]')).click()
  await page.getByRole('menuitem', { name: 'Sammlung löschen' }).click()
  const question = ask(page, 'Sammlung löschen?')
  await expect(question).toContainText('Die Dateien der Sammlung werden gelöscht und aus allen Indexen entfernt.')
  await question.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(path(page)).toHaveText('Alle DateienVerträge')
  await moreOf(resources(page).locator('[data-files-path]')).click()
  await page.getByRole('menuitem', { name: 'Sammlung löschen' }).click()
  await ask(page, 'Sammlung löschen?').locator('[data-ask-confirm]').click()
  await expect(path(page)).toHaveText('Alle Dateien')
  await expect(levels(page)).toHaveCount(3)
  await expect(level(page, 'Verträge')).toHaveCount(0)
})

test('a row opens its file in a sheet: the file itself page by page, and the text read from it', async ({ browserName, page }) => {
  test.skip(browserName === 'firefox', NO_PDF_PAGES)
  await open(page)
  await row(page, 'Datenminimierung-KI.pdf').locator('[data-list-name]').click()
  await expect(sheet(page)).toBeVisible()
  await expect(sheet(page).getByRole('heading', { name: 'Datenminimierung-KI.pdf' })).toBeVisible()
  await expect(row(page, 'Datenminimierung-KI.pdf')).toHaveAttribute('aria-current', 'true')
  const box = await sheet(page).boundingBox()
  expect(Math.round(box?.width ?? 0)).toBe(544)

  // The file itself comes first, page by page, and the bar says which page
  // is being read.
  const view = sheet(page).locator('[data-file-view]')
  const controls = sheet(page).locator('[data-file-controls]')
  const reading = controls.locator('[data-pdf-pages]')
  await expect(view).toHaveAttribute('data-file-view', 'file')
  await expect(sheet(page).getByRole('radio', { name: 'Datei' })).toHaveAttribute('aria-checked', 'true')
  await expect(drawnPages(sheet(page)).first().locator('canvas')).toBeVisible()
  await expect(drawnPages(sheet(page))).toHaveCount(11)
  await expect(reading).toContainText('1 / 11')
  await expect(reading).toContainText('Seite 1 von 11')

  // The pages take the keyboard: End leads to the last one.
  await sheet(page).getByRole('region', { name: 'Seiten des Dokuments' }).focus()
  await page.keyboard.press('End')
  await expect(reading).toContainText('11 / 11')

  // The zoom stands in the same bar, and the percentage sets it back.
  const zoom = controls.locator('[data-pdf-zoom]')
  await expect(zoom).toHaveText('100%')
  await controls.getByRole('button', { name: 'Vergrößern' }).click()
  await expect(zoom).toHaveText('125%')
  await zoom.click()
  await expect(zoom).toHaveText('100%')

  // The text read from the file is the other view; what steers the pages
  // goes with them.
  await sheet(page).getByRole('radio', { name: 'Text' }).click()
  await expect(view).toHaveAttribute('data-file-view', 'text')
  await expect(sheet(page).getByText('Demo-Auszug für die Ressourcen-Vorführung')).toBeVisible()
  await expect(controls).toBeHidden()
  const facts = sheet(page).locator('[data-file-facts]')
  await expect(facts.locator('[data-fact="kind"]')).toHaveText('PDF · 240 KB · 11 Seiten')
  await expect(facts.locator('[data-fact="knowledge"]')).toContainText('EU-Recht')

  // From file to file without a pause: the page stays alive, and the sheet
  // starts afresh on the pages of the file it shows.
  for (const file of ['AI-Act-Annex-III.pdf', 'Datenminimierung-KI.pdf', 'AI-Act-Annex-III.pdf']) {
    await row(page, file).locator('[data-list-name]').click()
  }
  await expect(sheet(page).getByRole('heading', { name: 'AI-Act-Annex-III.pdf' })).toBeVisible()
  await expect(view).toHaveAttribute('data-file-view', 'file')
  await expect(reading).toContainText('1 / 12')
  await expect(drawnPages(sheet(page)).first().locator('canvas')).toBeVisible()
  await expect(row(page, 'Datenminimierung-KI.pdf')).not.toHaveAttribute('aria-current', 'true')
})

test('a file whose original is not kept shows its text, says why, and what there is to know about it', async ({ page }) => {
  await open(page)
  await row(page, 'Demo-1.docx').locator('[data-list-name]').click()
  await expect(sheet(page).getByRole('heading', { name: 'Demo-1.docx' })).toBeVisible()
  await expect(sheet(page).locator('[data-file-view]')).toHaveAttribute('data-file-view', 'text')
  await expect(sheet(page).locator('[data-file-text-only]')).toContainText('Das Original ist nicht gespeichert')
  await expect(sheet(page).getByRole('radiogroup', { name: 'Ansicht der Datei' })).toHaveCount(0)
  await expect(sheet(page).getByText('Beispieltext für die Prompt-Library-Vorführung')).toBeVisible()

  // What there is to know about it, and its name for an order to copy.
  const facts = sheet(page).locator('[data-file-facts]')
  await expect(facts.locator('[data-file-call-name]')).toHaveText('@files:demo-1')
  await expect(facts.locator('[data-fact="place"]')).toHaveText('Eigene Dokumente')
  await expect(facts.locator('[data-fact="kind"]')).toHaveText('DOCX · 47 KB · 3 Seiten')
  await expect(facts.locator('[data-fact="knowledge"] [data-file-state]')).toHaveText('Nicht im Wissen')
  await facts.getByRole('button', { name: 'Kopieren' }).click()
  await expect(facts.getByRole('button', { name: 'Kopiert' })).toBeVisible()
  expect(await page.evaluate(() => (window as unknown as { copied?: string }).copied)).toBe('@files:demo-1')

  // Without an original there is nothing to save.
  await sheet(page).locator('[data-file-sheet-more]').click()
  await expect(page.getByRole('menuitem', { name: 'Kürzel ändern' })).toBeVisible()
  await expect(page.getByRole('menuitem', { name: 'Herunterladen' })).toHaveCount(0)
  await page.keyboard.press('Escape')
  await atRest(page)

  // Another row shows its file in the same sheet.
  await row(page, 'Demo-2.docx').locator('[data-list-name]').click()
  await expect(sheet(page).getByRole('heading', { name: 'Demo-2.docx' })).toBeVisible()
  await expect(row(page, 'Demo-1.docx')).not.toHaveAttribute('aria-current', 'true')
  await expect(row(page, 'Demo-2.docx')).toHaveAttribute('aria-current', 'true')

  // Escape closes the sheet, and the focus is back on the row it came from.
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(row(page, 'Demo-2.docx').locator('[data-list-name]')).toBeFocused()
})

test("the button at the sheet's head shows the file as large as the screen allows", async ({ page }) => {
  await open(page)
  await row(page, 'Demo-1.docx').locator('[data-list-name]').click()
  const button = sheet(page).locator('[data-file-large]')
  await expect(button).toHaveAccessibleName('Groß ansehen')
  await button.click()
  await expect(large(page)).toBeVisible()
  await expect(large(page).getByRole('heading', { name: 'Demo-1.docx' })).toBeVisible()
  await atRest(page)
  const box = await large(page).boundingBox()
  expect(Math.round(box?.width ?? 0)).toBe(1440 - 48)
  expect(Math.round(box?.height ?? 0)).toBe(900 - 48)

  // The text stands in a column to read; without an original there is
  // nothing to save.
  const column = await large(page).getByText('Beispieltext für die Prompt-Library-Vorführung').evaluate((node) => (
    node.closest('.inqtrix-file-measure')?.getBoundingClientRect().width ?? 0
  ))
  expect(column).toBe(736)
  await expect(large(page).getByRole('button', { name: 'Herunterladen' })).toHaveCount(0)

  // Escape returns to the sheet, with the focus on the button it came from.
  await page.keyboard.press('Escape')
  await expect(large(page)).toHaveCount(0)
  await expect(sheet(page)).toBeVisible()
  await expect(button).toBeFocused()
})

test('the large view shows the pages of a file beside a strip of all of them', async ({ browserName, page }) => {
  test.skip(browserName === 'firefox', NO_PDF_PAGES)
  await open(page)
  await row(page, 'Datenminimierung-KI.pdf').locator('[data-list-name]').click()
  await sheet(page).locator('[data-file-large]').click()
  await expect(large(page)).toBeVisible()
  await atRest(page)

  // A page is no wider than it reads well, however wide the screen.
  await expect(drawnPages(large(page)).first().locator('canvas')).toBeVisible()
  const pageWidth = await drawnPages(large(page)).first().evaluate((node) => node.getBoundingClientRect().width)
  expect(pageWidth).toBeGreaterThan(700)
  expect(pageWidth).toBeLessThanOrEqual(882)

  // The strip shows every page small and marks the one being read; a page
  // of the strip leads to its page.
  const strip = large(page).getByRole('navigation', { name: 'Alle Seiten' })
  const reading = large(page).locator('[data-file-controls] [data-pdf-pages]')
  await expect(strip.locator('[data-pdf-thumb]')).toHaveCount(11)
  await expect(strip.locator('[data-pdf-thumb="1"] canvas')).toBeVisible()
  await expect(strip.locator('[data-pdf-thumb="1"]')).toHaveAttribute('aria-current', 'page')
  await expect(reading).toContainText('1 / 11')
  await strip.getByRole('button', { exact: true, name: 'Seite 5' }).click()
  await expect(reading).toContainText('5 / 11')
  await expect(strip.locator('[data-pdf-thumb="5"]')).toHaveAttribute('aria-current', 'page')
  await expect(strip.locator('[data-pdf-thumb="1"]')).not.toHaveAttribute('aria-current', 'page')

  // The original can be saved from here; Escape returns to the sheet.
  await expect(large(page).getByRole('button', { name: 'Herunterladen' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(large(page)).toHaveCount(0)
  await expect(sheet(page).getByRole('heading', { name: 'Datenminimierung-KI.pdf' })).toBeVisible()
  await expect(drawnPages(sheet(page)).first().locator('canvas')).toBeVisible()
})

test('the sheet changes how its file is called, moves the file and deletes it after a question', async ({ page }) => {
  await open(page)
  await row(page, 'Demo-2.docx').locator('[data-list-name]').click()
  const facts = sheet(page).locator('[data-file-facts]')

  await facts.getByRole('button', { name: 'Ändern' }).click()
  const question = ask(page, 'Kürzel ändern')
  await expect(question.locator('[data-ask-field]')).toBeFocused()
  await expect(question.locator('[data-ask-field]')).toHaveValue('demo-2')
  await question.locator('[data-ask-field]').fill('entwurf')
  await question.locator('[data-ask-confirm]').click()
  await expect(facts.locator('[data-file-call-name]')).toHaveText('@files:entwurf')

  await sheet(page).locator('[data-file-sheet-more]').click()
  await page.getByRole('menuitem', { name: 'Verschieben' }).click()
  await page.getByRole('menuitem', { exact: true, name: 'Anbieter & Markt' }).click()
  await expect(facts.locator('[data-fact="place"]')).toHaveText('Anbieter & Markt')
  await atRest(page)

  await sheet(page).locator('[data-file-sheet-more]').click()
  await page.getByRole('menuitem', { name: 'Datei löschen' }).click()
  await expect(ask(page, 'Datei löschen?')).toContainText('Demo-2.docx')
  await ask(page, 'Datei löschen?').locator('[data-ask-confirm]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(row(page, 'Demo-2.docx')).toHaveCount(0)
  await expect(count(page)).toHaveText('58 Dateien')
})

test('the knowledge keeps its indexes, and the sheet of a file stays with the files', async ({ page }) => {
  await open(page)
  await row(page, 'Demo-1.docx').locator('[data-list-name]').click()
  await expect(sheet(page)).toBeVisible()
  await atRest(page)
  // Beside the sheet the page has less room: its switch stands below its name.
  const tops = await resources(page).evaluate((element) => ({
    name: element.querySelector('[data-page-head]')!.getBoundingClientRect().bottom,
    switch: [...element.querySelectorAll('[role="radiogroup"]')]
      .map((group) => group.getBoundingClientRect())
      .find((box) => box.width > 0)!.top,
  }))
  expect(tops.switch).toBeGreaterThanOrEqual(tops.name)

  // The other part of the page: what the agent can find, a card per index.
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  await expect(resources(page)).toHaveAttribute('data-resources-tab', 'knowledge')
  await expect(sheet(page)).toHaveCount(0)
  await expect(list(page)).toHaveCount(0)
  const indexes = resources(page).locator('[data-knowledge-card]')
  await expect(indexes).toHaveCount(2)
  // A card opens its index in a sheet of its own, beside the cards.
  await indexes.filter({ hasText: 'EU-Recht' }).click()
  const indexSheet = page.locator('[data-sheet="index"]')
  await expect(indexSheet.getByRole('button', { name: 'Dateien hinzufügen' })).toBeVisible()
  await expect(indexes).toHaveCount(2)
  await expect(sheet(page)).toHaveCount(0)
  // The sheet has come to rest: the switch of the page stands where it stays.
  await atRest(page)

  // Back to the files: the list stands as before, and no sheet comes back,
  // neither that of the file nor that of the index.
  await resources(page).getByRole('radio', { name: 'Dateien' }).click()
  await expect(resources(page)).toHaveAttribute('data-resources-tab', 'files')
  await expect(count(page)).toHaveText('59 Dateien')
  await expect(sheet(page)).toHaveCount(0)
  await expect(indexSheet).toHaveCount(0)
})

/** A file a person might choose or drop. */
const note = (name: string) => ({ buffer: Buffer.from('Ein Vermerk zur Sache.\n', 'utf8'), mimeType: 'text/plain', name })
/** Chooses files through the page's button, as a person does. */
async function choose(page: Page, files: ReturnType<typeof note>[]) {
  const [chooser] = await Promise.all([
    page.waitForEvent('filechooser'),
    resources(page).locator('[data-files-upload]').click(),
  ])
  await chooser.setFiles(files)
}

test('files chosen in a collection go into it', async ({ page }) => {
  await open(page)
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()
  await expect(rows(page)).toHaveCount(5)
  await choose(page, [note('notiz-eins.txt'), note('notiz-zwei.txt')])
  // No question: the open collection is where they go.
  await expect(rows(page)).toHaveCount(7)
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(count(page)).toHaveText('7 Dateien')
  // Its short name comes from its name and stands in its sheet.
  await row(page, 'notiz-eins.txt').locator('[data-list-name]').click()
  await expect(page.locator('[data-file-call-name]')).toHaveText('@files:notiz-eins')
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-file-call-name]')).toHaveCount(0)
  await expect(row(page, 'notiz-zwei.txt').locator('[data-file-state]')).toHaveAttribute('data-file-state', 'none')
  // They are files like the others: all files count them too.
  await path(page).getByRole('button', { name: 'Alle Dateien' }).click()
  await expect(count(page)).toHaveText('61 Dateien')
})

/** What the page offers once uploaded files are ready. */
const offer = (page: Page) => resources(page).locator('[data-upload-hint]')

test('uploaded files that are ready are offered to the knowledge, and the index chosen takes them in', async ({ page }) => {
  await open(page)
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()
  await expect(rows(page)).toHaveCount(5)
  await expect(offer(page)).toHaveCount(0)
  await choose(page, [note('notiz-eins.txt'), note('notiz-zwei.txt')])

  // The offer says how many files are ready and asks; it names no index,
  // because there are two.
  await expect(offer(page).locator('[data-upload-hint-ready]')).toHaveText('2 Dateien sind bereit.')
  await expect(offer(page).locator('[data-upload-hint-ask]')).toHaveText('Sollen sie ins Wissen, damit der Agent sie findet?')
  await expect(offer(page).getByRole('button')).toHaveText(['Später', 'Hinzufügen'])
  await atRest(page)
  // It stands between the groups and the list, as wide as the list.
  const stands = await resources(page).evaluate((element) => {
    const box = (selector: string) => element.querySelector(selector)!.getBoundingClientRect()
    const [cards, hint, list] = [box('[data-files-levels]'), box('[data-upload-hint]'), box('[data-files-list]')]
    return {
      below: hint.top - cards.bottom,
      left: Math.abs(hint.left - list.left),
      right: Math.abs(hint.right - list.right),
      toList: list.top - hint.bottom,
    }
  })
  expect(stands.below).toBeGreaterThanOrEqual(0)
  expect(stands.toList).toBeGreaterThanOrEqual(8)
  expect(stands.left).toBeLessThanOrEqual(0.5)
  expect(stands.right).toBeLessThanOrEqual(0.5)

  // The offer waits for its answer while a person is elsewhere in the app:
  // back with the files, it stands there again.
  await openView(page, 'Vorlagen')
  await expect(resources(page)).toHaveCount(0)
  await openView(page, 'Ressourcen')
  await expect(path(page)).toHaveText('Alle Dateien')
  await expect(offer(page).locator('[data-upload-hint-ready]')).toHaveText('2 Dateien sind bereit.')

  // "Hinzufügen" asks which index, with the menu of the selection's bar.
  await offer(page).locator('[data-upload-hint-add]').click()
  expect(await targets(page)).toEqual([
    { name: 'EU-Recht', off: false, says: '' },
    { name: 'Anbieter-Wissen', off: false, says: '' },
  ])
  await page.getByRole('menuitem', { name: 'EU-Recht' }).click()
  // The offer is answered; the rows say that the files are taken in, with a
  // line along each while that runs, and then the index.
  await expect(offer(page)).toHaveCount(0)
  const one = row(page, 'notiz-eins.txt')
  const two = row(page, 'notiz-zwei.txt')
  await expect(one.locator('[data-file-state]')).toHaveText('Wird aufgenommen')
  await expect(two.locator('[data-file-state]')).toHaveText('Wird aufgenommen')
  await expect(one).toHaveAttribute('data-progress', 'running')
  await expect(row(page, 'Demo-1.docx')).not.toHaveAttribute('data-progress', /.*/)
  await expect(one.locator('[data-file-state="in"]')).toHaveText('EU-Recht', { timeout: 10_000 })
  await expect(two.locator('[data-file-state="in"]')).toHaveText('EU-Recht')
  await expect(one).not.toHaveAttribute('data-progress', /.*/)
  await expect(offer(page)).toHaveCount(0)
})

test('"Später" puts the offer away; with one index the offer names it and adds at a press', async ({ page }) => {
  await open(page)
  // One index is left: the other is deleted from its sheet.
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  await resources(page).locator('[data-knowledge-card]').filter({ hasText: 'Anbieter-Wissen' }).click()
  const index = page.locator('[data-sheet="index"]')
  await index.locator('[data-index-more]').click()
  await page.getByRole('menuitem', { name: 'Index löschen' }).click()
  await ask(page, 'Index „Anbieter-Wissen“ löschen?').locator('[data-index-delete-confirm]').click()
  await expect(index).toHaveCount(0)
  await expect(resources(page).locator('[data-knowledge-card]')).toHaveCount(1)
  await atRest(page)
  await resources(page).getByRole('radio', { name: 'Dateien' }).click()
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()

  // One file: the offer speaks of one, and names the index.
  await choose(page, [note('notiz-eins.txt')])
  await expect(offer(page).locator('[data-upload-hint-ready]')).toHaveText('1 Datei ist bereit.')
  await expect(offer(page).locator('[data-upload-hint-ask]')).toHaveText('Soll sie ins Wissen „EU-Recht“, damit der Agent sie findet?')
  // "Später" puts it away, and the file stays outside the knowledge. An
  // offer that was answered does not come back with the page.
  await offer(page).locator('[data-upload-hint-later]').click()
  await expect(offer(page)).toHaveCount(0)
  await expect(row(page, 'notiz-eins.txt').locator('[data-file-state]')).toHaveText('Nicht im Wissen')
  await openView(page, 'Vorlagen')
  await expect(resources(page)).toHaveCount(0)
  await openView(page, 'Ressourcen')
  await expect(row(page, 'notiz-eins.txt')).toBeVisible()
  await expect(offer(page)).toHaveCount(0)
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()

  // The next upload is offered by itself, without the file put off.
  await choose(page, [note('notiz-zwei.txt')])
  await expect(offer(page).locator('[data-upload-hint-ready]')).toHaveText('1 Datei ist bereit.')
  await offer(page).locator('[data-upload-hint-add]').click()
  await expect(page.getByRole('menu')).toHaveCount(0)
  await expect(offer(page)).toHaveCount(0)
  await expect(row(page, 'notiz-zwei.txt').locator('[data-file-state="in"]')).toHaveText('EU-Recht', { timeout: 10_000 })
  await expect(row(page, 'notiz-eins.txt').locator('[data-file-state]')).toHaveText('Nicht im Wissen')
})

test('an upload that a person takes to the knowledge by another way needs no offer', async ({ page }) => {
  await open(page)
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()
  // Two uploads one after the other, unanswered: the offer counts both.
  await choose(page, [note('notiz-eins.txt')])
  await expect(offer(page).locator('[data-upload-hint-ready]')).toHaveText('1 Datei ist bereit.')
  await choose(page, [note('notiz-zwei.txt')])
  await expect(offer(page).locator('[data-upload-hint-ready]')).toHaveText('2 Dateien sind bereit.')
  // One of the two goes into an index from the bar: the offer counts the other.
  await row(page, 'notiz-eins.txt').getByRole('checkbox').click()
  await bar(page).locator('[data-selection-knowledge]').click()
  await page.getByRole('menuitem', { name: 'Anbieter-Wissen' }).click()
  await expect(offer(page).locator('[data-upload-hint-ready]')).toHaveText('1 Datei ist bereit.')
  // "Index erstellen" from the offer opens the sheet with the file chosen.
  await offer(page).locator('[data-upload-hint-add]').click()
  await page.getByRole('menuitem', { name: 'Index erstellen' }).click()
  const create = page.locator('[data-sheet="index"]')
  await expect(create.locator('[data-create-says-foot]')).toHaveText('1 Datei gewählt')
  await expect(create.locator('[data-choice-file]').filter({ hasText: 'notiz-zwei.txt' }).getByRole('checkbox')).toBeChecked()
})

test('an upload of which nothing is left to offer is done with: a file taken out of its index again is not offered', async ({ page }) => {
  await open(page)
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()
  await choose(page, [note('notiz-eins.txt')])
  await expect(offer(page).locator('[data-upload-hint-ready]')).toHaveText('1 Datei ist bereit.')
  // The file goes into an index from the bar; nothing is left to offer.
  const one = row(page, 'notiz-eins.txt')
  await one.getByRole('checkbox').click()
  await bar(page).locator('[data-selection-knowledge]').click()
  await page.getByRole('menuitem', { name: 'Anbieter-Wissen' }).click()
  await expect(offer(page)).toHaveCount(0)
  await expect(one.locator('[data-file-state="in"]')).toHaveText('Anbieter-Wissen', { timeout: 10_000 })

  // Taken out of the index in its sheet, the file is outside the knowledge
  // again, and the page does not ask about it a second time.
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  await resources(page).locator('[data-knowledge-card]').filter({ hasText: 'Anbieter-Wissen' }).click()
  const index = page.locator('[data-sheet="index"]')
  await index.locator('[data-index-file]').filter({ hasText: 'notiz-eins.txt' }).locator('[data-list-name]').click()
  await index.locator('[data-member-remove]').click()
  await expect(index.getByText('notiz-eins.txt')).toHaveCount(0)
  await atRest(page)
  await resources(page).getByRole('radio', { name: 'Dateien' }).click()
  await expect(row(page, 'notiz-eins.txt').locator('[data-file-state]')).toHaveText('Nicht im Wissen')
  await expect(offer(page)).toHaveCount(0)
})

test('where all files show, the page asks into which collection chosen files should go', async ({ page }) => {
  await open(page)
  await choose(page, [note('notiz-drei.txt')])
  const one = ask(page, 'Wohin mit der Datei?')
  // The question speaks of one file as of one.
  await expect(one).toContainText('Wähle, wohin diese soll.')
  await expect(one.locator('[data-place-target]')).toHaveCount(8)
  // A collection with groups tells itself from them; one without is called
  // by its name alone.
  await expect(one.locator('[data-place-target]').first()).toHaveText('Rechtliche Grundlagen · Ohne Gruppe')
  await expect(one.locator('[data-place-target]').last()).toHaveText('Eigene Dokumente')
  // Without an answer nothing is taken.
  await one.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(count(page)).toHaveText('59 Dateien')

  await choose(page, [note('notiz-vier.txt'), note('notiz-fuenf.txt')])
  const two = ask(page, 'Wohin mit 2 Dateien?')
  await expect(two).toContainText('Wähle, wohin diese sollen.')
  await two.getByRole('button', { name: 'Rechtliche Grundlagen · EU AI Act' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(count(page)).toHaveText('61 Dateien')
  await expect(row(page, 'notiz-vier.txt')).toContainText('Rechtliche Grundlagen / EU AI Act')
  await expect(row(page, 'notiz-fuenf.txt')).toContainText('Rechtliche Grundlagen / EU AI Act')
})

test('files dragged over the page: it says where they will go, and takes them', async ({ page }) => {
  await open(page)
  const dragged = await page.evaluateHandle(() => {
    const transfer = new DataTransfer()
    transfer.items.add(new File(['Ein Vermerk zur Sache.\n'], 'gezogen.txt', { type: 'text/plain' }))
    return transfer
  })
  const over = { dataTransfer: dragged }
  // The whole page is the field, its head included. Where all files show
  // it says that it will ask.
  const head = resources(page).locator('[data-page-head]')
  await head.dispatchEvent('dragenter', over)
  await expect(resources(page).getByText('Ablegen und Sammlung wählen')).toBeVisible()
  await head.dispatchEvent('dragleave', over)
  await expect(resources(page).getByText('Ablegen und Sammlung wählen')).toHaveCount(0)

  // In a collection it names the collection, and what is dropped lies there.
  await level(page, 'Eigene Dokumente').getByRole('button', { exact: true, name: 'Eigene Dokumente' }).click()
  await expect(rows(page)).toHaveCount(5)
  const field = resources(page).locator('[data-files-path]')
  await field.dispatchEvent('dragenter', over)
  await expect(resources(page).getByText('Ablegen in „Eigene Dokumente“')).toBeVisible()
  await field.dispatchEvent('dragover', over)
  await field.dispatchEvent('drop', over)
  await expect(resources(page).getByText('Ablegen in „Eigene Dokumente“')).toHaveCount(0)
  await expect(row(page, 'gezogen.txt')).toBeVisible()
  await expect(count(page)).toHaveText('6 Dateien')

  // The knowledge takes no files this way: no field shows, and what is
  // dropped there is not taken.
  await resources(page).getByRole('radio', { name: 'Wissen' }).click()
  const knowledge = resources(page).locator('[data-knowledge]')
  await knowledge.dispatchEvent('dragenter', over)
  await page.evaluate(() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))))
  await expect(resources(page).getByText(/Ablegen|Dateien hier ablegen/)).toHaveCount(0)
  await knowledge.dispatchEvent('drop', over)
  await resources(page).getByRole('radio', { name: 'Dateien' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(count(page)).toHaveText('6 Dateien')
  await expect(rows(page)).toHaveCount(6)
})

test('in a narrow window the page keeps one switch, the name and what the agent finds', async ({ page }) => {
  await open(page)
  await page.setViewportSize({ height: 844, width: 390 })
  await expect(resources(page).getByRole('radiogroup', { name: 'Bereich der Ressourcen' })).toHaveCount(1)
  await expect(list(page).getByRole('columnheader')).toHaveText(['Name', 'Im Wissen'])
  // The frame follows the window with the browser's next word on its width;
  // until it stands as the phone's, the list is narrower than it will be.
  await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
  await atRest(page)
  // The name has the room of the row: what a file says about itself takes
  // 160 px at the most. A longer word is cut short there and has the whole
  // cell, a shorter one stands whole: the row's menu stands in the file's
  // sheet and takes no room here.
  const widths = await row(page, 'Rechtsgutachten-Entwurf.docx').evaluate((element) => {
    const cells = [...element.children].filter((cell) => cell.getBoundingClientRect().width > 0)
    const state = element.querySelector('[data-file-state]')!
    const words = state.querySelector('[data-file-words]')!
    return {
      name: Math.round(cells[1].getBoundingClientRect().width),
      state: Math.round(cells[cells.length - 1].getBoundingClientRect().width),
      stateCut: words.scrollWidth > words.clientWidth,
      stateRoom: Math.round(state.getBoundingClientRect().width),
    }
  })
  expect(widths.state).toBeLessThanOrEqual(160)
  expect(widths.name).toBeGreaterThanOrEqual(134)
  expect(widths.stateCut).toBe(true)
  expect(widths.stateRoom).toBe(widths.state)
  const whole = row(page, 'Demo-1.docx').locator('[data-file-state="none"] [data-file-words]')
  await expect(whole).toHaveText('Nicht im Wissen')
  expect(await whole.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
  await row(page, 'Demo-1.docx').hover()
  await expect(moreOf(row(page, 'Demo-1.docx'))).toBeHidden()
  // The column holds the longer English words of that state as well.
  await chooseLanguage(page, 'EN')
  const english = page.locator('[data-files-list] [data-list-row]').filter({ hasText: 'Demo-1.docx' }).locator('[data-file-words]')
  await expect(english).toHaveText('Not in the knowledge')
  expect(await english.evaluate((element) => element.scrollWidth <= element.clientWidth)).toBe(true)
  await chooseLanguage(page, 'DE')
  await expect(whole).toHaveText('Nicht im Wissen')
  await expect(resources(page).getByRole('img', { name: 'Belegter Speicher' })).toHaveCount(0)
  await expect(resources(page).getByRole('button', { name: 'Dateien durchsuchen' })).toBeVisible()
  const upload = resources(page).locator('[data-files-upload]')
  await expect(upload).toHaveAccessibleName('Hochladen')
  expect(await upload.evaluate((element) => element.getBoundingClientRect().width)).toBeLessThan(48)
  // The collections stand two side by side.
  const lefts = await levels(page).evaluateAll((cards) => cards.map((card) => Math.round(card.getBoundingClientRect().left)))
  expect(new Set(lefts).size).toBe(2)
})

/** How the bar stands in its place: the room at both sides, whether its last
 * button lies inside it, and how wide the words of its actions are drawn. */
const barFit = (page: Page) => bar(page).evaluate((element) => {
  const place = element.parentElement!.getBoundingClientRect()
  const box = element.getBoundingClientRect()
  return {
    lastInside: element.lastElementChild!.getBoundingClientRect().right <= box.right + 0.5,
    left: box.left - place.left,
    over: element.scrollWidth - element.clientWidth,
    right: place.right - box.right,
    words: [...element.querySelectorAll('[data-selection-word]')].map((word) => Math.round(word.getBoundingClientRect().width)),
  }
})

test('in a narrow window the bar shows its actions as signs and stays inside its place', async ({ page }) => {
  await open(page)
  await row(page, 'Demo-1.docx').getByRole('checkbox').click()
  await atRest(page)
  // With room, a sign and a word each.
  const roomy = await barFit(page)
  expect(roomy.words).toHaveLength(3)
  expect(Math.min(...roomy.words)).toBeGreaterThan(40)

  await page.setViewportSize({ height: 844, width: 390 })
  await expect(page.locator('[data-frame-sidebar]')).toHaveCount(0)
  await atRest(page)
  // Every action keeps its name and is there to press.
  for (const name of ['Zum Wissen', 'Verschieben', 'Löschen', 'Auswahl aufheben']) {
    await expect(bar(page).getByRole('button', { name })).toBeVisible()
  }
  const narrow = await barFit(page)
  expect(Math.max(...narrow.words)).toBeLessThanOrEqual(1)
  expect(narrow.left).toBeGreaterThanOrEqual(15.5)
  expect(narrow.right).toBeGreaterThanOrEqual(15.5)
  expect(narrow.lastInside).toBe(true)
  expect(narrow.over).toBeLessThanOrEqual(0)
  // The menu of an action opens from its sign as from its word.
  await bar(page).getByRole('button', { name: 'Zum Wissen' }).click()
  await expect(page.getByRole('menuitem', { name: 'EU-Recht' })).toBeVisible()
})
