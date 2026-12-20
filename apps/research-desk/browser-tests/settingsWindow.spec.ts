import { expect, test, type Page } from '@playwright/test'

import {
  adminWindow,
  closeSettings,
  enableDemoMode,
  installBackendFreeDiscoveryRoutes,
  openAccountMenu,
  openAdmin,
  openSettings,
  openView,
  settingsWindow,
} from './demoApp'

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.clear()
    window.sessionStorage.clear()
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
})

async function open(page: Page) {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await expect(page.locator('[data-frame]')).toBeVisible({ timeout: 30_000 })
}

const title = (page: Page) => settingsWindow(page).getByRole('heading', { level: 2 }).filter({ visible: true })
const entry = (page: Page, name: string) => settingsWindow(page).getByRole('navigation').getByRole('button', { exact: true, name })
const entries = (page: Page) => settingsWindow(page).locator('[data-settings-entry]')
const body = (page: Page) => settingsWindow(page).locator('.inqtrix-window-body')

/** Waits for the window's motion to end, so that its size can be read. */
async function settled(page: Page) {
  await page.locator('[data-window-layer]').evaluate((layer) => Promise.all(
    [layer, layer.firstElementChild!].flatMap((element) => element.getAnimations()).map((animation) => animation.finished),
  ))
}

function windowSize(page: Page) {
  return page.locator('[data-window]').evaluate((element) => {
    const box = element.getBoundingClientRect()
    return { height: box.height, width: box.width }
  })
}

test('the settings open as a window over the work, which stays as it is behind it', async ({ page }) => {
  await open(page)
  await enableDemoMode(page)
  await openView(page, 'Editor')
  const text = page.getByRole('textbox', { exact: true, name: 'Dokumentinhalt' })
  await expect(text).toBeVisible()
  await text.evaluate((element) => {
    element.dataset.kept = 'yes'
  })

  await openSettings(page, 'Darstellung')
  await expect(settingsWindow(page)).toHaveAccessibleName('Einstellungen Darstellung')
  await expect(title(page)).toHaveText('Darstellung')
  // The Editor behind the window is the same one, and out of reach.
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')
  await expect(page.locator('#root')).toHaveAttribute('inert', '')
  await expect(text).toHaveAttribute('data-kept', 'yes')
  await expect(entry(page, 'Darstellung')).toHaveAttribute('aria-current', 'page')

  await page.keyboard.press('Escape')
  await expect(page.locator('[data-window-layer]')).toHaveCount(0)
  await expect(page.locator('#root')).not.toHaveAttribute('inert')
  await expect(page.locator('[data-account-trigger]:visible')).toBeFocused()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'editor')
  await expect(text).toHaveAttribute('data-kept', 'yes')
  // The account does not show the settings as a place any more.
  await expect(page.locator('[data-account-trigger]:visible')).not.toHaveAttribute('data-current')
})

test('every section is an entry of one list, in its group, and opens under its name in the size it needs', async ({ page }) => {
  await page.setViewportSize({ height: 900, width: 1400 })
  await open(page)

  // Without an account and without the demo: no sharing, no tokens, no
  // administration. The first time the window shows the first section, and
  // the focus stands on its entry.
  await openSettings(page)
  await expect(settingsWindow(page)).toHaveAccessibleName('Einstellungen Allgemein')
  await expect(title(page)).toHaveText('Allgemein')
  await expect(entry(page, 'Allgemein')).toBeFocused()
  await expect(entries(page)).toHaveText(['Allgemein', 'Sicherheit', 'Gedächtnis des Agenten', 'Darstellung', 'Verbindung', 'Lizenzen'])
  await expect(settingsWindow(page).locator('[data-settings-data]')).toHaveText('Echte Daten')
  await closeSettings(page)

  await enableDemoMode(page)
  await openSettings(page)
  await expect(settingsWindow(page).locator('[data-settings-data]')).toHaveText('Demo-Daten')
  const groups = await settingsWindow(page).locator('[data-settings-group]').evaluateAll((elements) => elements.map((group) => ({
    entries: [...group.querySelectorAll('[data-settings-entry]')].map((row) => row.querySelector('span')!.textContent),
    name: group.querySelector('h3')!.textContent,
  })))
  // The settings are every person's: administration is not among them.
  expect(groups).toEqual([
    { entries: ['Allgemein', 'Sicherheit', 'Gedächtnis des Agenten', 'Freigaben', 'Zugriffstokens'], name: 'Konto' },
    { entries: ['Darstellung', 'Verbindung'], name: 'App' },
    { entries: ['Lizenzen'], name: 'Über' },
  ])

  // An entry stands like a row of the sidebar: 26 px, its icon before its name.
  await settled(page)
  const row = await entries(page).first().evaluate((element) => ({
    height: element.getBoundingClientRect().height,
    icon: element.firstElementChild!.tagName.toLowerCase(),
  }))
  expect(row).toEqual({ height: 26, icon: 'svg' })

  // A section of the settings that is a form reads in a column; the access
  // tokens are a list and take the width, as the lists of the administration
  // do. All of them stand in the same wide window, whose size never changes.
  for (const name of groups.flatMap((group) => group.entries) as string[]) {
    await settingsWindow(page).locator('[data-settings-entry]').filter({ hasText: name }).click()
    await expect(title(page), name).toHaveText(name)
    await expect(settingsWindow(page).locator('[data-settings-entry][aria-current="page"]'), name).toHaveText(new RegExp(`^${name}`))
    await expect(settingsWindow(page).locator('[data-settings-content]'), name).not.toBeEmpty()
    await settled(page)
    expect(await windowSize(page), name).toEqual({ height: 760, width: 1180 })
    const width = await settingsWindow(page).locator('[data-settings-content]').evaluate((element) => element.getBoundingClientRect().width)
    if (name === 'Zugriffstokens') expect(width, name).toBeGreaterThan(900)
    else expect(width, name).toBe(720)
  }
})

test('the administration is a window of its own, offered below the settings to those who administer', async ({ page }) => {
  await page.setViewportSize({ height: 900, width: 1400 })
  await open(page)

  // Whoever does not administer finds no such entry: the settings come
  // first in the menu, then the switches.
  await openAccountMenu(page)
  const rows = () => page.getByRole('menu').locator('[role="menuitem"]:not([data-account-place])').evaluateAll(
    (items) => items.slice(0, 2).map((item) => item.querySelector('span')!.textContent),
  )
  expect(await rows()).toEqual(['Einstellungen', 'Projekt laden'])
  await expect(page.getByRole('menu').getByRole('menuitem', { exact: true, name: 'Admin' })).toHaveCount(0)
  await page.keyboard.press('Escape')

  // The demo administers. The entry stands right below the settings, before
  // the places of the library.
  await enableDemoMode(page)
  await openAccountMenu(page)
  expect(await rows()).toEqual(['Einstellungen', 'Admin'])
  const order = await page.getByRole('menu').evaluate((menu) => {
    const top = (selector: string) => menu.querySelector(selector)!.getBoundingClientRect().top
    return [top('[data-account-identity]'), top('[data-account-admin]'), top('[data-account-switch="theme"]'), top('[data-account-places]')]
  })
  expect([...order].sort((a, b) => a - b)).toEqual(order)
  await page.keyboard.press('Escape')
  await expect(page.getByRole('menu')).toHaveCount(0)

  // The window opens on its first section in the size for tables and keeps
  // it: every section is a table.
  await openAdmin(page)
  await expect(adminWindow(page)).toHaveAccessibleName('Admin Benutzer')
  const groups = await adminWindow(page).locator('[data-settings-group]').evaluateAll((elements) => elements.map((group) => ({
    entries: [...group.querySelectorAll('[data-settings-entry]')].map((row) => row.querySelector('span')!.textContent),
    name: group.querySelector('h3')!.textContent,
  })))
  expect(groups).toEqual([{ entries: ['Benutzer', 'Arbeitsbereiche', 'Kontingente', 'System', 'Protokoll'], name: 'Admin' }])
  // Beside the open section the list is named by its one group.
  await expect(adminWindow(page).locator('[data-settings-group] h3')).toBeVisible()
  const heading = adminWindow(page).getByRole('heading', { level: 2 }).filter({ visible: true })
  for (const name of groups[0].entries as string[]) {
    await adminWindow(page).locator('[data-settings-entry]').filter({ hasText: name }).click()
    await expect(heading, name).toHaveText(name)
    await expect(adminWindow(page).locator('[data-settings-content]'), name).not.toBeEmpty()
    await settled(page)
    expect(await windowSize(page), name).toEqual({ height: 760, width: 1180 })
    expect(await adminWindow(page).locator('[data-settings-content]').evaluate((element) => element.getBoundingClientRect().width), name).toBeGreaterThan(900)
    // The size is the one the widest table needs: once a section has loaded,
    // nothing in it that can roll sideways has anything to roll.
    // What rolls is named, so a failure says where to look. A table set in
    // a fallback font is wider than in the app's own: the fonts are in first.
    await page.evaluate(() => document.fonts.ready.then(() => undefined))
    await expect.poll(() => adminWindow(page).locator('[data-settings-content]').evaluate((content) => (
      [content, ...content.querySelectorAll('*')]
        .filter((element) => element === content || /auto|scroll/.test(getComputedStyle(element).overflowX))
        .filter((element) => element.scrollWidth - element.clientWidth > 1)
        .map((element) => (
          `${element.scrollWidth - element.clientWidth} px in ${element.tagName.toLowerCase()}.${String(element.className).slice(0, 80)}`
          + ` of ${element.clientWidth} px, fonts ${document.fonts.status}, text "${(element.textContent ?? '').slice(0, 80)}"`
        ))
    )), name).toEqual([])
  }

  // Each window remembers its own section.
  await closeSettings(page)
  await expect(page.locator('[data-account-trigger]:visible')).toBeFocused()
  await openSettings(page, 'Lizenzen')
  await closeSettings(page)
  await openAdmin(page)
  await expect(heading).toHaveText('Protokoll')
  await closeSettings(page)
  await openSettings(page, 'Lizenzen')
  await expect(title(page)).toHaveText('Lizenzen')
})

test('the window remembers its section and how far it was rolled, and the keyboard walks its entries', async ({ page }) => {
  await page.route(/\/v1\/agent\/memory(?:\/candidates)?$/, route => route.fulfill({ status: 404 }))
  await page.route('**/v1/agent/memory/feedback?*', route => route.fulfill({ json: { data: [] } }))
  await page.setViewportSize({ height: 500, width: 1280 })
  await open(page)
  await openSettings(page, 'Gedächtnis des Agenten')
  await expect(title(page)).toHaveText('Gedächtnis des Agenten')
  // Without a memory service the page says so and names no mode of one.
  await expect(page.locator('[data-memory-state="service"]')).toHaveText('Nicht verfügbar')
  await expect(page.locator('[data-memory-mode]')).toHaveCount(0)
  await expect.poll(() => body(page).evaluate((element) => element.scrollHeight - element.clientHeight)).toBeGreaterThan(120)
  await body(page).evaluate((element) => element.scrollTo({ top: 120 }))
  await expect.poll(() => body(page).evaluate((element) => Math.round(element.scrollTop))).toBe(120)

  await entry(page, 'Lizenzen').click()
  await expect(title(page)).toHaveText('Lizenzen')
  expect(await body(page).evaluate((element) => Math.round(element.scrollTop))).toBe(0)
  await entry(page, 'Gedächtnis des Agenten').click()
  await expect.poll(() => body(page).evaluate((element) => Math.round(element.scrollTop))).toBe(120)

  // Closed and opened again, the window shows the same section at the same place.
  await closeSettings(page)
  await openSettings(page)
  await expect(title(page)).toHaveText('Gedächtnis des Agenten')
  await expect.poll(() => body(page).evaluate((element) => Math.round(element.scrollTop))).toBe(120)
  await expect(entry(page, 'Gedächtnis des Agenten')).toBeFocused()

  // Up and down walk the entries, Home and End reach the first and the last; Enter opens.
  await page.keyboard.press('ArrowDown')
  await expect(entry(page, 'Darstellung')).toBeFocused()
  await page.keyboard.press('End')
  await expect(entry(page, 'Lizenzen')).toBeFocused()
  await page.keyboard.press('Home')
  await expect(entry(page, 'Allgemein')).toBeFocused()
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('Enter')
  await expect(title(page)).toHaveText('Sicherheit')
})

test('a dialog in the window closes alone on Escape, and the demo switch keeps the window open', async ({ page }) => {
  await open(page)
  await openSettings(page, 'Allgemein')
  const demo = settingsWindow(page).getByRole('switch', { name: 'Demo-Modus' })
  await expect(demo).not.toBeChecked()
  await demo.click()
  await expect(demo).toBeChecked()
  await expect(title(page)).toHaveText('Allgemein')
  await expect(settingsWindow(page).locator('[data-settings-data]')).toHaveText('Demo-Daten')
  // The demo brought the sections of an account.
  await expect(entries(page)).toHaveCount(8)

  await entry(page, 'Zugriffstokens').click()
  await settingsWindow(page).getByRole('button', { name: 'Token erstellen' }).click()
  const dialog = page.getByRole('dialog', { name: 'Zugriffstoken erstellen' })
  await expect(dialog).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog).toHaveCount(0)
  await expect(title(page)).toHaveText('Zugriffstokens')
  await expect(page.locator('[data-window-layer]')).toHaveAttribute('data-state', 'open')

  // In the administration the run behind an entry of the audit trail opens
  // as a sheet within the window, not over the whole screen, and Escape
  // closes the sheet alone. That holds with less motion too, where the
  // window does not move into place.
  await closeSettings(page)
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await openAdmin(page, 'Protokoll')
  const trail = adminWindow(page).locator('[data-admin-audit-list]')
  await trail.locator('[data-list-row]').filter({ hasText: 'Lauf abgeschlossen' }).locator('[data-list-name]').click()
  await trail.locator('[data-list-expansion]').getByRole('button', { name: 'Ablauf' }).click()
  const sheet = adminWindow(page).locator('[data-sheet="audit-run"]')
  await expect(sheet).toBeVisible()
  // The sheet slides in; once it stands, it lies within the window.
  await expect.poll(() => sheet.evaluate((element) => {
    const box = element.getBoundingClientRect()
    const frame = document.querySelector('[data-window]')!.getBoundingClientRect()
    return box.left >= frame.left && box.right <= frame.right && box.top >= frame.top && box.bottom <= frame.bottom
  })).toBe(true)
  await page.keyboard.press('Escape')
  await expect(sheet).toHaveCount(0)
  await expect(adminWindow(page).getByRole('heading', { level: 2 }).filter({ visible: true })).toHaveText('Protokoll')
  await expect(page.locator('[data-window-layer]')).toHaveAttribute('data-state', 'open')

  await page.keyboard.press('Escape')
  await expect(page.locator('[data-window-layer]')).toHaveCount(0)
})

test('turning the demo on over unsaved work asks in the row first', async ({ page }) => {
  await open(page)
  await openView(page, 'Editor')
  await page.getByRole('button', { name: 'Neues Dokument' }).first().click()
  await expect(page.locator('[data-account-unsaved]:visible')).toHaveCount(1)

  await openSettings(page, 'Allgemein')
  const demo = settingsWindow(page).getByRole('switch', { name: 'Demo-Modus' })
  await demo.click()
  const question = settingsWindow(page).locator('[data-demo-question]')
  await expect(question).toContainText('Nicht gespeicherte Änderungen gehen dabei verloren.')
  await expect(settingsWindow(page).locator('[data-settings-data]')).toHaveText('Echte Daten')
  await question.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(demo).not.toBeChecked()
  await expect(settingsWindow(page).locator('[data-settings-data]')).toHaveText('Echte Daten')

  await demo.click()
  await question.getByRole('button', { name: 'Demo laden' }).click()
  await expect(demo).toBeChecked()
  await expect(settingsWindow(page).locator('[data-settings-data]')).toHaveText('Demo-Daten')
})

test('the choices of a section are one kind of switch, and a colour is a swatch that names itself', async ({ page }) => {
  await open(page)
  await openSettings(page, 'Allgemein')
  await expect(settingsWindow(page).getByRole('radiogroup', { name: 'Sprache' })).toBeVisible()
  // The switch takes its name from the language it sets, so the test holds it by its place.
  const language = settingsWindow(page).getByRole('radiogroup').first()
  await expect(language.getByRole('radio')).toHaveText(['Deutsch', 'English'])
  await expect(language.getByRole('radio', { name: 'Deutsch' })).toBeChecked()
  expect(await language.evaluate((element) => ({
    height: element.getBoundingClientRect().height,
    track: element.classList.contains('inqtrix-segmented'),
  }))).toEqual({ height: 26, track: true })
  // Left and right choose the neighbour; the names of the sections follow the language.
  await language.getByRole('radio', { name: 'Deutsch' }).focus()
  await page.keyboard.press('ArrowRight')
  await expect(language.getByRole('radio', { name: 'English' })).toBeChecked()
  await expect(language.getByRole('radio', { name: 'English' })).toBeFocused()
  await expect(page.locator('html')).toHaveAttribute('lang', 'en')
  await expect(title(page)).toHaveText('General')
  await page.keyboard.press('ArrowLeft')
  await expect(page.locator('html')).toHaveAttribute('lang', 'de')

  const tiers = settingsWindow(page).getByRole('radiogroup', { name: 'Modell des Agenten' })
  await expect(tiers.getByRole('radio')).toHaveText(['Server', 'Stark', 'Ausgewogen', 'Schnell'])
  await tiers.getByRole('radio', { name: 'Stark' }).click()
  await expect(tiers.getByRole('radio', { name: 'Stark' })).toBeChecked()
  expect(await page.evaluate(() => localStorage.getItem('inqtrix.researchDesk.agentModelTier'))).toBe('high')

  await entry(page, 'Darstellung').click()
  const mode = settingsWindow(page).getByRole('radiogroup', { name: 'Darstellung' })
  await expect(mode.getByRole('radio')).toHaveText(['Hell', 'Dunkel', 'System'])
  await mode.getByRole('radio', { name: 'Dunkel' }).click()
  await expect(page.locator('html')).toHaveClass(/\bdark\b/)
  await mode.getByRole('radio', { name: 'Hell' }).click()
  await expect(page.locator('html')).not.toHaveClass(/\bdark\b/)

  const accent = settingsWindow(page).getByRole('radiogroup', { name: 'Akzentfarbe' })
  await expect(accent.getByRole('radio')).toHaveCount(5)
  await accent.getByRole('radio', { name: 'Slate' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme-preset', 'slate')
  await expect(accent.getByRole('radio', { name: 'Slate' })).toBeChecked()
  await expect(accent.locator('xpath=..').locator('[data-swatch-name]')).toHaveText('Slate')
  // A swatch grows a little under the pointer: measured at rest.
  await page.mouse.move(2, 2)
  await expect.poll(() => accent.getByRole('radio', { name: 'Slate' }).evaluate((element) => element.getBoundingClientRect().width)).toBe(26)
  const swatch = await accent.getByRole('radio', { name: 'Slate' }).evaluate((element) => {
    const box = element.getBoundingClientRect()
    const dot = getComputedStyle(element.firstElementChild!)
    return {
      colour: dot.backgroundColor !== 'rgba(0, 0, 0, 0)',
      // To a hundredth: at the end of its shrinking an engine may still
      // report a hair more than the swatch's size.
      height: Math.round(box.height * 100) / 100,
      round: Number.parseFloat(getComputedStyle(element).borderTopLeftRadius) >= box.width / 2,
    }
  })
  expect(swatch).toEqual({ colour: true, height: 26, round: true })
  await accent.getByRole('radio', { name: 'Inqtrix Petrol' }).click()
  await expect(page.locator('html')).toHaveAttribute('data-theme-preset', 'petrol')

  const contrast = settingsWindow(page).getByRole('switch', { name: 'Hoher Kontrast' })
  await contrast.click()
  await expect(page.locator('html')).toHaveAttribute('data-contrast-mode', 'high')
  await contrast.click()
  await expect(page.locator('html')).toHaveAttribute('data-contrast-mode', 'standard')
})

test('on a phone the settings fill the screen: the list first, then one section with the way back', async ({ page }) => {
  await page.setViewportSize({ height: 844, width: 390 })
  await open(page)
  await openSettings(page)
  await settled(page)
  expect(await windowSize(page)).toEqual({ height: 844, width: 390 })
  await expect(title(page)).toHaveText('Einstellungen')
  await expect(entry(page, 'Darstellung')).toBeVisible()
  await expect(settingsWindow(page).locator('[data-settings-group] h3').first()).toBeVisible()
  await expect(settingsWindow(page).locator('[data-settings-content]')).toBeHidden()
  // An entry is high enough for a finger.
  expect(await entry(page, 'Darstellung').evaluate((element) => element.getBoundingClientRect().height)).toBe(34)

  await entry(page, 'Darstellung').click()
  await expect(title(page)).toHaveText('Darstellung')
  await expect(settingsWindow(page).getByRole('navigation')).toBeHidden()
  await expect(settingsWindow(page).getByRole('radiogroup', { name: 'Akzentfarbe' })).toBeVisible()
  const back = settingsWindow(page).getByRole('button', { name: 'Zurück' })
  await expect(back).toBeFocused()
  // Nothing reaches past the screen.
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  expect(await body(page).evaluate((element) => element.scrollWidth - element.clientWidth)).toBe(0)

  await back.click()
  await expect(title(page)).toHaveText('Einstellungen')
  await expect(entry(page, 'Darstellung')).toBeFocused()
  await settingsWindow(page).getByRole('button', { name: 'Schließen' }).click()
  await expect(page.locator('[data-window-layer]')).toHaveCount(0)
  // The drawer closed for the settings; the focus returns to its button.
  await expect(page.locator('[data-frame-drawer]')).toHaveCount(0)
  await expect(page.locator('[data-frame-corner] button').first()).toBeFocused()

  // The administration's one group carries the window's name. The list's
  // head shows that name here, so it stands once, and the entries start one
  // spacing step below the head.
  await page.setViewportSize({ height: 900, width: 1400 })
  await enableDemoMode(page)
  await page.setViewportSize({ height: 844, width: 390 })
  await openAdmin(page)
  await settled(page)
  const list = adminWindow(page).getByRole('navigation')
  await expect(list.getByRole('heading', { level: 2 })).toHaveText('Admin')
  await expect(list.locator('[data-settings-group] h3')).toBeHidden()
  const gap = await list.evaluate((nav) => {
    const head = nav.querySelector('.inqtrix-window-head')!.getBoundingClientRect()
    return nav.querySelector('[data-settings-entry]')!.getBoundingClientRect().top - head.bottom
  })
  expect(gap).toBe(8)
})

test('waiting invitations open the settings at the shares, and a refused sign-out at the security', async ({ page }) => {
  await open(page)
  await enableDemoMode(page)
  // The demo seeds invitations that wait: the account counts them, and the
  // settings open where they are.
  await expect(page.locator('[data-account-trigger]:visible [data-account-badge]')).toBeVisible()
  await openSettings(page)
  await expect(title(page)).toHaveText('Freigaben')
  const shares = settingsWindow(page).locator('[data-settings-entry="sharing"]')
  await expect(shares).toHaveAccessibleName(/^Freigaben, \d+ Einladung(en warten| wartet)$/)
  await expect(shares.locator('.inqtrix-count')).toBeVisible()
  await closeSettings(page)

  await page.route('**/api/auth/logout', (route) => route.fulfill({ body: 'refused', status: 500 }))
  await openAccountMenu(page)
  await page.getByRole('menu').getByRole('menuitem', { name: 'Abmelden' }).click()
  await expect(title(page)).toHaveText('Sicherheit')
})

test('demo memory keeps edits, search, feedback and preferences away from the account', async ({ page }) => {
  const calls: string[] = []
  await page.route(/\/v1\/agent\/(?:memory|runs)/, route => {
    calls.push(route.request().method())
    return route.fulfill({ status: 503 })
  })
  await open(page)
  await enableDemoMode(page)
  await openSettings(page, 'Gedächtnis des Agenten')
  const panel = settingsWindow(page)
  const stored = () => page.evaluate(() => localStorage.getItem('inqtrix.researchDesk.agentMemoryEnabled'))
  const original = await stored()
  await panel.getByRole('switch', { name: 'Gedächtnis nutzen' }).click()
  expect(await stored()).toBe(original)
  const items = panel.getByRole('textbox', { name: 'Inhalt der Erinnerung' })
  await expect(items).toHaveCount(1)
  await items.first().fill('Bitte in Stichpunkten antworten.')
  await panel.getByRole('button', { name: 'Speichern', exact: true }).click()
  await panel.getByRole('button', { name: 'Erinnerung als hilfreich bewerten' }).click()
  await expect(panel.getByText('Positiv', { exact: true })).toBeVisible()
  await panel.getByRole('button', { name: 'Annehmen', exact: true }).click()
  await expect(items).toHaveCount(2)
  await panel.getByRole('searchbox').fill('Stichpunkten')
  await expect(items).toHaveCount(1)
  await expect(items.first()).toHaveValue('Bitte in Stichpunkten antworten.')
  await panel.getByRole('searchbox').fill('')
  await expect(items).toHaveCount(2)
  await panel.getByRole('button', { name: 'Alle löschen', exact: true }).click()
  await page.getByRole('dialog', { name: 'Alle Erinnerungen löschen?' }).getByRole('button', { name: 'Löschen', exact: true }).click()
  await expect(items).toHaveCount(0)
  expect(calls).toEqual([])
})

test('a late memory response stays out of the demo and a failed return shows no sample rows', async ({ page }) => {
  const panel = settingsWindow(page)
  const service = panel.locator('[data-memory-state="service"]')
  const item = panel.getByRole('textbox', { name: 'Inhalt der Erinnerung' })
  const demo = panel.getByRole('switch', { name: 'Demo-Modus' })
  let respond!: () => void
  const pause = new Promise<void>(resolve => { respond = resolve })
  let failedReturn = false
  let reads = 0
  await page.route('**/v1/agent/memory**', async route => {
    if (new URL(route.request().url()).pathname !== '/v1/agent/memory') return route.fulfill({ json: { data: [] } })
    reads += 1
    if (failedReturn) return route.fulfill({ status: 503 })
    await pause
    return route.fulfill({ json: {
      data: [{ id: 'test-entry', content: 'Antwort des Kontos' }],
      status: { available: true, mode: 'candidate_only', provider: 'Test' },
    } })
  })
  await open(page)
  await openSettings(page, 'Gedächtnis des Agenten')
  // Development mode may start the effect twice. Hold every initial read.
  await expect.poll(() => reads).toBeGreaterThan(0)
  await entry(page, 'Allgemein').click()
  const initialReads = reads
  await demo.click()
  await expect(demo).toBeChecked()
  await entry(page, 'Gedächtnis des Agenten').click()
  await expect(item).toHaveValue('Beginne Berichte mit einem kurzen Fazit.')
  const arrived = page.waitForResponse(response => response.url().endsWith('/v1/agent/memory') && response.ok())
  respond()
  await arrived
  await settled(page)
  await expect(item).toHaveValue('Beginne Berichte mit einem kurzen Fazit.')
  expect(reads).toBe(initialReads)
  failedReturn = true
  await entry(page, 'Allgemein').click()
  await demo.click()
  await expect(demo).not.toBeChecked()
  await entry(page, 'Gedächtnis des Agenten').click()
  await expect(panel.getByRole('alert')).toBeVisible()
  await expect(service).toHaveText('Nicht verfügbar')
  await expect(item).toHaveCount(0)
  expect(reads).toBeGreaterThan(initialReads)
})
