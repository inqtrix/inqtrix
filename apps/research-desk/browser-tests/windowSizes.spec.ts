import { expect, test, type Locator, type Page } from '@playwright/test'

import {
  adminWindow,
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

// The question: does a surface stand in a window of any size, from a phone to
// a large screen? Its head keeps its name and its main action, no control is
// cut or covered, nothing rolls sideways, and on a large screen a page keeps
// its width. The place a surface has decides, not the screen: a gallery
// beside an open sheet is narrow on a wide screen too, and there it is the
// list one picks from.

const SIZES = [
  { height: 844, width: 390 },
  { height: 1024, width: 768 },
  { height: 768, width: 1024 },
  { height: 820, width: 1180 },
  { height: 768, width: 1366 },
  { height: 1080, width: 1920 },
  { height: 1440, width: 2560 },
] as const

/** The widest a page gets, however wide the screen: 72 rem. */
const PAGE_MAX = 1_152
/** Below this width of its own a place is narrow. */
const NARROW_BELOW = 640
/** From this width of its own on a place is wide. */
const WIDE_FROM = 896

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
})

/**
 * What the window's size did to the surface under `root` that no size may
 * do, in words: an empty list where the surface stands.
 */
async function faults(page: Page, root: string): Promise<string[]> {
  await settleLayout(page)
  return page.evaluate(({ pageMax, rootSelector }) => {
    const scope = document.querySelector(rootSelector)
    if (!scope) return [`${rootSelector} is not on the page`]
    const found: string[] = []
    const shown = (element: Element) => {
      const style = getComputedStyle(element)
      const box = element.getBoundingClientRect()
      return style.visibility !== 'hidden' && box.width > 1 && box.height > 1
    }
    const name = (element: Element) => {
      const said = element.getAttribute('aria-label') ?? (element.textContent ?? '').trim().replace(/\s+/g, ' ')
      return `${element.tagName.toLowerCase()} "${said.slice(0, 32)}"`
    }

    const past = document.documentElement.scrollWidth - window.innerWidth
    if (past > 1) found.push(`the page is ${past} px wider than the window`)

    for (const element of scope.querySelectorAll('*')) {
      if (!shown(element)) continue
      const rolls = /auto|scroll/.test(getComputedStyle(element).overflowX)
      const hidden = element.scrollWidth - element.clientWidth
      if (rolls && hidden > 1) found.push(`${name(element)} rolls sideways over ${hidden} px`)
    }

    // The name of a page, a window or a sheet and the words of a control are
    // never cut. The name of a thing may be: a card, a row of a list and a
    // collection carry what a person called them, at any length.
    const control = ':is(button, [role="radio"], [role="tab"], [role="combobox"])'
      + ':not([data-card]):not([data-list-name]):not(.inqtrix-level-name):not(.inqtrix-path-step)'
    const worded = scope.querySelectorAll(
      `[data-page-head] h1, .inqtrix-window-head h2, .inqtrix-sheet-head h2, ${control}, ${control} *`,
    )
    for (const element of worded) {
      if (!shown(element) || getComputedStyle(element).overflowX === 'visible') continue
      if (element.scrollWidth - element.clientWidth > 1) found.push(`${name(element)} is cut`)
    }

    // What stands in a head or a foot is all there: within its row, within
    // the window, and under nothing else.
    for (const row of scope.querySelectorAll('[data-page-head], .inqtrix-sheet-head, .inqtrix-sheet-foot, .inqtrix-window-head')) {
      if (!shown(row)) continue
      const rowBox = row.getBoundingClientRect()
      for (const element of row.querySelectorAll('h1, h2, button, [data-search-field]')) {
        if (!shown(element)) continue
        const box = element.getBoundingClientRect()
        if (box.left < rowBox.left - 1 || box.right > rowBox.right + 1) {
          found.push(`${name(element)} leaves its row`)
          continue
        }
        if (box.left < -1 || box.right > window.innerWidth + 1) {
          found.push(`${name(element)} leaves the window`)
          continue
        }
        if (getComputedStyle(element).pointerEvents === 'none') continue
        const middle = box.top + box.height / 2
        for (const x of [box.left + 2, box.right - 2]) {
          const hit = document.elementFromPoint(x, middle)
          if (!hit || !element.contains(hit)) {
            found.push(`${name(element)} lies under ${hit ? name(hit) : 'nothing'}`)
            break
          }
        }
      }
    }

    // A page keeps its width: what its head holds spans no more than the
    // page's column, which leaves 16 px on either side.
    for (const head of scope.querySelectorAll('[data-page-head]')) {
      const boxes = [...head.children].filter(shown).map((child) => child.getBoundingClientRect())
      if (boxes.length === 0) continue
      const span = Math.round(Math.max(...boxes.map((box) => box.right)) - Math.min(...boxes.map((box) => box.left)))
      if (span > pageMax - 32 + 1) found.push(`the page's head spans ${span} px`)
    }
    return found
  }, { pageMax: PAGE_MAX, rootSelector: root })
}

/** Waits until sheet and gallery stand: the sheet's motion has ended. */
async function sheetAtRest(page: Page) {
  await page.evaluate(() => Promise.all(
    [...document.querySelectorAll('[data-sheet], .inqtrix-sheet-slot')]
      .flatMap((element) => element.getAnimations())
      .map((animation) => animation.finished),
  ))
}

/** The width of the place a list in a window stands in: what the window
 * shows, without its margins. */
function placeOf(list: Locator): Promise<number> {
  return list.evaluate((element) => {
    const body = element.closest('.inqtrix-window-body')!
    const style = getComputedStyle(body)
    return body.clientWidth - Number.parseFloat(style.paddingLeft) - Number.parseFloat(style.paddingRight)
  })
}

/** Whether all that an open row shows stays within its list, sideways. */
function withinItsList(shown: Locator): Promise<boolean> {
  return shown.evaluate((element) => {
    const box = element.closest('[data-list]')!.getBoundingClientRect()
    return [...element.querySelectorAll('*')].every((part) => {
      const inner = part.getBoundingClientRect()
      return inner.width === 0 || (inner.left >= box.left - 1 && inner.right <= box.right + 1)
    })
  })
}

const templates = (page: Page) => page.locator('[data-templates]')
const sheet = (page: Page) => page.locator('[data-sheet]')
const besideWidth = (page: Page) => templates(page).locator('.inqtrix-sheet-beside').evaluate(
  (element) => element.getBoundingClientRect().width,
)

async function start(page: Page, size: (typeof SIZES)[number]) {
  await page.setViewportSize({ height: 900, width: 1440 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await page.setViewportSize(size)
}

for (const size of SIZES) {
  const at = `${size.width} × ${size.height}`

  test(`the templates stand in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openView(page, 'Vorlagen')
    await expect(templates(page)).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-templates]'), 'the gallery').toEqual([])

    // Head and gallery share one column, at most as wide as a page gets
    // and in the middle of what is left beside the sidebar.
    const column = await templates(page).evaluate((element) => {
      const left = (selector: string) => element.querySelector(selector)?.getBoundingClientRect().left ?? -1
      const gallery = element.querySelector('[data-templates-gallery]')?.getBoundingClientRect()
      const place = element.querySelector('.inqtrix-sheet-beside')?.getBoundingClientRect()
      return {
        after: (place?.right ?? 0) - (gallery?.right ?? 0),
        before: (gallery?.left ?? 0) - (place?.left ?? 0),
        card: left('[data-card]'),
        // Where the head's row may begin at the earliest: 16 px into the
        // place, and after the frame's corner while the sidebar is hidden.
        lead: (place?.left ?? 0) + 16 + (Number.parseFloat(
          getComputedStyle(element.closest('[data-frame]') ?? element).getPropertyValue('--frame-corner-inset'),
        ) || 0),
        title: left('[data-page-head] h1'),
        width: gallery?.width ?? 0,
      }
    })
    expect.soft(column.title, 'the name starts where the cards start, or after the corner').toBeCloseTo(Math.max(column.card, column.lead), 0)
    expect.soft(column.width, 'the width of the gallery').toBeLessThanOrEqual(PAGE_MAX - 32 + 1)
    expect.soft(column.before, 'the gallery stands in the middle').toBeCloseTo(column.after, 0)

    // The page says which form its place asks for: one row of name, search
    // and main action with the switch of kinds below it where there is
    // room, and where there is none the search behind its lens, the main
    // action as its sign and the kinds as a list that opens.
    const narrow = await besideWidth(page) < NARROW_BELOW
    await expect(templates(page).getByRole('radiogroup', { name: 'Art der Vorlagen' })).toHaveCount(narrow ? 0 : 1)
    await expect(templates(page).getByRole('combobox', { name: 'Art der Vorlagen' })).toHaveCount(narrow ? 1 : 0)
    await expect(templates(page).getByRole('searchbox', { name: 'Vorlagen durchsuchen' })).toHaveCount(narrow ? 0 : 1)
    await expect(templates(page).getByRole('button', { name: 'Vorlagen durchsuchen' })).toHaveCount(narrow ? 1 : 0)
    const action = templates(page).locator('[data-template-new]')
    await expect(action).toHaveAccessibleName('Neue Vorlage')
    const actionWidth = await action.evaluate((element) => element.getBoundingClientRect().width)
    if (narrow) expect.soft(actionWidth, 'the main action as its sign').toBeLessThan(48)
    else expect.soft(actionWidth, 'the main action in words').toBeGreaterThan(100)

    await templates(page).locator('[data-card]').nth(1).click()
    await expect(sheet(page)).toBeVisible()
    await sheetAtRest(page)
    expect.soft(await faults(page, '[data-templates]'), 'the gallery beside the open sheet').toEqual([])

    // Beside the open sheet a narrow gallery is the list one picks from: a
    // row per template with its sign, its name and how it is called.
    if (await templates(page).locator('[data-card]').first().isVisible()) {
      const rows = await besideWidth(page) < NARROW_BELOW
      const first = templates(page).locator('[data-card]').first()
      const height = await first.evaluate((element) => element.getBoundingClientRect().height)
      if (rows) expect.soft(height, 'a row of the list').toBeLessThan(52)
      else expect.soft(height, 'a card of the gallery').toBeGreaterThan(100)
      await expect(first.locator('[data-card-title]')).toBeVisible()
      await expect(first.locator('.inqtrix-card-text')).toBeVisible({ visible: !rows })
      // A row's tile stands in the page's column, under the list of kinds;
      // the row's ground reaches past it on either side.
      if (rows) {
        const lefts = await templates(page).evaluate((element) => ({
          kinds: element.querySelector('[data-templates-kinds="list"] [role="combobox"]')?.getBoundingClientRect().left ?? -1,
          tile: element.querySelector('[data-card] .inqtrix-icon-tile')?.getBoundingClientRect().left ?? -2,
        }))
        expect.soft(lefts.tile, 'the tile in the column').toBeCloseTo(lefts.kinds, 0)
        // The row of the open template carries a quiet ground, the others
        // none, and no row a frame.
        const grounds = await templates(page).locator('[data-card]').evaluateAll((list) => list.map((row) => {
          const style = getComputedStyle(row)
          const clear = (colour: string) => colour === 'transparent' || /,\s*0\)$|\/\s*0\)$/.test(colour)
          return { chosen: row.getAttribute('aria-current') === 'true', framed: !clear(style.borderTopColor), ground: !clear(style.backgroundColor) }
        }))
        expect.soft(grounds.filter((row) => row.chosen), 'the chosen row').toEqual([{ chosen: true, framed: false, ground: true }])
        expect.soft(grounds.filter((row) => !row.chosen && (row.framed || row.ground)), 'the other rows').toEqual([])
      }
      // Beside the sheet the page offers its kinds in the one form its place
      // asks for.
      const switched = await templates(page).getByRole('radiogroup', { name: 'Art der Vorlagen' }).count()
      const listed = await templates(page).getByRole('combobox', { name: 'Art der Vorlagen' }).count()
      expect.soft({ listed, switched }, 'the kinds beside the sheet').toEqual(rows ? { listed: 1, switched: 0 } : { listed: 0, switched: 1 })
    }
  })

  test(`the settings stand in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    for (const section of ['Allgemein', 'Darstellung', 'Gedächtnis des Agenten']) {
      await openSettings(page, section)
      await expect(settingsWindow(page)).toBeVisible()
      await page.mouse.move(2, 2)
      expect.soft(await faults(page, '[data-window]'), section).toEqual([])
      await closeSettings(page)
    }
  })

  test(`the search stands in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await page.keyboard.press('Control+k')
    const search = page.locator('[data-window][data-size="search"]')
    await expect(search).toBeVisible()
    // At rest the actions show the key of the settings, except on a phone,
    // which has no keys to hint at.
    await expect(search.getByRole('option', { name: /Einstellungen öffnen/ })).toBeVisible()
    const keyHints = search.locator('[role="option"] kbd').filter({ visible: true })
    if (size.width < NARROW_BELOW) await expect(keyHints).toHaveCount(0)
    else await expect(keyHints).not.toHaveCount(0)
    // Many matches in many groups, with hints at the ends of the rows.
    await page.getByRole('combobox', { name: 'Suchen' }).fill('e')
    await expect(search.getByRole('option').first()).toBeVisible()
    await page.mouse.move(2, 2)
    // Measured once the window has grown into place.
    await search.evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)))
    expect.soft(await faults(page, '[data-window]'), 'the search').toEqual([])
    const facts = await search.evaluate((element) => {
      const box = element.getBoundingClientRect()
      const cut = (part: Element) => part.scrollWidth > part.clientWidth + 1
      const rows = [...element.querySelectorAll('.inqtrix-search-row')]
      // A hint gives way before the name: where a name is cut, its hint is
      // cut too, unless it is down to its few letters. A hint that tells
      // things of one name apart (a research's when, how long, how deep)
      // stands whole instead.
      const greedy = rows.filter((row) => {
        const name = row.querySelector('.inqtrix-search-row-name')
        const hint = row.querySelector('.inqtrix-search-row-hint:not([data-whole])')
        if (!name || !hint) return false
        return cut(name) && !cut(hint) && hint.getBoundingClientRect().width > 48 + 1
      }).map((row) => (row.textContent ?? '').slice(0, 40))
      const wholeCut = rows.filter((row) => {
        const hint = row.querySelector('.inqtrix-search-row-hint[data-whole]')
        return hint !== null && cut(hint)
      }).map((row) => (row.textContent ?? '').slice(0, 40))
      const whole = element.querySelectorAll('.inqtrix-search-row-hint[data-whole]').length
      return { bottom: Math.round(box.bottom), greedy, height: Math.round(box.height), top: Math.round(box.top), whole, wholeCut, width: Math.round(box.width) }
    })
    expect.soft(facts.greedy, 'rows whose name gave way before its hint').toEqual([])
    expect.soft(facts.whole, 'researches among the rows').toBeGreaterThan(0)
    expect.soft(facts.wholeCut, 'researches whose when, how long and how deep was cut').toEqual([])
    if (size.width < NARROW_BELOW) {
      // On a phone it takes the whole screen, as every window does.
      expect.soft([facts.width, facts.height], 'the search on a phone').toEqual([size.width, size.height])
    } else {
      // Elsewhere it keeps its size near the top, within the screen.
      // A browser may round a part of the screen's height either way.
      expect.soft(facts.width, 'the width of the search').toBe(Math.min(640, size.width - 48))
      expect.soft(Math.abs(facts.height - Math.min(520, size.height * 0.88 - 24)), 'the height of the search').toBeLessThanOrEqual(1)
      expect.soft(Math.abs(facts.top - size.height * 0.12), 'where the search stands').toBeLessThanOrEqual(1)
      expect.soft(facts.bottom, 'the search within the screen').toBeLessThanOrEqual(size.height - 24 + 1)
    }

    // A word found only in a long question: the row shows its excerpt, and
    // the window keeps its height with one match as with many.
    await page.getByRole('combobox', { name: 'Suchen' }).fill('batterie alterungsbedingte')
    await expect(search.getByRole('option')).toHaveCount(1)
    await expect(search.locator('.inqtrix-search-row-detail mark')).toHaveText(/alterungsbedingte/i)
    expect.soft(await faults(page, '[data-window]'), 'the search with an excerpt').toEqual([])
    const height = await search.evaluate((element) => Math.round(element.getBoundingClientRect().height))
    expect.soft(Math.abs(height - facts.height), 'the height of the search with one match').toBeLessThanOrEqual(1)
  })

  test(`the accounts of the administration stand in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openAdmin(page, 'Benutzer')
    const list = adminWindow(page).locator('[data-admin-users-list]')
    await expect(list).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the list').toEqual([])
    // The place decides which facts a row shows: a narrow one who and in
    // which state, one with room the role as well, a wide one the last
    // sign-in too. Nothing is cut to make room.
    const columns = () => list.getByRole('columnheader').filter({ visible: true }).allTextContents()
    const place = await placeOf(list)
    expect(await columns()).toEqual(
      place < NARROW_BELOW
        ? ['Benutzer', 'Status']
        : place < WIDE_FROM
          ? ['Benutzer', 'Rolle', 'Status']
          : ['Benutzer', 'Rolle', 'Letzte Anmeldung', 'Status'],
    )

    // A row opens in place. What it shows stays within the list at any
    // width, and repeats the last sign-in only where the row has no column
    // for it.
    await list.locator('[data-list-name]').nth(2).click()
    const shown = list.locator('[data-list-expansion]')
    await expect(shown.getByRole('combobox')).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the open row').toEqual([])
    expect(await withinItsList(shown)).toBe(true)
    await expect(shown.locator('[data-user-fact="last-login"]')).toBeVisible({ visible: place < WIDE_FROM })
    await closeSettings(page)
  })

  test(`the quotas of the administration stand in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openAdmin(page, 'Kontingente')
    const list = adminWindow(page).locator('[data-admin-quotas-list]')
    await expect(list).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the list').toEqual([])
    // The place decides what a row shows of a quota: a narrow one who and in
    // which state, one with room the value closest to its limit as well, a
    // wide one a column per value.
    const place = await placeOf(list)
    await expect(list.getByRole('columnheader').filter({ visible: true })).toHaveText(
      place < NARROW_BELOW
        ? ['Mitglied', 'Status']
        : place < WIDE_FROM
          ? ['Mitglied', 'Knappster Wert', 'Status']
          : ['Mitglied', 'Recherchen', 'LLM-Tokens', 'Embedding-Tokens', 'Speicher', 'Status'],
    )

    // A person's row opens in place. In a wide place the fields stand under
    // their columns and the row is not said again; below it each value
    // stands with its name and its share.
    await list.locator('[data-quota-subject] [data-list-name]').first().click()
    const shown = list.locator('[data-list-expansion]')
    await expect(shown.getByRole('textbox')).toHaveCount(4)
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the open row').toEqual([])
    expect(await withinItsList(shown)).toBe(true)
    await expect(shown.locator('[data-quota-value-head]').filter({ visible: true })).toHaveCount(place < WIDE_FROM ? 4 : 0)
    await expect(shown.locator('[data-quota-lead]')).toBeVisible({ visible: place >= WIDE_FROM })

    // The limit for everyone opens the same way.
    await list.locator('[data-quota-standard] [data-list-name]').click()
    await expect(shown.getByRole('textbox', { name: 'Standard für alle: Recherchen' })).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the limit for everyone').toEqual([])
    expect(await withinItsList(shown)).toBe(true)
    await closeSettings(page)
  })

  test(`the system of the administration stands in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openAdmin(page, 'System')
    const system = adminWindow(page).locator('[data-admin-system]')
    await expect(system).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the facts').toEqual([])
    // A fact keeps its line where its value fits beside its name, and goes
    // below the name where it does not; either way nothing is cut and
    // nothing reaches past the section.
    const facts = await system.evaluate((element) => {
      const edge = element.getBoundingClientRect()
      return [...element.querySelectorAll('[data-settings-fact]')].map((row) => {
        const [name, value] = [...row.children].map((part) => part.getBoundingClientRect())
        return {
          beside: value.top < name.bottom,
          below: value.top >= name.bottom && Math.abs(value.left - name.left) < 1,
          within: name.left >= edge.left - 0.5 && value.right <= edge.right + 0.5,
        }
      })
    })
    expect(facts.length).toBeGreaterThan(15)
    expect(facts.filter((row) => !row.within)).toEqual([])
    expect(facts.filter((row) => !row.beside && !row.below)).toEqual([])

    // A function opens in place and stays within its list at any width.
    const list = adminWindow(page).locator('[data-system-feature-list]')
    await list.scrollIntoViewIfNeeded()
    await list.locator('[data-list-name]').nth(6).click()
    const shown = list.locator('[data-list-expansion]')
    await expect(shown).toContainText('capabilities.features.')
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the open function').toEqual([])
    expect(await withinItsList(shown)).toBe(true)
    await closeSettings(page)
  })

  test(`the audit trail of the administration stands in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openAdmin(page, 'Protokoll')
    const list = adminWindow(page).locator('[data-admin-audit-list]')
    await expect(list).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the list').toEqual([])
    // The place decides what a row says of an entry: a narrow one what
    // happened and how it ended, one with room the moment as well, a wide
    // one who acted and on what.
    const place = await placeOf(list)
    await expect(list.getByRole('columnheader').filter({ visible: true })).toHaveText(
      place < NARROW_BELOW
        ? ['Aktion', 'Ergebnis']
        : place < WIDE_FROM
          ? ['Zeitpunkt', 'Aktion', 'Ergebnis']
          : ['Zeitpunkt', 'Aktion', 'Akteur', 'Ressource', 'Ergebnis'],
    )

    // An entry opens in place and says what its row has no column for.
    await list.locator('[data-list-name]').nth(1).click()
    const shown = list.locator('[data-list-expansion]')
    await expect(shown.getByRole('button', { name: 'Ablauf' })).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the open entry').toEqual([])
    expect(await withinItsList(shown)).toBe(true)
    await expect(shown.locator('[data-audit-fact="time"]')).toBeVisible({ visible: place < NARROW_BELOW })
    await expect(shown.locator('[data-audit-fact="actor"]')).toBeVisible({ visible: place < WIDE_FROM })

    // The run behind it opens in a sheet at the window's end: beside the
    // list where both fit, over the whole place where they do not.
    await shown.getByRole('button', { name: 'Ablauf' }).click()
    const opened = adminWindow(page).locator('[data-sheet="audit-run"]')
    await expect(opened.locator('[data-audit-step]').first()).toBeVisible()
    await adminWindow(page).evaluate((element) => Promise.all(
      element.getAnimations({ subtree: true }).map((animation) => animation.finished.catch(() => undefined)),
    ))
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the run').toEqual([])
    const room = await opened.evaluate((element) => {
      const layout = element.closest('[data-sheet-layout]')!
      const box = element.getBoundingClientRect()
      const frame = element.closest('[data-window]')!.getBoundingClientRect()
      return {
        fills: layout.hasAttribute('data-fill'),
        // Sheet and list need 42.5 rem to stand side by side.
        fits: layout.getBoundingClientRect().width >= 680,
        within: box.left >= frame.left - 1 && box.right <= frame.right + 1 && box.width >= 300,
      }
    })
    expect(room.within).toBe(true)
    expect(room.fills).toBe(!room.fits)
    // The key closes the sheet first, then the window.
    await page.keyboard.press('Escape')
    await expect(opened).toHaveCount(0)
    await closeSettings(page)
  })

  test(`the access tokens stand in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openSettings(page, 'Zugriffstokens')
    const list = settingsWindow(page).locator('[data-access-tokens-list]')
    await expect(list).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the list').toEqual([])
    const place = await placeOf(list)
    await list.locator('[data-list-name]').first().click()
    const shown = list.locator('[data-list-expansion]')
    await expect(shown.getByRole('button', { name: 'Widerrufen' })).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the open row').toEqual([])
    expect(await withinItsList(shown)).toBe(true)
    // The open row repeats what the row has no column for, and no more.
    await expect(shown.locator('[data-token-fact]').filter({ visible: true })).toHaveText(
      place < NARROW_BELOW
        ? [/^Geltungsbereiche/, /^Erstellt/, /^Zuletzt verwendet/]
        : place < WIDE_FROM
          ? [/^Erstellt/, /^Zuletzt verwendet/]
          : [/^Erstellt/],
    )
    await closeSettings(page)
  })

  test(`the workspaces of the administration stand in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openAdmin(page, 'Arbeitsbereiche')
    const list = adminWindow(page).locator('[data-admin-workspaces-list]')
    await expect(list).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the list').toEqual([])
    await expect(list.getByRole('columnheader').filter({ visible: true })).toHaveText(['Arbeitsbereich', 'Mitglieder'])

    // A workspace opens in a sheet at the window's end. Where list and
    // sheet fit side by side the list stays in use; where they do not, the
    // sheet takes the whole place and its head leads back.
    await list.locator('[data-list-name]').nth(1).click()
    const opened = adminWindow(page).locator('[data-sheet="workspace"]')
    await expect(opened.locator('[data-workspace-members]')).toBeVisible()
    await adminWindow(page).evaluate((element) => Promise.all(
      element.getAnimations({ subtree: true }).map((animation) => animation.finished.catch(() => undefined)),
    ))
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the sheet').toEqual([])
    const room = await opened.evaluate((element) => {
      const layout = element.closest('[data-sheet-layout]')!
      const box = element.getBoundingClientRect()
      const frame = element.closest('[data-window]')!.getBoundingClientRect()
      return {
        fills: layout.hasAttribute('data-fill'),
        // Sheet and list need 42.5 rem to stand side by side.
        fits: layout.getBoundingClientRect().width >= 680,
        within: box.left >= frame.left - 1 && box.right <= frame.right + 1 && box.width >= 300,
      }
    })
    expect(room).toEqual({ fills: !room.fits, fits: room.fits, within: true })
    await expect(list).toBeVisible({ visible: room.fits })
    await expect(opened.locator('[data-sheet-back]')).toBeVisible({ visible: !room.fits })
    await expect(opened.locator('[data-sheet-close]')).toBeVisible({ visible: room.fits })

    // A member's row opens in place; what it shows stays within its list.
    await opened.locator('[data-workspace-members] [data-list-name]').first().click()
    const shown = opened.locator('[data-list-expansion]')
    await expect(shown.getByRole('combobox')).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-window]'), 'the open member').toEqual([])
    expect(await withinItsList(shown)).toBe(true)
    // The sheet goes first, the window after it.
    await page.keyboard.press('Escape')
    await expect(opened).toHaveCount(0)
    await closeSettings(page)
  })

  test(`the files of the resources stand in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openView(page, 'Ressourcen')
    const resources = page.locator('[data-resources]')
    await expect(resources.locator('[data-files-count]')).toHaveText('59 Dateien')
    await page.mouse.move(2, 2)
    await expect(page.getByRole('tooltip')).toHaveCount(0)
    expect.soft(await faults(page, '[data-resources]'), 'all files').toEqual([])

    // The list shows the columns its place has room for, and every fact
    // stands under its name.
    const place = await resources.locator('.inqtrix-sheet-beside').evaluate((element) => element.getBoundingClientRect().width)
    const columns = place < NARROW_BELOW
      ? ['Name', 'Im Wissen']
      : place < 896
        ? ['Name', 'Sammlung', 'Im Wissen']
        : ['Name', 'Sammlung', 'Größe', 'Hinzugefügt', 'Im Wissen']
    await expect(resources.getByRole('columnheader')).toHaveText(columns)
    const off = await resources.locator('[data-files-list]').evaluate((element) => {
      const shown = (cell: Element) => getComputedStyle(cell).display !== 'none'
      const lefts = (row: Element) => [...row.children].filter(shown).map((cell) => cell.getBoundingClientRect().left)
      const head = lefts(element.querySelector('[role="row"]')!)
      return [...element.querySelectorAll('[data-list-row]')].slice(0, 3)
        .flatMap((row) => lefts(row).map((left, at) => Math.round(Math.abs(left - head[at]))))
    })
    expect.soft(off.every((distance) => distance === 0), 'facts under their names').toBe(true)

    // With a file checked, the bar of the selection stands inside its place
    // with all it offers: with words where they have room, as signs where not.
    await resources.locator('[data-list-row]').first().getByRole('checkbox').click()
    const bar = page.locator('[data-selection-bar]')
    await expect(bar.getByRole('button', { name: 'Zum Wissen' })).toBeVisible()
    await page.mouse.move(2, 2)
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    const fit = await bar.evaluate((element) => {
      const room = element.parentElement!.getBoundingClientRect()
      const box = element.getBoundingClientRect()
      return {
        left: box.left - room.left,
        over: element.scrollWidth - element.clientWidth,
        right: room.right - box.right,
        words: [...element.querySelectorAll('[data-selection-word]')].map((word) => word.getBoundingClientRect().width > 1),
      }
    })
    expect.soft(fit.left, 'room left of the bar').toBeGreaterThanOrEqual(15.5)
    expect.soft(fit.right, 'room right of the bar').toBeGreaterThanOrEqual(15.5)
    expect.soft(fit.over, 'the bar holds what it offers').toBeLessThanOrEqual(0)
    expect.soft(fit.words, 'words of the bar').toEqual(Array(3).fill(place >= 544))
    expect.soft(await faults(page, '[data-resources]'), 'a file checked').toEqual([])
    await bar.locator('[data-selection-clear]').click()
    await expect(bar).toHaveCount(0)

    // In a collection, with its groups as cards; then as tiles.
    await resources.locator('[data-files-levels] .inqtrix-level-name').first().click()
    await expect(resources.locator('[data-files-count]')).toHaveText('50 Dateien')
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-resources]'), 'a collection').toEqual([])
    await resources.getByRole('button', { exact: true, name: 'Kacheln' }).click()
    await expect(resources.locator('[data-files-tiles]')).toBeVisible()
    expect.soft(await faults(page, '[data-resources]'), 'the tiles').toEqual([])
  })

  test(`the offer after an upload stands in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openView(page, 'Ressourcen')
    const resources = page.locator('[data-resources]')
    await resources.locator('[data-files-levels] .inqtrix-level-name').nth(2).click()
    await expect(resources.locator('[data-files-count]')).toHaveText('5 Dateien')
    const [chooser] = await Promise.all([
      page.waitForEvent('filechooser'),
      resources.locator('[data-files-upload]').click(),
    ])
    const note = (name: string) => ({ buffer: Buffer.from('Ein Vermerk zur Sache.\n', 'utf8'), mimeType: 'text/plain', name })
    await chooser.setFiles([note('notiz-eins.txt'), note('notiz-zwei.txt')])
    const offer = resources.locator('[data-upload-hint]')
    await expect(offer.locator('[data-upload-hint-ready]')).toHaveText('2 Dateien sind bereit.')
    await page.mouse.move(2, 2)
    await page.evaluate(() => Promise.all(document.getAnimations().map((animation) => animation.finished.catch(() => undefined))))
    expect.soft(await faults(page, '[data-resources]'), 'the offer').toEqual([])
    // What the offer says and its two buttons lie inside it, the buttons in
    // one row at its right end; it is as wide as the list below it.
    const fit = await offer.evaluate((element) => {
      const box = element.getBoundingClientRect()
      const within = (part: Element) => {
        const at = part.getBoundingClientRect()
        return at.left >= box.left - 0.5 && at.right <= box.right + 0.5 && at.top >= box.top - 0.5 && at.bottom <= box.bottom + 0.5
      }
      const buttons = [...element.querySelectorAll('button')].map((button) => button.getBoundingClientRect())
      const list = element.parentElement!.querySelector('[data-files-list]')!.getBoundingClientRect()
      return {
        asWide: Math.abs(box.left - list.left) <= 0.5 && Math.abs(box.right - list.right) <= 0.5,
        inside: [...element.querySelectorAll('p, button')].every(within),
        oneRow: new Set(buttons.map((button) => Math.round(button.top))).size === 1,
        toEnd: Math.round(box.right - buttons[buttons.length - 1].right),
      }
    })
    expect.soft(fit, 'the offer in its place').toEqual({ asWide: true, inside: true, oneRow: true, toEnd: 8 })
  })

  test(`the sheet of a collection on the server stands in a window of ${at}`, async ({ page }) => {
    // The demonstration has no server; the collection comes from the test
    // page of the knowledge, with its documents served here.
    const titles = Array.from({ length: 11 }, (_, number) => `Rahmenvertrag-Lieferanten-${String(number + 1).padStart(2, '0')}.pdf`)
    await page.route(
      (url) => url.pathname.startsWith('/v1/') || url.pathname.startsWith('/api/'),
      async (route) => {
        const { pathname } = new URL(route.request().url())
        const listed = pathname.match(/^\/v1\/knowledge\/collections\/(kc_fix|kc_shared)\/documents$/)
        if (listed) {
          await route.fulfill({
            json: {
              data: titles.map((title, number) => ({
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
    await page.setViewportSize(size)
    await installEmptyDeletionFeed(page)
    await page.goto('/browser-tests/fixtures/index-pause.html?embedded=file-a&own=1&placed=1')
    await page.getByRole('button', { name: 'Verträge 3' }).click()
    const sheet = page.locator('[data-sheet="index"]')
    await sheet.locator('[data-index-more]').click()
    await page.getByRole('menuitem', { name: 'Sammlung auf dem Server ansehen' }).click()
    await expect(sheet.locator('[data-collection-document]')).toHaveCount(8)
    const atRest = () => page.evaluate(() => Promise.all(
      document.getAnimations().map((animation) => animation.finished.catch(() => undefined)),
    ))
    await page.mouse.move(2, 2)
    await atRest()
    expect.soft(await faults(page, '[data-resources]'), 'the sheet of a collection').toEqual([])

    // The sheet lies beside the cards where both have room, and takes the
    // whole place where they do not.
    const room = await page.locator('[data-resources]').evaluate((element) => element.getBoundingClientRect().width)
    const width = await sheet.evaluate((element) => element.getBoundingClientRect().width)
    if (room < 680) expect.soft(Math.round(width), 'the sheet fills its place').toBe(Math.round(room))
    else expect.soft(room - width, 'the cards keep their share').toBeGreaterThanOrEqual(320)
    // With room to spare the sheet keeps its measure of 34rem.
    if (room >= 864) expect.soft(Math.round(width), 'the sheet keeps its measure').toBe(544)

    // A row open in place, with what its state means.
    await sheet.locator('[data-collection-document]').nth(1).locator('[data-list-name]').click()
    await expect(sheet.locator('[data-member-meaning]')).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-resources]'), 'a document open in place').toEqual([])

    // The choice of files to add.
    await sheet.locator('[data-index-add]').click()
    await sheet.locator('[data-choice-file] [data-list-check]').first().click()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-resources]'), 'the choice of files').toEqual([])

    // In the collection of another person, what adding means stands above
    // the choice.
    await page.goto('/browser-tests/fixtures/index-pause.html?shared=edit&placed=1')
    await page.getByRole('button', { name: /Geteilt/ }).click()
    await sheet.locator('[data-index-add]').click()
    await expect(sheet.locator('[data-collection-notice="adding"]')).toBeVisible()
    await sheet.locator('[data-choice-file] [data-list-check]').first().click()
    await page.mouse.move(2, 2)
    await atRest()
    expect.soft(await faults(page, '[data-resources]'), 'the choice of files with what adding means').toEqual([])
  })

  test(`the knowledge of the resources stands in a window of ${at}`, async ({ page }) => {
    await start(page, size)
    await openView(page, 'Ressourcen')
    const resources = page.locator('[data-resources]')
    await resources.getByRole('radio', { name: 'Wissen' }).click()
    const cards = resources.locator('[data-knowledge-cards] > *')
    await expect(cards).toHaveCount(3)
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-resources]'), 'the cards').toEqual([])

    // A card is at least 250 px wide, or as wide as its place lets it be;
    // cards of one row are as high as each other; no sentence is cut.
    const column = await resources.locator('[data-knowledge-cards]').evaluate((element) => element.getBoundingClientRect().width)
    const boxes = await cards.evaluateAll((all) => all.map((card) => {
      const box = card.getBoundingClientRect()
      return { height: Math.round(box.height), top: Math.round(box.top), width: Math.round(box.width) }
    }))
    expect.soft(Math.min(...boxes.map((box) => box.width)), 'the narrowest card').toBeGreaterThanOrEqual(Math.min(250, Math.round(column)))
    const rows = new Map<number, Set<number>>()
    for (const box of boxes) rows.set(box.top, (rows.get(box.top) ?? new Set()).add(box.height))
    expect.soft([...rows.values()].every((heights) => heights.size === 1), 'one height per row').toBe(true)
    const cut = await resources.locator('[data-index-files]').evaluateAll((all) => all.filter((one) => (
      one.scrollHeight > one.clientHeight + 1 || one.scrollWidth > one.clientWidth + 1
    )).length)
    expect.soft(cut, 'no sentence is cut').toBe(0)
    // The gallery keeps the page's width on a large screen.
    expect.soft(column, 'the page keeps its width').toBeLessThanOrEqual(PAGE_MAX - 32)

    // An index opened from its card stands in a sheet: beside the cards
    // where both have room, in their place where they do not.
    const atRest = () => page.evaluate(() => Promise.all(
      document.getAnimations().map((animation) => animation.finished.catch(() => undefined)),
    ))
    await cards.first().click()
    const sheet = page.locator('[data-sheet="index"]')
    await expect(sheet.locator('[data-index-files]')).toBeVisible()
    await page.mouse.move(2, 2)
    await atRest()
    expect.soft(await faults(page, '[data-resources]'), 'the sheet of an index').toEqual([])
    const room = await resources.evaluate((element) => element.getBoundingClientRect().width)
    const width = await sheet.evaluate((element) => element.getBoundingClientRect().width)
    if (room < 680) expect.soft(Math.round(width), 'the sheet fills its place').toBe(Math.round(room))
    else expect.soft(room - width, 'the cards keep their share').toBeGreaterThanOrEqual(320)
    // With room to spare the sheet keeps its measure of 34rem.
    if (room >= 864) expect.soft(Math.round(width), 'the sheet keeps its measure').toBe(544)

    // With a row open and the whole list shown, the state of a file is said
    // whole and the name of the file gives way.
    await sheet.locator('[data-index-file] [data-list-name]').first().click()
    await sheet.locator('[data-index-all]').click()
    await expect(sheet.locator('[data-index-file]')).toHaveCount(51)
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-resources]'), 'the whole list with a row open').toEqual([])
    const cutStates = await sheet.locator('[data-member-state] > span').evaluateAll((all) => all.filter((one) => (
      one.scrollWidth > one.clientWidth + 1
    )).length)
    expect.soft(cutStates, 'no state of a file is cut').toBe(0)
    const names = await sheet.locator('[data-index-file] [data-list-name]').evaluateAll((all) => (
      Math.min(...all.map((one) => one.getBoundingClientRect().width))
    ))
    expect.soft(names, 'the name of a file keeps room').toBeGreaterThanOrEqual(150)

    // The choice of files to add stands in the same sheet: a file's name
    // has its row to the end, and the foot keeps both of its buttons.
    await sheet.locator('[data-index-add]').click()
    await expect(sheet.locator('[data-choice-file]')).toHaveCount(8)
    await sheet.locator('[data-choice-file] [data-list-check]').first().click()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-resources]'), 'the choice of files').toEqual([])
    const reach = await sheet.locator('[data-choice-file]').first().evaluate((element) => (
      element.getBoundingClientRect().right - element.querySelector('[data-list-name]')!.getBoundingClientRect().right
    ))
    expect.soft(reach, 'the name of a file reaches the end of its row').toBeLessThanOrEqual(8)

    await page.keyboard.press('Escape')
    await expect(sheet).toHaveCount(0)
    await expect(cards).toHaveCount(3)

    // The sheet in which an index is created stands in the same place, in
    // each of its three steps.
    await resources.locator('[data-knowledge-new]').click()
    await expect(sheet.locator('[data-index-create="content"]')).toBeVisible()
    await page.mouse.move(2, 2)
    await atRest()
    expect.soft(await faults(page, '[data-resources]'), 'creating an index: the content').toEqual([])
    await sheet.locator('[data-choice-kind="collection"]').nth(1).getByRole('checkbox').click()
    await sheet.locator('[data-create-next]').click()
    await expect(sheet.locator('[data-create-method]')).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-resources]'), 'creating an index: the method').toEqual([])
    await sheet.locator('[data-create-next]').click()
    await expect(sheet.locator('[data-create-review]')).toBeVisible()
    await page.mouse.move(2, 2)
    expect.soft(await faults(page, '[data-resources]'), 'creating an index: the review').toEqual([])
    await page.keyboard.press('Escape')
    await expect(sheet).toHaveCount(0)
  })

  test(`the sheet of a file and its large view stand in a window of ${at}`, async ({ browserName, page }) => {
    // The test browser's Firefox loses the page once a PDF document starts
    // to load: there the sheet is measured with a file that has no pages.
    const drawsPdf = browserName !== 'firefox'
    const file = drawsPdf ? 'Datenminimierung-KI.pdf' : 'Demo-1.docx'
    const atRest = () => page.evaluate(() => Promise.all(
      document.getAnimations().map((animation) => animation.finished.catch(() => undefined)),
    ))
    await start(page, size)
    await openView(page, 'Ressourcen')
    const resources = page.locator('[data-resources]')
    await resources.locator('[data-list-row]').filter({ hasText: file }).locator('[data-list-name]').click()
    const sheet = page.locator('[data-sheet="file"]')
    await expect(sheet.locator('[data-file-facts]')).toBeVisible()
    if (drawsPdf) await expect(sheet.locator('[data-pdf-page] canvas').first()).toBeVisible()
    await page.mouse.move(2, 2)
    await atRest()
    expect.soft(await faults(page, '[data-resources]'), 'the sheet').toEqual([])

    // The sheet lies beside the list where both have room, and takes the
    // whole place where they do not; a page never needs to be rolled sideways.
    const room = await resources.evaluate((element) => element.getBoundingClientRect().width)
    const width = await sheet.evaluate((element) => element.getBoundingClientRect().width)
    if (room < 680) expect.soft(Math.round(width), 'the sheet fills its place').toBe(Math.round(room))
    else expect.soft(room - width, 'the list keeps its share').toBeGreaterThanOrEqual(320)
    if (drawsPdf) {
      const rolls = await sheet.locator('[data-pdf-view]').evaluate((view) => view.scrollWidth - view.clientWidth)
      expect.soft(rolls, 'a page fits the sheet').toBeLessThanOrEqual(0)
    }

    // The large view has the screen but for the window's margin; on a phone
    // it has all of it.
    await sheet.locator('[data-file-large]').click()
    const large = page.locator('[data-window][data-size="full"]')
    await expect(large).toBeVisible()
    if (drawsPdf) await expect(large.locator('[data-pdf-page] canvas').first()).toBeVisible()
    await atRest()
    const box = await large.boundingBox()
    const margin = size.width < 640 ? 0 : 48
    expect.soft(Math.round(box?.width ?? 0), 'the width of the large view').toBe(size.width - margin)
    expect.soft(Math.round(box?.height ?? 0), 'the height of the large view').toBe(size.height - margin)
    expect.soft(await faults(page, '[data-window]'), 'the large view').toEqual([])
    if (drawsPdf) {
      // A page is no wider than it reads well and never needs to be rolled
      // sideways; the strip of all pages stands beside them where the view
      // has room for it.
      const view = large.locator('[data-pdf-view]')
      const page1 = await large.locator('[data-pdf-page]').first().evaluate((element) => element.getBoundingClientRect().width)
      expect.soft(page1, 'a page is no wider than it reads well').toBeLessThanOrEqual(882)
      expect.soft(await view.evaluate((element) => element.scrollWidth - element.clientWidth), 'a page fits the large view').toBeLessThanOrEqual(0)
      const strip = large.locator('[data-pdf-rail]')
      if (size.width - margin < NARROW_BELOW) await expect.soft(strip, 'no strip in a narrow view').toBeHidden()
      else await expect.soft(strip, 'the strip of all pages').toBeVisible()
    }
  })
}

test('a setting names itself above its control where the window is narrow', async ({ page }) => {
  // A window of 720 px leaves its content some 500 px: the name and what it
  // does stand above the control and keep the line's whole width.
  await start(page, { height: 1024, width: 768 })
  await openSettings(page, 'Allgemein')
  const row = settingsWindow(page).locator('[data-settings-row]').nth(1)
  const boxes = await row.evaluate((element) => {
    const [words, control] = [...element.children].map((child) => child.getBoundingClientRect())
    return { control: { left: control.left, top: control.top }, row: element.getBoundingClientRect().width, words: { bottom: words.bottom, left: words.left, width: words.width } }
  })
  expect(boxes.control.top).toBeGreaterThanOrEqual(boxes.words.bottom)
  expect(boxes.control.left).toBeCloseTo(boxes.words.left, 0)
  expect(boxes.words.width).toBeCloseTo(boxes.row, 0)
  await closeSettings(page)

  // With room for both, the control stands at the end of the line.
  await page.setViewportSize({ height: 820, width: 1366 })
  await openSettings(page, 'Allgemein')
  const beside = await settingsWindow(page).locator('[data-settings-row]').nth(1).evaluate((element) => {
    const [words, control] = [...element.children].map((child) => child.getBoundingClientRect())
    return control.left >= words.right && Math.abs((control.top + control.height / 2) - (words.top + words.height / 2)) < 2
  })
  expect(beside).toBe(true)
})

test('the search of a narrow page waits behind its lens', async ({ page }) => {
  await start(page, { height: 844, width: 390 })
  await openView(page, 'Vorlagen')
  const head = templates(page).locator('[data-page-head]')
  const lens = head.getByRole('button', { name: 'Vorlagen durchsuchen' })
  const field = head.getByRole('searchbox', { name: 'Vorlagen durchsuchen' })
  await expect(head.getByRole('heading', { name: 'Vorlagen' })).toBeVisible()
  await expect(lens).toHaveAttribute('aria-expanded', 'false')

  // The lens opens the field in the head's row and hands it the keyboard;
  // the page's name steps aside for it.
  await lens.click()
  await expect(field).toBeFocused()
  await expect(head.getByRole('heading', { name: 'Vorlagen' })).toBeHidden()
  await expect(lens).toBeHidden()
  await page.keyboard.type('Sprechzettel')
  await expect(templates(page).locator('[data-card]')).toHaveCount(1)
  expect(await faults(page, '[data-templates]')).toEqual([])

  // The cross empties the field and leaves the keyboard in it.
  await head.getByRole('button', { name: 'Suche leeren' }).click()
  await expect(field).toHaveValue('')
  await expect(field).toBeFocused()
  await page.keyboard.type('Sprechzettel')

  // Escape empties the field first, then closes it and returns to the lens.
  await page.keyboard.press('Escape')
  await expect(field).toHaveValue('')
  await expect(field).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(lens).toBeFocused()
  await expect(head.getByRole('heading', { name: 'Vorlagen' })).toBeVisible()

  // An empty field that loses the keyboard closes; one with a query stays.
  await lens.click()
  await head.locator('[data-template-new]').focus()
  await expect(field).toBeHidden()
  await lens.click()
  await page.keyboard.type('Sprechzettel')
  await head.locator('[data-template-new]').focus()
  await expect(field).toBeVisible()
  await expect(field).toHaveValue('Sprechzettel')
})
