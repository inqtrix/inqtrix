import { expect, test, type Page } from '@playwright/test'

import { adminWindow, enableDemoMode, installBackendFreeDiscoveryRoutes, openAdmin } from './demoApp'

// The question: are the workspaces of the administration a list like every
// other list of the app, and does a workspace, which has content of its own,
// open in a sheet at the window's end, where an administrator sees its
// members, changes a role right under a member's row, adds and removes
// people, renames and deletes the workspace, without the window closing or
// the list going away?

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
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openAdmin(page, 'Arbeitsbereiche')
})

const list = (page: Page) => adminWindow(page).locator('[data-admin-workspaces-list]')
const row = (page: Page, name: string) => list(page).locator('[data-list-row]').filter({ hasText: name })
const sheet = (page: Page) => adminWindow(page).locator('[data-sheet="workspace"]')
const members = (page: Page) => sheet(page).locator('[data-workspace-members]')
const member = (page: Page, name: string) => members(page).locator('[data-list-row]').filter({ hasText: name })
const detail = (page: Page) => members(page).locator('[data-list-expansion]')
const search = (page: Page) => sheet(page).getByRole('searchbox', { name: 'Person suchen' })
const matches = (page: Page) => sheet(page).locator('[data-workspace-add-matches] [data-list-row]')
const open = async (page: Page, name: string) => {
  await row(page, name).locator('[data-list-name]').click()
  await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText(name)
}
const sheetAtRest = (page: Page) => adminWindow(page).evaluate((element) => Promise.all(
  element.getAnimations({ subtree: true }).map((animation) => animation.finished.catch(() => undefined)),
))

test('the workspaces are a list: a row says which workspace and how many people work in it', async ({ page }) => {
  await expect(list(page).getByRole('columnheader')).toHaveText(['Arbeitsbereich', 'Mitglieder'])
  await expect(list(page).locator('[data-list-title]')).toHaveText(['Default workspace', 'Research Team', 'Legal'])
  await expect(list(page).locator('[data-workspace-count]')).toHaveText(['2', '4', '2'])
  // Closed, nothing of a workspace is in reach: no picker, no field, no
  // sheet. A row that opens a sheet carries no sign of opening in place.
  await expect(adminWindow(page).getByRole('combobox')).toHaveCount(0)
  await expect(adminWindow(page).getByRole('searchbox')).toHaveCount(0)
  await expect(list(page).locator('[data-list-chevron]')).toHaveCount(0)
  await expect(sheet(page)).toHaveCount(0)
  await expect(adminWindow(page).locator('table')).toHaveCount(0)
})

test('a row opens its workspace in a sheet at the window\'s end, beside the list', async ({ page }) => {
  await open(page, 'Research Team')
  await expect(row(page, 'Research Team')).toHaveAttribute('aria-current', 'true')
  // The members in the order of their names, each with its role.
  await expect(members(page).getByRole('columnheader')).toHaveText(['Mitglied', 'Rolle'])
  await expect(members(page).locator('[data-list-row] [data-list-title]'))
    .toHaveText(['Mara Lindqvist', 'Olga Owner · Du', 'Paul Henning', 'Tomas Berg'])
  await expect(members(page).locator('[data-member-role]')).toHaveText(['Bearbeiter', 'Eigentümer', 'Betrachter', 'Kommentator'])
  await expect(member(page, 'Paul Henning').locator('[data-list-detail]')).toHaveText('paul.henning@example.com')
  await sheetAtRest(page)
  // The sheet is part of the window: it ends where the window ends, as high
  // as the window's main part, on the window's ground, and the list stays
  // in use beside it. Its head is the window's head again: both titles on
  // one line, no line below either, and what follows begins on one line.
  const place = await sheet(page).evaluate((element) => {
    const box = element.getBoundingClientRect()
    const window = element.closest('[data-window]')!
    const frame = window.getBoundingClientRect()
    const beside = window.querySelector('.inqtrix-sheet-beside')!
    const listBox = window.querySelector('[data-admin-workspaces-list]')!.getBoundingClientRect()
    const middle = (node: Element) => {
      const rect = node.getBoundingClientRect()
      return rect.top + rect.height / 2
    }
    const head = element.querySelector('.inqtrix-sheet-head')!
    return {
      endsAtTheWindow: Math.abs(Math.round(frame.right - box.right)) <= 1,
      ground: getComputedStyle(element).backgroundColor === getComputedStyle(window).backgroundColor,
      heads: Math.round(head.getBoundingClientRect().height - beside.querySelector('.inqtrix-window-head')!.getBoundingClientRect().height),
      lineBelowTheHead: getComputedStyle(head).borderBottomWidth,
      listBeside: listBox.right <= box.left + 1 && listBox.width > 200,
      startsOnOneLine: Math.round(
        element.querySelector('[data-workspace-add] h3')!.getBoundingClientRect().top
          - beside.querySelector('[data-section-intro] p')!.getBoundingClientRect().top,
      ),
      tall: Math.abs(Math.round(frame.bottom - box.bottom)) <= 1,
      titles: Math.round(middle(element.querySelector('h2')!) - middle(beside.querySelector('h2')!)),
    }
  })
  expect(place).toEqual({
    endsAtTheWindow: true,
    ground: true,
    heads: 0,
    lineBelowTheHead: '0px',
    listBeside: true,
    startsOnOneLine: 0,
    tall: true,
    titles: 0,
  })
  // One way out shows, at the window's end: the sheet's. The window's own
  // stands back until the sheet is gone.
  await expect(sheet(page).locator('[data-sheet-close]')).toBeVisible()
  await expect(adminWindow(page).locator('.inqtrix-sheet-beside [data-window-dismiss]')).toBeHidden()

  // Another row shows its workspace in the same sheet.
  await open(page, 'Legal')
  await expect(sheet(page)).toHaveCount(1)
  await expect(row(page, 'Research Team')).not.toHaveAttribute('aria-current', 'true')
  await expect(members(page).locator('[data-list-row] [data-list-title]')).toHaveText(['Ines Adesina', 'Mara Lindqvist'])

  // The cross closes the sheet; the window's way out is back, at its spot.
  const cross = await sheet(page).locator('[data-sheet-close]').boundingBox()
  await sheet(page).locator('[data-sheet-close]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(adminWindow(page)).toBeVisible()
  const dismiss = adminWindow(page).locator('.inqtrix-sheet-beside [data-window-dismiss]').getByRole('button')
  await expect(dismiss).toBeVisible()
  const windowCross = await dismiss.boundingBox()
  expect({ x: Math.round(windowCross!.x - cross!.x), y: Math.round(windowCross!.y - cross!.y) }).toEqual({ x: 0, y: 0 })
})

test('Escape closes the sheet first, wherever in the window it is pressed, and the window after it', async ({ page }) => {
  await open(page, 'Research Team')
  // Pressed in the sheet.
  await search(page).focus()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(adminWindow(page)).toBeVisible()
  // The keyboard is back on the row the sheet came from.
  await expect(row(page, 'Research Team').locator('[data-list-name]')).toBeFocused()

  // Pressed beside the sheet, in the window's list of sections.
  await open(page, 'Legal')
  await adminWindow(page).locator('[data-settings-entry="admin-workspaces"]').focus()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(adminWindow(page)).toBeVisible()

  // A menu of the sheet takes the key before the sheet does.
  await open(page, 'Legal')
  await member(page, 'Mara Lindqvist').locator('[data-list-name]').click()
  await detail(page).getByRole('combobox', { name: 'Rolle: Mara Lindqvist' }).click()
  await expect(page.getByRole('option', { name: 'Bearbeiter' })).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.getByRole('option')).toHaveCount(0)
  await expect(sheet(page)).toHaveCount(1)
  // A query in the search is cleared by the key and spends it.
  await search(page).fill('ol')
  await page.keyboard.press('Escape')
  await expect(search(page)).toHaveValue('')
  await expect(sheet(page)).toHaveCount(1)
  // A dialog over the window takes the key wherever it lands, on the page
  // itself too: the sheet under it stays.
  await sheet(page).locator('[data-workspace-more]').click()
  await page.getByRole('menuitem', { name: 'Umbenennen' }).click()
  const rename = page.getByRole('dialog', { name: 'Arbeitsbereich umbenennen' })
  await expect(rename.getByRole('textbox')).toBeFocused()
  await page.evaluate(() => {
    document.body.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, key: 'Escape' }))
  })
  await expect(rename).toHaveCount(0)
  await expect(sheet(page)).toHaveCount(1)
  // The keyboard is back on the menu's button: its entry is gone by then.
  await expect(sheet(page).locator('[data-workspace-more]')).toBeFocused()

  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(adminWindow(page)).toBeVisible()
  // Nothing else is open: now the key closes the window.
  await page.keyboard.press('Escape')
  await expect(adminWindow(page)).toHaveCount(0)
})

test('a member\'s row opens in place: the role changes there, and the row follows', async ({ page }) => {
  await open(page, 'Research Team')
  // Closed, a member's row holds nothing to mis-click.
  await expect(members(page).getByRole('combobox')).toHaveCount(0)
  const name = member(page, 'Tomas Berg').locator('[data-list-name]')
  await expect(name).toHaveAttribute('aria-expanded', 'false')
  await name.click()
  await expect(name).toHaveAttribute('aria-expanded', 'true')
  await expect(detail(page)).toHaveCount(1)
  await expect(detail(page).locator('[data-member-detail]')).toHaveAttribute('id', await name.getAttribute('aria-controls') as string)
  await detail(page).getByRole('combobox', { name: 'Rolle: Tomas Berg' }).click()
  await expect(page.getByRole('option')).toHaveText(['Betrachter', 'Kommentator', 'Bearbeiter', 'Eigentümer'])
  await page.getByRole('option', { name: 'Bearbeiter' }).click()
  await expect(member(page, 'Tomas Berg').locator('[data-member-role]')).toHaveText('Bearbeiter')
  // The row stays open while its member changes; another row takes its place.
  await expect(name).toHaveAttribute('aria-expanded', 'true')
  await member(page, 'Mara Lindqvist').locator('[data-list-name]').click()
  await expect(detail(page)).toHaveCount(1)
  await expect(name).toHaveAttribute('aria-expanded', 'false')
  // The open row stays within the sheet; nothing rolls sideways.
  const fits = await detail(page).evaluate((element) => {
    const box = element.closest('[data-sheet]')!.getBoundingClientRect()
    return [...element.querySelectorAll('button, [role="combobox"]')].every((control) => {
      const inner = control.getBoundingClientRect()
      return inner.left >= box.left - 1 && inner.right <= box.right + 1
    })
  })
  expect(fits).toBe(true)
})

test('the last owner can neither be demoted nor removed and says why, until there is a second one', async ({ page }) => {
  await open(page, 'Research Team')
  await member(page, 'Olga Owner').locator('[data-list-name]').click()
  await expect(detail(page).getByRole('combobox')).toBeDisabled()
  await expect(detail(page).getByRole('button', { name: 'Entfernen' })).toBeDisabled()
  await expect(detail(page).locator('[data-member-locked]')).toHaveText('Der letzte Eigentümer kann nicht entfernt oder herabgestuft werden.')

  // Another member has nothing locked.
  await member(page, 'Mara Lindqvist').locator('[data-list-name]').click()
  await expect(detail(page).locator('[data-member-locked]')).toHaveCount(0)
  await expect(detail(page).getByRole('button', { name: 'Entfernen' })).toBeEnabled()
  // With a second owner the first is free again.
  await detail(page).getByRole('combobox', { name: 'Rolle: Mara Lindqvist' }).click()
  await page.getByRole('option', { name: 'Eigentümer' }).click()
  await member(page, 'Olga Owner').locator('[data-list-name]').click()
  await expect(detail(page).getByRole('combobox')).toBeEnabled()
  await expect(detail(page).getByRole('button', { name: 'Entfernen' })).toBeEnabled()
  await expect(detail(page).locator('[data-member-locked]')).toHaveCount(0)
})

test('removing a member takes them out of the list, the count follows, and the keyboard stays in the list', async ({ page }) => {
  await open(page, 'Research Team')
  await member(page, 'Paul Henning').locator('[data-list-name]').click()
  await detail(page).getByRole('button', { name: 'Entfernen' }).click()
  await expect(members(page).locator('[data-list-row] [data-list-title]')).toHaveText(['Mara Lindqvist', 'Olga Owner · Du', 'Tomas Berg'])
  await expect(detail(page)).toHaveCount(0)
  await expect(row(page, 'Research Team').locator('[data-workspace-count]')).toHaveText('3')
  // The row is gone; the keyboard stands on the one that followed it.
  await expect(member(page, 'Tomas Berg').locator('[data-list-name]')).toBeFocused()
})

test('the search adds a person in the picked role', async ({ page }) => {
  await open(page, 'Research Team')
  // One letter searches nothing yet, also once the pause after typing is
  // over (the matches follow the typing after 200 ms).
  await search(page).fill('i')
  await page.waitForTimeout(600)
  await expect(sheet(page).locator('[data-workspace-add-empty]')).toHaveCount(0)
  await expect(matches(page)).toHaveCount(0)
  // Who is a member already is not offered again: "in" is in three names.
  await search(page).fill('in')
  await expect(matches(page).locator('[data-list-title]')).toHaveText(['Ines Adesina'])
  await search(page).fill('zz')
  await expect(sheet(page).locator('[data-workspace-add-empty]')).toHaveText('Keine Treffer.')

  await sheet(page).getByRole('combobox', { name: 'Rolle der neuen Person' }).click()
  await page.getByRole('option', { name: 'Bearbeiter' }).click()
  await search(page).fill('ines')
  await expect(matches(page)).toHaveCount(1)
  // Arrow down leads from the field into its matches.
  await search(page).press('ArrowDown')
  const match = sheet(page).getByRole('button', { name: 'Ines Adesina hinzufügen' })
  await expect(match).toBeFocused()
  await match.press('Enter')
  await expect(member(page, 'Ines Adesina').locator('[data-member-role]')).toHaveText('Bearbeiter')
  await expect(row(page, 'Research Team').locator('[data-workspace-count]')).toHaveText('5')
  // The field is empty again and holds the keyboard, ready for the next.
  await expect(search(page)).toHaveValue('')
  await expect(search(page)).toBeFocused()
  await expect(matches(page)).toHaveCount(0)

  // A disabled account cannot be added: the server would refuse it.
  await open(page, 'Legal')
  await search(page).fill('paul')
  await expect(sheet(page).locator('[data-workspace-add-empty]')).toHaveText('Keine Treffer.')
})

test('the head of the sheet renames and deletes the workspace, each in its dialog', async ({ page }) => {
  await open(page, 'Legal')
  await sheet(page).getByRole('button', { name: 'Weitere Aktionen für „Legal“' }).click()
  await expect(page.getByRole('menuitem')).toHaveText(['Umbenennen', 'Arbeitsbereich löschen'])
  await page.getByRole('menuitem', { name: 'Umbenennen' }).click()
  const rename = page.getByRole('dialog', { name: 'Arbeitsbereich umbenennen' })
  const field = rename.getByRole('textbox', { name: 'Name des Arbeitsbereichs' })
  await expect(field).toHaveValue('Legal')
  await expect(field).toBeFocused()
  // The same name saves nothing.
  await expect(rename.getByRole('button', { name: 'Speichern' })).toBeDisabled()
  await field.fill('Recht')
  await rename.getByRole('button', { name: 'Speichern' }).click()
  await expect(rename).toHaveCount(0)
  // Sheet and row follow; the sheet stays open on the same workspace.
  await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText('Recht')
  await expect(list(page).locator('[data-list-title]')).toHaveText(['Default workspace', 'Recht', 'Research Team'])
  await expect(row(page, 'Recht')).toHaveAttribute('aria-current', 'true')

  await sheet(page).getByRole('button', { name: 'Weitere Aktionen für „Recht“' }).click()
  await page.getByRole('menuitem', { name: 'Arbeitsbereich löschen' }).click()
  const remove = page.getByRole('dialog', { name: '„Recht“ löschen?' })
  await expect(remove).toContainText('Der Arbeitsbereich und alle Mitgliedschaften werden entfernt.')
  // Stepping back leaves everything as it is.
  await remove.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(sheet(page)).toHaveCount(1)
  await sheet(page).getByRole('button', { name: 'Weitere Aktionen für „Recht“' }).click()
  await page.getByRole('menuitem', { name: 'Arbeitsbereich löschen' }).click()
  await remove.getByRole('button', { name: 'Löschen' }).click()
  await expect(remove).toHaveCount(0)
  await expect(sheet(page)).toHaveCount(0)
  await expect(list(page).locator('[data-list-title]')).toHaveText(['Default workspace', 'Research Team'])
  await expect(adminWindow(page)).toBeVisible()
})

test('a new workspace opens at once, with the one who created it as its owner', async ({ page }) => {
  await adminWindow(page).getByRole('button', { name: 'Arbeitsbereich anlegen' }).click()
  const create = page.getByRole('dialog', { exact: true, name: 'Arbeitsbereich anlegen' })
  await expect(create).toContainText('Du wirst als Eigentümer eingetragen')
  const field = create.getByRole('textbox', { name: 'Name des Arbeitsbereichs' })
  await expect(field).toBeFocused()
  await expect(create.getByRole('button', { name: 'Anlegen' })).toBeDisabled()
  await field.fill('Vertrieb')
  await field.press('Enter')
  await expect(create).toHaveCount(0)
  await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText('Vertrieb')
  await expect(list(page).locator('[data-list-title]')).toHaveText(['Default workspace', 'Legal', 'Research Team', 'Vertrieb'])
  await expect(row(page, 'Vertrieb')).toHaveAttribute('aria-current', 'true')
  await expect(members(page).locator('[data-list-row] [data-list-title]')).toHaveText(['Olga Owner · Du'])
  await expect(members(page).locator('[data-member-role]')).toHaveText(['Eigentümer'])

  // One created after another workspace was deleted is a workspace of its
  // own, not a second face of the first new one.
  await open(page, 'Legal')
  await sheet(page).getByRole('button', { name: 'Weitere Aktionen für „Legal“' }).click()
  await page.getByRole('menuitem', { name: 'Arbeitsbereich löschen' }).click()
  await page.getByRole('dialog', { name: '„Legal“ löschen?' }).getByRole('button', { name: 'Löschen' }).click()
  await expect(sheet(page)).toHaveCount(0)
  await adminWindow(page).getByRole('button', { name: 'Arbeitsbereich anlegen' }).click()
  await create.getByRole('textbox', { name: 'Name des Arbeitsbereichs' }).fill('Einkauf')
  await create.getByRole('button', { name: 'Anlegen' }).click()
  await expect(sheet(page).getByRole('heading', { level: 2 })).toHaveText('Einkauf')
  await expect(list(page).locator('[data-list-title]')).toHaveText(['Default workspace', 'Einkauf', 'Research Team', 'Vertrieb'])
  await open(page, 'Vertrieb')
  await expect(row(page, 'Vertrieb')).toHaveAttribute('aria-current', 'true')
  await expect(row(page, 'Einkauf')).not.toHaveAttribute('aria-current', 'true')
})

test('on a phone the sheet takes the whole window, and its head leads back to the list', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await open(page, 'Research Team')
  await sheetAtRest(page)
  const fills = await sheet(page).evaluate((element) => {
    const box = element.getBoundingClientRect()
    return Math.round(box.width) === window.innerWidth && Math.round(box.left) === 0
  })
  expect(fills).toBe(true)
  // The way back shows instead of the cross; the list is out of reach.
  await expect(sheet(page).locator('[data-sheet-back]')).toBeVisible()
  await expect(sheet(page).locator('[data-sheet-close]')).toBeHidden()
  await expect(list(page)).toBeHidden()
  // The members' list takes its form from the sheet's width, not from the
  // window's: who and in which role, the role as wide as its word.
  expect(await members(page).evaluate((element) => getComputedStyle(element).getPropertyValue('--list-columns').trim()))
    .toBe('minmax(0, 1fr) auto')
  // A member's open row fits: its controls stay within the screen.
  await member(page, 'Tomas Berg').locator('[data-list-name]').click()
  const fits = await detail(page).evaluate((element) => (
    [...element.querySelectorAll('button, [role="combobox"]')].every((control) => {
      const inner = control.getBoundingClientRect()
      return inner.left >= 0 && inner.right <= window.innerWidth
    }) && document.documentElement.scrollWidth <= window.innerWidth
  ))
  expect(fits).toBe(true)

  await sheet(page).locator('[data-sheet-back]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(list(page)).toBeVisible()
  await expect(list(page).getByRole('columnheader')).toHaveText(['Arbeitsbereich', 'Mitglieder'])
})
