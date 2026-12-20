import { expect, test, type Locator, type Page } from '@playwright/test'

import {
  adminWindow,
  closeSettings,
  enableDemoMode,
  installBackendFreeDiscoveryRoutes,
  openAdmin,
  openSettings,
  openView,
  settingsAtRest,
  settingsWindow,
} from './demoApp'

// The question: is a thing the same thing in each of its forms? A sheet
// beside its page, over the whole place and in a window; a window on a
// large screen and on a phone; the head of one page and of another; a search
// among fields. A form that is drawn on its own drifts; this measures the
// forms against each other. And is a state drawn alike wherever it stands?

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
})

/** Waits until nothing on the page moves any more. */
async function atRest(page: Page): Promise<void> {
  await page.mouse.move(3, 3)
  await page.evaluate(() => Promise.all(
    document.getAnimations()
      .filter((animation) => Number.isFinite(animation.effect?.getComputedTiming().endTime))
      .map((animation) => animation.finished.catch(() => undefined)),
  ))
}

type HeadFacts = {
  /** The way back: where its button starts and how large it is. */
  back: string | null
  /** The cross: how far its button ends before the part's end. */
  cross: number | null
  height: number
  /** Where the first word of what follows the head starts. */
  inset: number
  title: { font: string; start: number }
}

/**
 * The head of a part (a sheet, a window's main part) and where its content
 * begins, measured from the part's own start.
 */
function headFacts(part: Locator, selectors: { body: string; head: string }): Promise<HeadFacts> {
  return part.evaluate((root, wanted) => {
    const round = (value: number) => Math.round(value * 2) / 2
    const shows = (node: Element) => {
      const box = node.getBoundingClientRect()
      return box.width > 0 && box.height > 0 && getComputedStyle(node).visibility !== 'hidden'
    }
    const rect = root.getBoundingClientRect()
    const head = root.querySelector(wanted.head)!
    const title = head.querySelector('h2')!
    const titleStyle = getComputedStyle(title)
    const back = [...head.querySelectorAll('[data-sheet-back], [data-window-back]')].find(shows)
    const cross = [...head.querySelectorAll('[data-sheet-close], [data-window-dismiss] button')].find(shows)
    const backBox = back?.getBoundingClientRect()
    // The first word of the body, wherever it is nested.
    const walker = document.createTreeWalker(root.querySelector(wanted.body)!, NodeFilter.SHOW_TEXT)
    let inset = Number.NaN
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      const parent = node.parentElement
      if (!node.textContent?.trim() || !parent || !shows(parent)) continue
      const range = document.createRange()
      range.selectNodeContents(node)
      inset = round(range.getBoundingClientRect().left - rect.left)
      break
    }
    return {
      back: backBox ? `${round(backBox.left - rect.left)} ${round(backBox.width)}x${round(backBox.height)}` : null,
      cross: cross ? round(rect.right - cross.getBoundingClientRect().right) : null,
      height: round(head.getBoundingClientRect().height),
      inset,
      title: { font: `${titleStyle.fontSize}/${titleStyle.fontWeight}`, start: round(title.getBoundingClientRect().left - rect.left) },
    }
  }, selectors)
}

const SHEET = { body: '.inqtrix-sheet-body', head: '.inqtrix-sheet-head' }

const main = (page: Page) => adminWindow(page).locator('.inqtrix-window-main')
const sheet = (page: Page) => page.locator('[data-sheet]')

/** The switch and the introduction share the content edge. The words
 * inside a segment start farther in by the segment's own padding. */
async function auditHeadFacts(page: Page) {
  const panel = main(page)
  const facts = await headFacts(panel, { body: '[data-admin-audit]', head: '.inqtrix-sheet-beside .inqtrix-window-head' })
  const edge = await panel.evaluate((root) => {
    const control = root.querySelector('.inqtrix-window-body [data-segmented]')!
    return control.getBoundingClientRect().left - root.getBoundingClientRect().left
  })
  expect(Math.round(edge * 2) / 2).toBe(facts.inset)
  return facts
}

/** Opens the run behind an entry of the audit trail: a sheet in the window
 * whose head holds its title alone. */
async function openRun(page: Page): Promise<void> {
  await openAdmin(page, 'Protokoll')
  await adminWindow(page).locator('[data-admin-audit-list] [data-list-row]').filter({ hasText: 'Lauf abgeschlossen' }).locator('[data-list-name]').click()
  await adminWindow(page).locator('[data-audit-open-run]').click()
  await expect(sheet(page)).toBeVisible()
  await settingsAtRest(page)
}

test('a sheet in a window keeps the inset of the window, beside the list and over the whole place', async ({ page }) => {
  // Beside the list: both parts begin as far from their own start, in the
  // head and below it.
  await openRun(page)
  const beside = { main: await auditHeadFacts(page), sheet: await headFacts(sheet(page), SHEET) }
  expect(beside.main.title.start).toBe(24)
  expect(beside.sheet.title.start).toBe(beside.main.title.start)
  expect(beside.sheet.inset).toBe(beside.main.inset)
  expect(beside.sheet.height).toBe(beside.main.height)
  expect(beside.sheet.title.font).toBe(beside.main.title.font)
  // The content ends as far before the window's end as it starts after the
  // sheet's start.
  const ends = await sheet(page).evaluate((panel) => {
    const body = panel.querySelector('.inqtrix-sheet-body')!
    return Number.parseFloat(getComputedStyle(body).paddingRight)
  })
  expect(ends).toBe(beside.sheet.inset)
  await page.keyboard.press('Escape')
  await closeSettings(page)

  // In a window too narrow for both the sheet takes the whole main part: its
  // content begins where the section's content began, and the way back
  // stands 8 px before that line.
  await page.setViewportSize({ height: 1024, width: 768 })
  await openAdmin(page, 'Protokoll')
  await settingsAtRest(page)
  const section = await auditHeadFacts(page)
  await closeSettings(page)
  await openRun(page)
  const over = await headFacts(sheet(page), SHEET)
  expect(over.inset).toBe(section.inset)
  expect(over.back).toBe(`${section.inset - 8} 26x26`)
  expect(over.cross).toBeNull()
})

test('on a phone the way back stands at one spot: in a section of a window, in a sheet of the window and in a sheet of a page', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await openAdmin(page, 'Protokoll')
  await settingsAtRest(page)
  const section = await auditHeadFacts(page)
  expect(section.back).toBe('8 26x26')
  expect(section.title.start).toBe(38)
  await closeSettings(page)

  await openRun(page)
  const inWindow = await headFacts(sheet(page), SHEET)
  expect({ back: inWindow.back, title: inWindow.title }).toEqual({ back: section.back, title: section.title })
  // What follows begins on the section's line as well.
  expect(inWindow.inset).toBe(section.inset)
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await closeSettings(page)

  await openView(page, 'Vorlagen')
  await page.locator('[data-templates] [data-card]').first().click()
  await expect(sheet(page)).toBeVisible()
  await atRest(page)
  const onPage = await headFacts(sheet(page), SHEET)
  expect({ back: onPage.back, title: onPage.title }).toEqual({ back: section.back, title: section.title })
})

test('every sheet names its edge alike and carries the head of what it lies beside', async ({ page }) => {
  const edge = () => page.locator('[data-sheet-edge]')
  const NAME = 'Breite des Blatts anpassen'

  // On a page: as high as the page's head.
  await openView(page, 'Vorlagen')
  const pageHead = await page.locator('[data-page-head]').evaluate((head) => head.getBoundingClientRect().height)
  await page.locator('[data-templates] [data-card]').first().click()
  await expect(sheet(page)).toBeVisible()
  await atRest(page)
  await expect(edge()).toHaveAccessibleName(NAME)
  const template = await headFacts(sheet(page), SHEET)
  expect(template.height).toBe(pageHead)
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)

  await openView(page, 'Ressourcen')
  await page.locator('[data-resources] [data-list-row]').filter({ hasText: 'Demo-1.docx' }).locator('[data-list-name]').click()
  await expect(sheet(page)).toBeVisible()
  await atRest(page)
  await expect(edge()).toHaveAccessibleName(NAME)
  const file = await page.locator('[data-sheet="file"] .inqtrix-sheet-head').evaluate((head) => ({
    font: `${getComputedStyle(head.querySelector('h2')!).fontSize}/${getComputedStyle(head.querySelector('h2')!).fontWeight}`,
    height: head.getBoundingClientRect().height,
  }))
  expect(file).toEqual({ font: template.title.font, height: template.height })
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)

  // In a window: as high as the window's head, named alike.
  await openAdmin(page, 'Arbeitsbereiche')
  await adminWindow(page).locator('[data-list-row]').first().locator('[data-list-name]').click()
  await expect(sheet(page)).toBeVisible()
  await settingsAtRest(page)
  await expect(edge()).toHaveAccessibleName(NAME)
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await closeSettings(page)
  await openRun(page)
  await expect(edge()).toHaveAccessibleName(NAME)
  expect((await headFacts(sheet(page), SHEET)).title.font).toBe(template.title.font)
})

test('the heads of the pages are built alike in every width', async ({ page }) => {
  /** The head a page's main action stands in, measured from the head's edges. */
  const head = async (mainAction: string) => {
    const action = page.locator(`[data-page-head] ${mainAction}`)
    await expect(action).toBeVisible()
    await atRest(page)
    return action.evaluate((button) => {
      const round = (value: number) => Math.round(value * 2) / 2
      const shows = (node: Element | null): node is Element => Boolean(node && node.getBoundingClientRect().width > 0)
      const element = button.closest('[data-page-head]')!
      const box = element.getBoundingClientRect()
      const title = element.querySelector('h1')!
      const style = getComputedStyle(title)
      const field = element.querySelector('[data-search-field]')
      const lens = element.querySelector('.inqtrix-page-search-lens')
      const sized = (node: Element) => `${round(node.getBoundingClientRect().width)}x${round(node.getBoundingClientRect().height)}`
      const main = button.getBoundingClientRect()
      return {
        action: `${round(main.height)} high, ends ${round(box.right - main.right)} before the end`,
        height: round(box.height),
        search: shows(field) ? `field ${sized(field)}` : shows(lens) ? `lens ${sized(lens)}` : 'none',
        title: `${style.fontSize}/${style.fontWeight} at ${round(title.getBoundingClientRect().left - box.left)}`,
      }
    })
  }
  for (const [width, height] of [[1440, 900], [1100, 768], [768, 1024], [390, 844]] as const) {
    await page.setViewportSize({ height, width })
    await openView(page, 'Vorlagen')
    // The sidebar may still lie over the page it opened.
    await page.keyboard.press('Escape')
    const templates = await head('[data-template-new]')
    expect(templates.search, `at ${width}`).not.toBe('none')
    await openView(page, 'Ressourcen')
    await page.keyboard.press('Escape')
    expect(await head('[data-files-upload]'), `at ${width}`).toEqual(templates)
  }
})

test('the search is a window of the family: the settings\' corners, edge, shadow and veil, their head and their way out', async ({ page }) => {
  // What makes a window one of the family, measured on the open window.
  const facts = (win: Locator, head: string) => win.evaluate((element, headSelector) => {
    const style = getComputedStyle(element)
    const layer = getComputedStyle(element.closest('[data-window-layer]')!)
    const box = element.getBoundingClientRect()
    const row = element.querySelector(headSelector)!.getBoundingClientRect()
    const cross = [...element.querySelectorAll('[data-window-dismiss] button')]
      .map((button) => button.getBoundingClientRect())
      .find((rect) => rect.width > 0)!
    return {
      background: style.backgroundColor,
      border: `${style.borderTopWidth} ${style.borderTopStyle} ${style.borderTopColor}`,
      // The cross stands as far from the window's end and from the top of its head.
      crossFromEnd: Math.round(box.right - cross.right),
      crossFromTop: Math.round(cross.top - row.top),
      headHeight: Math.round(row.height),
      radius: style.borderTopLeftRadius,
      shadow: style.boxShadow,
      veil: `${layer.backgroundColor} ${layer.backdropFilter}`,
    }
  }, head)
  await openSettings(page, 'Allgemein')
  await settingsAtRest(page)
  const settings = await facts(settingsWindow(page), '.inqtrix-window-main .inqtrix-window-head')
  await closeSettings(page)
  await page.keyboard.press('Control+k')
  const search = page.locator('[data-window][data-size="search"]')
  await expect(search).toBeVisible()
  await atRest(page)
  expect(await facts(search, '.inqtrix-search-field')).toEqual(settings)
})

test('a search among fields with a border is one of them', async ({ page }) => {
  const look = (field: Locator) => field.evaluate((element) => {
    const style = getComputedStyle(element)
    return {
      border: `${style.borderTopWidth} ${style.borderTopColor}`,
      ground: style.backgroundColor,
      height: Math.round(element.getBoundingClientRect().height),
      radius: style.borderTopLeftRadius,
    }
  })
  const window = adminWindow(page)

  // The audit trail's filters: two selects, the search, two dates.
  await openAdmin(page, 'Protokoll')
  const filters = window.locator('[data-audit-filters]')
  const select = await look(filters.getByRole('combobox').first())
  expect(await look(filters.locator('[data-search-field]'))).toEqual(select)
  expect(await look(filters.locator('input[type="date"]').first())).toEqual(select)

  // The members of a quota: the search beside the order.
  await window.locator('[data-settings-entry]').filter({ hasText: 'Kontingente' }).click()
  const members = window.locator('[data-quota-members]')
  await expect(members).toBeVisible()
  expect(await look(members.locator('[data-search-field]').first())).toEqual(await look(members.getByRole('combobox').first()))
  // The search for somebody who gets a limit of their own, in its dialog.
  await window.getByRole('button', { name: 'Eigene Grenze setzen' }).click()
  const dialog = page.getByRole('dialog', { name: 'Eigene Grenze für eine Person' })
  // The field opens with the keyboard in it and then carries the ring's
  // colour; it is measured at rest.
  await dialog.getByRole('button', { name: 'Schließen' }).focus()
  await atRest(page)
  expect(await look(dialog.locator('[data-search-field]'))).toEqual(select)
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)

  // Adding a person to a workspace: the search beside the role.
  await window.locator('[data-settings-entry]').filter({ hasText: 'Arbeitsbereiche' }).click()
  await window.locator('[data-list-row]').first().locator('[data-list-name]').click()
  const add = window.locator('[data-workspace-add]')
  await expect(add).toBeVisible()
  expect(await look(add.locator('[data-search-field]'))).toEqual(await look(add.getByRole('combobox')))

  // The search of a page stays quiet: no border, the quiet ground.
  await page.keyboard.press('Escape')
  await closeSettings(page)
  await openView(page, 'Vorlagen')
  const quiet = await look(page.locator('[data-page-head] [data-search-field]'))
  expect(quiet.border.startsWith('0px')).toBe(true)
  expect(quiet.ground).not.toBe(select.ground)
})

test('a state is a dot and a word wherever it stands: in the administration, the settings and the list of files', async ({ page }) => {
  /** How a state is drawn: its dot, the room to its word and the word's type. */
  const drawn = (state: Locator) => state.evaluate((element) => {
    const dot = getComputedStyle(element, '::before')
    const style = getComputedStyle(element)
    return {
      dot: `${dot.width} ${dot.height}`,
      gap: style.columnGap,
      // A label has a border and a ground of its own.
      label: style.borderTopWidth !== '0px' || style.backgroundColor !== 'rgba(0, 0, 0, 0)',
      type: `${style.fontSize}/${style.fontWeight}`,
    }
  })
  await openAdmin(page, 'Benutzer')
  const admin = await drawn(adminWindow(page).locator('[data-user-state="active"] .inqtrix-state').first())
  expect(admin).toMatchObject({ dot: '6px 6px', gap: '6px', label: false })
  await closeSettings(page)

  await openSettings(page, 'Verbindung')
  const settings = settingsWindow(page)
  expect(await drawn(settings.locator('[data-connection-state="server"]')), 'Verbindung').toEqual(admin)
  const elsewhere = [
    ['Sicherheit', '[data-security-token]'],
    ['Gedächtnis des Agenten', '[data-memory-state="service"]'],
    ['Freigaben', '[data-share-state]'],
  ] as const
  for (const [section, state] of elsewhere) {
    await settings.locator('[data-settings-entry]').filter({ hasText: section }).click()
    const shown = settings.locator(state).first()
    await expect(shown).toBeVisible()
    expect(await drawn(shown), section).toEqual(admin)
  }
  await closeSettings(page)

  await openView(page, 'Ressourcen')
  const file = page.locator('[data-resources] [data-file-state="in"]').first()
  await expect(file).toBeVisible()
  expect(await drawn(file), 'Ressourcen').toEqual(admin)
})
