import { expect, test, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openAccountMenu, openView } from './demoApp'

// The question: in the Editor, is the sidebar the file area alone, from the
// corner to the account, with its own tools for what the frame's rows did
// before, and do the library's places stay one step away in the account's
// menu on every surface?

const DEMO_DOCUMENT = 'EU AI Act – Open-Source-Modelle.md'
const DEMO_FOLDER = 'Berichte'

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
  await expect(page.locator('[data-account-trigger]:visible')).toBeVisible()
  await enableDemoMode(page)
})

function fileArea(page: Page) {
  return page.getByRole('complementary', { name: 'Dokumente' }).filter({ visible: true })
}

function tool(page: Page, name: string) {
  return page.locator('[data-editor-tree-toolbar]:visible').getByRole('button', { exact: true, name })
}

const FOLDER_TOGGLE = new RegExp(`^Dateibaum (ein|aus)blenden: ${DEMO_FOLDER}$`)

function folder(page: Page) {
  return fileArea(page).getByRole('button', { name: FOLDER_TOGGLE })
}

/** The folder with what stands in it. */
function folderSection(page: Page) {
  return fileArea(page).locator('[data-editor-folder-id]').filter({ has: page.getByRole('button', { name: FOLDER_TOGGLE }) })
}

function rows(page: Page) {
  return fileArea(page).locator('[data-editor-document-id]')
}

test('in the Editor the sidebar is the file area alone and starts where the Agent Desk has its first row', async ({ page }) => {
  await openView(page, 'Agent Desk')
  const firstRow = await page.locator('[data-frame-areas]:visible button').first().boundingBox()
  expect(firstRow).not.toBeNull()

  await openView(page, 'Editor')
  await expect(page.locator('[data-frame-areas]')).toHaveCount(0)
  const sidebar = page.locator('[data-frame-sidebar]')
  for (const name of ['Neues Dokument', 'Ressourcen', 'Deep Research', 'Vorlagen']) {
    await expect(sidebar.getByRole('button', { exact: true, name }).filter({ hasText: name })).toHaveCount(0)
  }
  const toolbar = await page.locator('[data-editor-tree-toolbar]:visible').boundingBox()
  expect(toolbar).not.toBeNull()
  expect(toolbar!.y).toBe(firstRow!.y)
  expect(toolbar!.height).toBe(firstRow!.height)
  // Five tools of one size stand at the end of the row that names the area.
  const tools = await page.locator('[data-editor-tree-toolbar]:visible button').evaluateAll((buttons) => (
    buttons.map((button) => {
      const box = button.getBoundingClientRect()
      return { height: box.height, name: button.getAttribute('aria-label'), width: box.width }
    })
  ))
  expect(tools.map((entry) => entry.name)).toEqual([
    'Neues Dokument', 'Neuer Ordner', expect.stringMatching(/^Sortierung: /), 'Alle Ordner einklappen', 'Weitere Aktionen',
  ])
  expect(new Set(tools.map((entry) => `${entry.width}x${entry.height}`))).toEqual(new Set(['26x26']))
  await expect(fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT })).toBeVisible()
})

test('the places of the library open from the account in the Editor, which keeps its file area on their pages', async ({ page }) => {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  await expect(fileArea(page).getByRole('button', { pressed: true })).toHaveCount(1)
  await openAccountMenu(page)
  const tiles = page.locator('[data-account-place]')
  await expect(tiles).toHaveText(['Ressourcen', 'Deep Research', 'Vorlagen'])
  const boxes = await tiles.evaluateAll((items) => items.map((item) => {
    const box = item.getBoundingClientRect()
    return { top: box.top, width: Math.round(box.width) }
  }))
  expect(new Set(boxes.map((box) => box.top)).size).toBe(1)
  expect(new Set(boxes.map((box) => box.width)).size).toBe(1)
  // Left and right walk along the tiles, as they do along a switch.
  await tiles.nth(0).focus()
  await page.keyboard.press('ArrowRight')
  await expect(tiles.nth(1)).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await expect(tiles.nth(0)).toBeFocused()

  await tiles.nth(2).click()
  await expect(page.getByRole('menu')).toHaveCount(0)
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'prompt-library')
  await expect(page.locator('[data-editor-tree-toolbar]:visible')).toBeVisible()
  await expect(page.locator('[data-frame-areas]')).toHaveCount(0)
  // No document is open on a page, so the file area marks none.
  await expect(fileArea(page).getByRole('button', { pressed: true })).toHaveCount(0)

  await openAccountMenu(page)
  await expect(tiles.nth(2)).toHaveAttribute('aria-current', 'page')
  await expect(tiles.nth(0)).not.toHaveAttribute('aria-current', 'page')
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)

  // A document chosen in the file area leads back into the Editor.
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')
  await expect(fileArea(page).getByRole('button', { pressed: true })).toHaveCount(1)
})

test('the account offers the same places in the Agent Desk, beside the rows of its sidebar', async ({ page }) => {
  await openView(page, 'Agent Desk')
  await expect(page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Ressourcen' })).toBeVisible()
  await openAccountMenu(page)
  await expect(page.locator('[data-account-place]')).toHaveText(['Ressourcen', 'Deep Research', 'Vorlagen'])
  await page.locator('[data-account-place]').nth(0).click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'database')
  await expect(page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Ressourcen' })).toHaveAttribute('aria-current', 'page')
})

test('a new document lands beside the open one, in its folder, and is the open one then', async ({ page }) => {
  await openView(page, 'Editor')
  // The demo's document is pinned to the top and lives in the folder, which
  // therefore lists nothing of its own.
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  const section = folderSection(page)
  const inFolder = section.locator('[data-editor-document-id]')
  await expect(inFolder).toHaveCount(0)
  const before = await rows(page).count()

  await tool(page, 'Neues Dokument').click()
  await expect(rows(page)).toHaveCount(before + 1)
  await expect(inFolder).toHaveCount(1)
  await expect(inFolder.getByRole('button', { pressed: true })).toHaveCount(1)
  // The new one is open now: the next lands beside it.
  await tool(page, 'Neues Dokument').click()
  await expect(inFolder).toHaveCount(2)
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')
})

test('a new document takes the cursor, from the sidebar and from the corner, and what is typed lands in it', async ({ page }) => {
  await openView(page, 'Editor')
  const editable = page.getByRole('textbox', { name: 'Dokumentinhalt' }).filter({ visible: true })
  const cursorInEditor = () => page.evaluate(() => Boolean(document.activeElement?.closest('[aria-label="Dokumentinhalt"]')))

  await tool(page, 'Neues Dokument').click()
  await expect.poll(cursorInEditor).toBe(true)
  await page.keyboard.type('Aus der Leiste')
  await expect(editable).toContainText('Aus der Leiste')

  // On a phone the corner's row creates it, and the drawer is not in the way.
  await page.setViewportSize({ height: 844, width: 390 })
  await page.locator('[data-frame-corner]').getByRole('button', { exact: true, name: 'Neues Dokument' }).click()
  await expect.poll(cursorInEditor).toBe(true)
  await page.keyboard.type('Aus der Ecke')
  await expect(editable).toContainText('Aus der Ecke')
  await expect(page.locator('[data-editor-topbar-title]').filter({ visible: true })).toContainText('Unbenannt.md')
})

test('without a document the editor says so in one sentence with one action, and the inspector waits for the next document', async ({ page }) => {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).first().click()
  const inspectorTabs = page.getByRole('tab').filter({ visible: true })
  await expect(inspectorTabs.first()).toBeVisible()

  await fileArea(page).locator('[data-editor-document-id]').first().hover()
  await fileArea(page).getByRole('button', { exact: true, name: `Dokument löschen: ${DEMO_DOCUMENT}` }).first().click()
  await page.getByRole('dialog', { name: 'Dokument löschen?' }).getByRole('button', { exact: true, name: 'Löschen' }).click()

  const empty = page.locator('[data-editor-empty]')
  await expect(empty).toBeVisible()
  await expect(empty.locator('p')).toHaveText(['Kein Dokument geöffnet', 'Öffne ein Dokument aus der Dateiliste oder leg ein neues an.'])
  await expect(empty.getByRole('button')).toHaveText(['Neue Datei'])
  await expect(inspectorTabs).toHaveCount(0)
  await expect(page.locator('[aria-controls="editor-comments-panel"]').filter({ visible: true })).toHaveCount(0)
  // No head row stands empty above it: nothing in the view but the empty state.
  await expect(page.locator('[data-frame-view] header').filter({ visible: true })).toHaveCount(0)

  // The one action opens a document with the cursor in it, and the inspector
  // the person left open comes back with it.
  await empty.getByRole('button', { exact: true, name: 'Neue Datei' }).click()
  await expect(empty).toHaveCount(0)
  await expect(page.locator('[data-editor-topbar-title]').filter({ visible: true })).toContainText('Unbenannt.md')
  await expect.poll(() => page.evaluate(() => Boolean(document.activeElement?.closest('[aria-label="Dokumentinhalt"]')))).toBe(true)
  await expect(inspectorTabs.first()).toBeVisible()
})

test('the document header menu asks before it deletes the open document', async ({ page }) => {
  await openView(page, 'Editor')
  const document = fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).first()
  await document.click()
  const question = page.getByRole('dialog', { name: 'Dokument löschen?' })
  const headerMenu = page.getByRole('button', { exact: true, name: 'Weitere Dokumentaktionen' }).filter({ visible: true })

  await headerMenu.click()
  await page.getByRole('menuitem', { name: 'Dokument löschen' }).click()
  await expect(question).toContainText(`„${DEMO_DOCUMENT}“ wird gelöscht. Das lässt sich nicht rückgängig machen.`)
  await question.getByRole('button', { exact: true, name: 'Abbrechen' }).click()
  await expect(question).toHaveCount(0)
  await expect(document).toBeVisible()

  await headerMenu.click()
  await page.getByRole('menuitem', { name: 'Dokument löschen' }).click()
  await question.getByRole('button', { exact: true, name: 'Löschen' }).click()
  await expect(question).toHaveCount(0)
  await expect(fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT })).toHaveCount(0)
})

test('a document made from a folder\'s menu is named in the language of the surface', async ({ page }) => {
  await openView(page, 'Editor')
  await folder(page).click({ button: 'right' })
  await menu(page).getByRole('menuitem', { name: 'Neues Dokument' }).click()
  await expect(folderSection(page).locator('[data-editor-document-id]').filter({ hasText: 'Unbenannt.md' })).toHaveCount(1)
})

test('undo and redo in the toolbar wake up as soon as there is something to take back or to redo', async ({ page }) => {
  await openView(page, 'Editor')
  await tool(page, 'Neues Dokument').click()
  const editable = page.getByRole('textbox', { name: 'Dokumentinhalt' }).filter({ visible: true })
  const undo = page.getByRole('button', { exact: true, name: 'Rückgängig' }).filter({ visible: true })
  const redo = page.getByRole('button', { exact: true, name: 'Wiederholen' }).filter({ visible: true })
  await expect(undo).toBeDisabled()

  await editable.click()
  await page.keyboard.type('Ein Satz')
  await expect(undo).toBeEnabled()
  await expect(redo).toBeDisabled()

  await undo.click()
  await expect(editable).not.toContainText('Ein Satz')
  await expect(redo).toBeEnabled()
  await redo.click()
  await expect(editable).toContainText('Ein Satz')
})

test('the tools fold every folder, the browser keeps it, and "show open document" opens the way to it', async ({ page }) => {
  await openView(page, 'Editor')
  const section = folderSection(page)
  await folder(page).click({ button: 'right' })
  await page.getByRole('menuitem', { exact: true, name: 'Neues Dokument' }).click()
  const inFolder = section.locator('[data-editor-document-id]')
  await expect(inFolder).toHaveCount(1)
  await expect(folder(page)).toHaveAttribute('aria-expanded', 'true')

  await tool(page, 'Alle Ordner einklappen').click()
  await expect(folder(page)).toHaveAttribute('aria-expanded', 'false')
  await expect(inFolder).toHaveCount(0)
  await expect(tool(page, 'Alle Ordner ausklappen')).toBeVisible()

  // The file area is drawn anew when the surface comes back: it reads what
  // the browser kept.
  await openView(page, 'Agent Desk')
  await openView(page, 'Editor')
  await expect(folder(page)).toHaveAttribute('aria-expanded', 'false')
  expect(await page.evaluate(() => JSON.parse(window.localStorage.getItem('inqtrix.researchDesk.editorCollapsedFolders') ?? '[]').length)).toBe(1)

  await tool(page, 'Weitere Aktionen').click()
  await page.getByRole('menuitem', { exact: true, name: 'Offenes Dokument zeigen' }).click()
  await expect(folder(page)).toHaveAttribute('aria-expanded', 'true')
  await expect(inFolder).toHaveCount(1)
  await expect(inFolder.first()).toBeInViewport()
  await expect(tool(page, 'Alle Ordner einklappen')).toBeVisible()
})

test('the tree stands on columns of 16 px: arrow, icon and name, one column further per level, along a hairline', async ({ page }) => {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  // A document inside the folder and a second, empty folder.
  await tool(page, 'Neues Dokument').click()
  await expect(folderSection(page).locator('[data-editor-document-id]')).toHaveCount(1)
  await tool(page, 'Neuer Ordner').click()
  await expect(fileArea(page).locator('[data-editor-folder-empty]')).toHaveText('Leer')
  await page.mouse.move(700, 400)

  const tree = await fileArea(page).evaluate((area) => {
    const sidebar = document.querySelector('[data-frame-sidebar]')!.getBoundingClientRect().left
    const centre = (element: Element | null) => {
      const box = element!.getBoundingClientRect()
      return Math.round(box.left + box.width / 2 - sidebar)
    }
    const left = (element: Element | null) => Math.round(element!.getBoundingClientRect().left - sidebar)
    const height = (element: Element | null) => element!.getBoundingClientRect().height
    const folderToggle = area.querySelector('[data-editor-folder-id] [aria-expanded]')!
    const nested = area.querySelector('[data-explorer-branch] [data-editor-document-id]')!
    const pinned = area.querySelector('[data-editor-document-id]')!
    const branch = area.querySelector('[data-explorer-branch]')!
    const line = getComputedStyle(branch, '::before')
    const probe = document.body.appendChild(document.createElement('span'))
    probe.style.backgroundColor = 'var(--border)'
    const border = getComputedStyle(probe).backgroundColor
    probe.remove()
    const emptyText = document.createRange()
    emptyText.selectNodeContents(area.querySelector('[data-editor-folder-empty]')!)
    return {
      empty: Math.round(emptyText.getBoundingClientRect().left - sidebar),
      folder: {
        arrow: centre(folderToggle.querySelector('[data-explorer-arrow]')),
        height: height(folderToggle),
        icon: centre(folderToggle.querySelector('[data-explorer-icon]')),
        name: left(folderToggle.querySelector('[data-explorer-name]')),
        turned: getComputedStyle(folderToggle.querySelector('[data-explorer-arrow] svg')!).rotate,
      },
      line: {
        colour: line.backgroundColor === border,
        from: Math.round(branch.getBoundingClientRect().left + Number.parseFloat(line.left) - sidebar),
        width: line.width,
      },
      nested: {
        height: height(nested.querySelector('[data-explorer-cells]')!.parentElement),
        icon: centre(nested.querySelector('[data-explorer-icon]')),
        name: left(nested.querySelector('[data-explorer-name]')),
      },
      pinned: {
        icon: centre(pinned.querySelector('[data-explorer-icon]')),
        name: left(pinned.querySelector('[data-explorer-name]')),
      },
    }
  })
  expect(tree.folder).toEqual({ arrow: 20, height: 26, icon: 36, name: 52, turned: '90deg' })
  expect(tree.pinned).toEqual({ icon: 36, name: 52 })
  expect(tree.nested).toEqual({ height: 26, icon: 52, name: 68 })
  // The hairline runs beneath the folder's arrow; an empty folder says so
  // where its documents' names would stand.
  expect(tree.line).toEqual({ colour: true, from: 19, width: '1px' })
  expect(tree.empty).toBe(68)

  // Closed, the folder turns its arrow back and takes its rows and its line along.
  await folder(page).click()
  await expect(folder(page)).toHaveAttribute('aria-expanded', 'false')
  await expect.poll(() => folder(page).locator('[data-explorer-arrow] svg').evaluate((arrow) => getComputedStyle(arrow).rotate)).toBe('none')
  await expect(folderSection(page).locator('[data-explorer-branch]')).toHaveCount(0)
})

/** The demo's document open and a second one, new, in the folder. */
async function withADocumentInTheFolder(page: Page) {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  await tool(page, 'Neues Dokument').click()
  const inFolder = folderSection(page).locator('[data-editor-document-id]')
  await expect(inFolder).toHaveCount(1)
  await page.mouse.move(700, 400)
  return inFolder.first().locator('[data-explorer-cells]')
}

function menu(page: Page) {
  return page.locator('[data-pointer-menu]')
}

async function menuBox(page: Page) {
  await menu(page).evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)))
  const box = await menu(page).boundingBox()
  expect(box).not.toBeNull()
  return box!
}

test('a right click opens a row\'s menu at the pointer, a folder\'s button opens it at the button', async ({ page }) => {
  const row = await withADocumentInTheFolder(page)
  const rowBox = (await row.boundingBox())!
  const pointer = { x: Math.round(rowBox.x + 40), y: Math.round(rowBox.y + 10) }
  await page.mouse.click(pointer.x, pointer.y, { button: 'right' })
  await expect(menu(page)).toBeVisible()
  const atPointer = await menuBox(page)
  expect(Math.round(atPointer.x)).toBe(pointer.x)
  expect(Math.round(atPointer.y)).toBe(pointer.y + 2)
  await expect(menu(page).getByRole('menuitem')).toHaveText([
    'Öffnen', 'Dokument umbenennenF2', 'Dokument anheften', 'Dokument verschieben', 'Dokument löschenEntf',
  ])
  // Escape closes the menu and the focus stands on the row it belonged to.
  await page.keyboard.press('Escape')
  await expect(menu(page)).toHaveCount(0)
  await expect(row).toBeFocused()

  // The folder's own button opens the folder's menu under that button.
  await folder(page).hover()
  const more = folderSection(page).getByRole('button', { exact: true, name: `Optionen: ${DEMO_FOLDER}` })
  const moreBox = (await more.boundingBox())!
  await more.click()
  await expect(menu(page).getByRole('menuitem')).toHaveText(['Neues Dokument', 'Ordner umbenennenF2', 'Ordner löschenEntf'])
  const atButton = await menuBox(page)
  expect(Math.round(atButton.x)).toBe(Math.round(moreBox.x))
  expect(Math.round(atButton.y)).toBe(Math.round(moreBox.y + moreBox.height) + 2)
  await page.keyboard.press('Escape')
  await expect(menu(page)).toHaveCount(0)

  // A right click on the folder's row opens the same menu at the pointer.
  await folder(page).click({ button: 'right' })
  await expect(menu(page).getByRole('menuitem')).toHaveText(['Neues Dokument', 'Ordner umbenennenF2', 'Ordner löschenEntf'])
})

test('deleting asks first, from the menu and from the row\'s own button, and the folder says what happens to its documents', async ({ page }) => {
  const row = await withADocumentInTheFolder(page)
  const inFolder = folderSection(page).locator('[data-editor-document-id]')
  const question = page.getByRole('dialog', { name: 'Dokument löschen?' })

  await row.click({ button: 'right' })
  await menu(page).getByRole('menuitem', { name: 'Dokument löschen' }).click()
  await expect(question).toContainText('„Unbenannt.md“ wird gelöscht. Das lässt sich nicht rückgängig machen.')
  await question.getByRole('button', { exact: true, name: 'Abbrechen' }).click()
  await expect(question).toHaveCount(0)
  await expect(inFolder).toHaveCount(1)

  // The row's own button asks as well.
  await row.hover()
  await inFolder.getByRole('button', { exact: true, name: 'Dokument löschen: Unbenannt.md' }).click()
  await expect(question).toBeVisible()
  await expect(inFolder).toHaveCount(1)
  await question.getByRole('button', { exact: true, name: 'Löschen' }).click()
  await expect(question).toHaveCount(0)
  await expect(inFolder).toHaveCount(0)

  // A folder's documents stay; the question says so before the folder goes.
  await folder(page).click({ button: 'right' })
  await menu(page).getByRole('menuitem', { name: 'Ordner löschen' }).click()
  const folderQuestion = page.getByRole('dialog', { name: 'Ordner löschen?' })
  await expect(folderQuestion).toContainText(`„${DEMO_FOLDER}“ wird gelöscht. Die Dokumente darin bleiben erhalten und stehen danach ohne Ordner.`)
  await folderQuestion.getByRole('button', { exact: true, name: 'Löschen' }).click()
  await expect(folder(page)).toHaveCount(0)
  await expect(fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT })).toBeVisible()
})

test('the menu moves a document out of its folder and into one', async ({ page }) => {
  const row = await withADocumentInTheFolder(page)
  const inFolder = folderSection(page).locator('[data-editor-document-id]')
  const loose = fileArea(page).locator('[data-editor-folder-id="__ungrouped__"] [data-editor-document-id]')
  await expect(loose).toHaveCount(0)

  await row.click({ button: 'right' })
  await menu(page).getByRole('menuitem', { name: 'Dokument verschieben' }).click()
  await page.getByRole('menuitem', { exact: true, name: 'Ohne Ordner' }).click()
  await expect(inFolder).toHaveCount(0)
  await expect(loose).toHaveCount(1)

  await loose.first().locator('[data-explorer-cells]').click({ button: 'right' })
  await menu(page).getByRole('menuitem', { name: 'Dokument verschieben' }).click()
  await page.getByRole('menuitem', { exact: true, name: DEMO_FOLDER }).click()
  await expect(loose).toHaveCount(0)
  await expect(inFolder).toHaveCount(1)
})

test('the keyboard walks the tree, opens and closes a folder, renames, asks to delete and opens the menu at the row', async ({ page }) => {
  const row = await withADocumentInTheFolder(page)
  const pinned = fileArea(page).locator('[data-editor-document-id]').first().locator('[data-explorer-cells]')

  await pinned.focus()
  await page.keyboard.press('ArrowDown')
  await expect(folder(page)).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await expect(row).toBeFocused()
  // Left steps from a document to its folder, then closes the folder.
  await page.keyboard.press('ArrowLeft')
  await expect(folder(page)).toBeFocused()
  await page.keyboard.press('ArrowLeft')
  await expect(folder(page)).toHaveAttribute('aria-expanded', 'false')
  // Right opens it, and once more steps into it.
  await page.keyboard.press('ArrowRight')
  await expect(folder(page)).toHaveAttribute('aria-expanded', 'true')
  await page.keyboard.press('ArrowRight')
  await expect(row).toBeFocused()
  await page.keyboard.press('Home')
  await expect(pinned).toBeFocused()
  await page.keyboard.press('End')
  await expect(row).toBeFocused()

  // F2 renames in place; Escape leaves the name as it was.
  await page.keyboard.press('F2')
  const field = fileArea(page).getByRole('textbox', { name: 'Dokument umbenennen' })
  await expect(field).toBeFocused()
  await expect(field).toHaveValue('Unbenannt.md')
  await page.keyboard.press('Escape')
  await expect(field).toHaveCount(0)

  // Delete asks; the menu key opens the row's menu under the row.
  await row.focus()
  await page.keyboard.press('Delete')
  const question = page.getByRole('dialog', { name: 'Dokument löschen?' })
  await expect(question).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(question).toHaveCount(0)

  await row.focus()
  const rowBox = (await row.boundingBox())!
  await page.keyboard.press('Shift+F10')
  await expect(menu(page)).toBeVisible()
  const underRow = await menuBox(page)
  expect(Math.round(underRow.x)).toBe(Math.round(rowBox.x))
  expect(Math.round(underRow.y)).toBe(Math.round(rowBox.y + rowBox.height) + 2)
  await page.keyboard.press('Escape')
  await expect(row).toBeFocused()
})

test('the file area ends with the account: no quota card stands below the tree', async ({ page }) => {
  await openView(page, 'Editor')
  await expect(fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT })).toBeVisible()
  await expect(page.locator('[data-frame-sidebar]')).not.toContainText('LLM-Tokens')
  const area = await fileArea(page).boundingBox()
  const account = await page.locator('[data-frame-account]:visible').boundingBox()
  expect(Math.round(area!.y + area!.height)).toBe(Math.round(account!.y))
})

function outline(page: Page) {
  return fileArea(page).getByRole('region', { name: 'Gliederung' })
}

function outlineEntries(page: Page) {
  return outline(page).locator('[data-editor-outline-entry]')
}

/** The open document's text as the Editor shows it. */
function liveText(page: Page) {
  return page.getByRole('textbox', { exact: true, name: 'Dokumentinhalt' })
}

/** The headings of the open document's text: level and words, in reading
 * order. The heading the caret is in shows its Markdown marks; they are not
 * its words. */
async function headingsOfTheText(page: Page) {
  return liveText(page).locator('h1, h2, h3, h4, h5, h6').evaluateAll((headings) => headings
    .map((heading) => ({
      level: Number(heading.tagName.slice(1)),
      text: (heading.textContent ?? '').replace(/^#{1,6}\s+/, '').trim(),
    }))
    .filter((heading) => heading.text))
}

/** Switches between the text and its Markdown source. */
async function showAs(page: Page, view: 'Live' | 'Quelltext') {
  const entry = page.getByRole('menuitem', { exact: true, name: view })
  // Right after a switch the new view takes the focus once, which closes a
  // menu opened in that moment: open it again then.
  await expect(async () => {
    if (!await entry.isVisible()) await page.locator('[data-editor-topbar-overflow]:visible').click()
    await entry.click({ timeout: 2_000 })
  }).toPass()
}

/** How far a heading of the text stands below the top of the text's window. */
async function belowTheTop(page: Page, index: number) {
  return liveText(page).evaluate((text, at) => {
    const heading = [...text.querySelectorAll('h1, h2, h3, h4, h5, h6')]
      .filter((element) => (element.textContent ?? '').trim())[at]
    let scroller: Element | null = text.parentElement
    while (scroller && !(/(auto|scroll)/.test(getComputedStyle(scroller).overflowY) && scroller.scrollHeight > scroller.clientHeight)) {
      scroller = scroller.parentElement
    }
    return heading.getBoundingClientRect().top - (scroller?.getBoundingClientRect().top ?? 0)
  }, index)
}

/** How far the text is rolled from its start, and how far it can still roll. */
async function rolling(page: Page) {
  return liveText(page).evaluate((text) => {
    let scroller: Element | null = text.parentElement
    while (scroller && !(/(auto|scroll)/.test(getComputedStyle(scroller).overflowY) && scroller.scrollHeight > scroller.clientHeight)) {
      scroller = scroller.parentElement
    }
    return scroller
      ? { left: scroller.scrollHeight - scroller.clientHeight - scroller.scrollTop, top: scroller.scrollTop }
      : { left: 0, top: 0 }
  })
}

/** Turns the wheel over the text and waits until the text stands still: a
 * browser may take a long turn in steps, or glide. */
async function turnTheWheel(page: Page, by: number) {
  await page.mouse.wheel(0, by)
  let last = Number.NaN
  await expect.poll(async () => {
    const now = (await rolling(page)).top
    const still = now === last
    last = now
    return still
  }, { intervals: [80] }).toBe(true)
}

/** Rolls the text by hand to its start or its end. */
async function rollToThe(page: Page, edge: 'end' | 'start') {
  for (let turn = 0; turn < 60; turn += 1) {
    const { left, top } = await rolling(page)
    if (edge === 'start' ? top === 0 : left <= 1) return
    await turnTheWheel(page, edge === 'start' ? -4_000 : 4_000)
  }
  throw new Error(`The text did not reach its ${edge}`)
}

/** Where an element's words start. */
function wordsLeft(element: Element) {
  const range = document.createRange()
  range.selectNodeContents(element)
  return range.getBoundingClientRect().left
}

/** Puts the pointer over the text, where the wheel rolls it. */
async function pointAtTheText(page: Page) {
  const box = (await liveText(page).boundingBox())!
  await page.mouse.move(box.x + 80, 400)
}

test('the outline lists the open document\'s headings by level at the foot of the file area and takes at most 38 % of it', async ({ page }) => {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  await expect(liveText(page)).toBeVisible()
  const headings = await headingsOfTheText(page)
  expect(headings.length).toBeGreaterThan(20)
  await expect(outlineEntries(page)).toHaveText(headings.map((heading) => heading.text))

  // One step to the right per level, counted from the highest level in use.
  const top = Math.min(...headings.map((heading) => heading.level))
  const lefts = await outlineEntries(page).evaluateAll((entries) => entries
    .map((entry) => entry.firstElementChild!.getBoundingClientRect().left))
  const first = lefts[headings.findIndex((heading) => heading.level === top)]
  lefts.forEach((left, index) => expect(left - first, headings[index].text).toBe((headings[index].level - top) * 12))
  // The first level and the outline's own name stand in the column of the
  // area's labels.
  const label = await page.locator('[data-editor-tree-toolbar]:visible p').evaluate(wordsLeft)
  expect(first).toBe(label)
  expect(await outline(page).locator('[data-editor-outline-toggle]').evaluate(wordsLeft)).toBe(label)
  await expect(outlineEntries(page).first()).toHaveCSS('height', '26px')

  // Below the tree, down to the account, with its share of the area and no
  // more: what does not fit rolls inside the outline.
  const area = (await fileArea(page).boundingBox())!
  const box = (await outline(page).boundingBox())!
  expect(Math.round(box.y + box.height)).toBe(Math.round(area.y + area.height))
  expect(Math.abs(box.height - area.height * 0.38)).toBeLessThanOrEqual(1)
  const lastRow = (await fileArea(page).locator('[data-explorer-cells]').last().boundingBox())!
  expect(lastRow.y + lastRow.height).toBeLessThanOrEqual(box.y + 0.5)
  await expect(outlineEntries(page).first()).toBeInViewport()
  await expect(outlineEntries(page).last()).not.toBeInViewport()
  await outlineEntries(page).last().scrollIntoViewIfNeeded()
  await expect(outlineEntries(page).last()).toBeInViewport()
  expect((await outline(page).boundingBox())!.height).toBe(box.height)
})

test('a click in the outline rolls the text to the heading and marks it; rolling the text moves the mark, and a long outline follows', async ({ page }) => {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  const marked = outline(page).locator('[aria-current="location"]')
  await expect(outlineEntries(page).first()).toHaveAttribute('aria-current', 'location')
  await expect(marked).toHaveCount(1)
  await expect(outlineEntries(page).first()).toHaveCSS('font-weight', '500')
  await expect(outlineEntries(page).nth(1)).toHaveCSS('font-weight', '400')

  // A heading in the middle comes to the top of the text's window, with a
  // little air above it.
  await outlineEntries(page).nth(2).click()
  await expect.poll(() => belowTheTop(page, 2)).toBeLessThanOrEqual(24)
  expect(await belowTheTop(page, 2)).toBeGreaterThanOrEqual(0)
  await expect(outlineEntries(page).nth(2)).toHaveAttribute('aria-current', 'location')
  await expect(marked).toHaveCount(1)
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')

  // Rolling the text by hand moves the mark: back to the start,
  await pointAtTheText(page)
  await rollToThe(page, 'start')
  await expect(outlineEntries(page).first()).toHaveAttribute('aria-current', 'location')
  // down to the next heading,
  for (let turn = 0; turn < 10 && await belowTheTop(page, 1) > 24; turn += 1) {
    await turnTheWheel(page, Math.ceil(await belowTheTop(page, 1)))
  }
  await expect(outlineEntries(page).nth(1)).toHaveAttribute('aria-current', 'location')
  // and to the end, where the outline has rolled the mark into sight.
  await rollToThe(page, 'end')
  await expect.poll(() => outlineEntries(page).evaluateAll((entries) => entries
    .findIndex((entry) => entry.getAttribute('aria-current') === 'location'))).toBeGreaterThan(20)
  await expect(marked).toHaveCount(1)
  await expect(marked).toBeInViewport()
})

test('a heading too near the end to reach the top is the marked one after a jump, until the text is moved by hand', async ({ page }) => {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  await tool(page, 'Neues Dokument').click()
  await expect(outline(page).locator('[data-editor-outline-empty]')).toBeVisible()
  await liveText(page).click()
  await page.keyboard.type('# Anfang')
  for (let line = 0; line < 45; line += 1) {
    await page.keyboard.press('Enter')
    await page.keyboard.type(`Zeile ${line}`)
  }
  await page.keyboard.press('Enter')
  await page.keyboard.type('## Ende')
  await expect(outlineEntries(page)).toHaveText(['Anfang', 'Ende'])
  // The caret is at the end, the start has left the window: a reader is
  // still under "Anfang".
  await expect(outlineEntries(page).first()).toHaveAttribute('aria-current', 'location')

  await outlineEntries(page).nth(1).click()
  await expect(outlineEntries(page).nth(1)).toHaveAttribute('aria-current', 'location')
  expect(await belowTheTop(page, 1)).toBeGreaterThan(24)
  await pointAtTheText(page)
  await page.mouse.wheel(0, -30)
  await expect(outlineEntries(page).first()).toHaveAttribute('aria-current', 'location')
})

test('the outline follows the text: none without headings, a new heading at once, and no outline without an open text', async ({ page }) => {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  await expect(outlineEntries(page).first()).toBeVisible()

  await tool(page, 'Neues Dokument').click()
  await expect(outline(page).locator('[data-editor-outline-empty]')).toHaveText('Keine Überschriften')
  await expect(outlineEntries(page)).toHaveCount(0)
  await liveText(page).click()
  await page.keyboard.type('# Lage')
  await page.keyboard.press('Enter')
  await page.keyboard.type('Ein Satz.')
  await page.keyboard.press('Enter')
  await page.keyboard.type('## Ausblick')
  await expect(outlineEntries(page)).toHaveText(['Lage', 'Ausblick'])
  await expect(outline(page).locator('[data-editor-outline-empty]')).toHaveCount(0)
  await page.keyboard.type(' und Risiken')
  await expect(outlineEntries(page)).toHaveText(['Lage', 'Ausblick und Risiken'])

  // In the Markdown source the text is not on the page: no outline.
  await showAs(page, 'Quelltext')
  await expect(outline(page)).toHaveCount(0)
  await showAs(page, 'Live')
  await expect(outlineEntries(page)).toHaveText(['Lage', 'Ausblick und Risiken'])

  // On a page of the library no document is open.
  await openAccountMenu(page)
  await page.locator('[data-account-place]').nth(0).click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'database')
  await expect(fileArea(page)).toBeVisible()
  await expect(outline(page)).toHaveCount(0)
})

test('the outline folds away, the browser keeps it, and the keyboard walks its entries', async ({ page }) => {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  const toggle = outline(page).getByRole('button', { exact: true, name: 'Gliederung' })
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await expect(toggle).toHaveCSS('height', '26px')

  await outlineEntries(page).first().focus()
  await page.keyboard.press('ArrowDown')
  await expect(outlineEntries(page).nth(1)).toBeFocused()
  await page.keyboard.press('End')
  await expect(outlineEntries(page).last()).toBeFocused()
  await page.keyboard.press('Home')
  await expect(outlineEntries(page).first()).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('ArrowUp')
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Enter')
  await expect(outlineEntries(page).nth(2)).toHaveAttribute('aria-current', 'location')
  await expect.poll(() => belowTheTop(page, 2)).toBeLessThanOrEqual(24)

  await toggle.click()
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(outlineEntries(page)).toHaveCount(0)
  expect((await outline(page).boundingBox())!.height).toBeLessThanOrEqual(27)

  // The file area is drawn anew when the surface comes back: it reads what
  // the browser kept.
  expect(await page.evaluate(() => window.localStorage.getItem('inqtrix.researchDesk.editorOutlineCollapsed'))).toBe('1')
  await openView(page, 'Agent Desk')
  await openView(page, 'Editor')
  await expect(outline(page).getByRole('button', { exact: true, name: 'Gliederung' })).toHaveAttribute('aria-expanded', 'false')
  await expect(outlineEntries(page)).toHaveCount(0)
  await outline(page).getByRole('button', { exact: true, name: 'Gliederung' }).click()
  await expect(outlineEntries(page).first()).toBeVisible()
  expect(await page.evaluate(() => window.localStorage.getItem('inqtrix.researchDesk.editorOutlineCollapsed'))).toBeNull()
})

test('in the phone\'s drawer a jump from the outline closes the drawer over the text', async ({ page }) => {
  await openView(page, 'Editor')
  await fileArea(page).getByRole('button', { exact: true, name: DEMO_DOCUMENT }).click()
  await expect(outlineEntries(page).first()).toBeVisible()
  await page.setViewportSize({ height: 844, width: 390 })
  await page.locator('[data-frame-corner] button').first().click()
  const drawer = page.locator('[data-frame-drawer]')
  await drawer.getByRole('region', { name: 'Gliederung' }).locator('[data-editor-outline-entry]').nth(2).click()
  await expect(drawer).toHaveCount(0)
  await expect.poll(() => belowTheTop(page, 2)).toBeLessThanOrEqual(24)
})
