import { expect, test, type Locator, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: are the templates one gallery of rules and skills whose
// cards say what a template is, how it is called and where it counts; does a
// card open its template in the sheet beside the gallery, where it is
// written, saved, copied and deleted; and do unsaved changes never go
// without the person's word?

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

/** Opens the templates of the demo: three instructions, two functions and two skills. */
async function open(page: Page) {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Vorlagen')
  await expect(templates(page)).toBeVisible()
  await page.mouse.move(2, 2)
}

const templates = (page: Page) => page.locator('[data-templates]')
const cards = (page: Page) => templates(page).locator('[data-card]')
const card = (page: Page, title: string) => cards(page).filter({ has: page.locator('[data-card-title]', { hasText: title }) })
const sheet = (page: Page) => page.locator('[data-sheet]')
const kindSwitch = (page: Page) => page.getByRole('radiogroup', { name: 'Art der Vorlagen' })
const state = (page: Page) => sheet(page).locator('.inqtrix-state')
const save = (page: Page) => sheet(page).locator('[data-template-save]')
const unsavedQuestion = (page: Page) => page.getByRole('dialog', { name: 'Ungespeicherte Änderungen' })

/** Waits until sheet and gallery stand: the sheet's motion has ended. */
async function settled(page: Page) {
  await page.evaluate(() => Promise.all(
    [...document.querySelectorAll('[data-sheet], .inqtrix-sheet-slot')]
      .flatMap((element) => element.getAnimations())
      .map((animation) => animation.finished),
  ))
}

async function openCard(page: Page, title: string) {
  await card(page, title).click()
  await expect(page.getByRole('complementary', { name: title })).toBeVisible()
  await settled(page)
}

/** Opens the sheet's menu "more". A menu still fading out swallows a click
 * on its trigger, and a test clicks faster than the fade: it waits. */
async function openMore(page: Page) {
  await expect(page.getByRole('menu')).toHaveCount(0)
  await sheet(page).locator('[data-template-more]').click()
  await expect(page.getByRole('menu')).toBeVisible()
}

function cardFacts(locator: Locator) {
  return locator.evaluate((element) => ({
    call: element.querySelector('[data-card-detail]')?.textContent,
    kind: element.querySelector('[data-template-kind-tag]')?.textContent,
    places: [...element.querySelectorAll('[data-template-place]')].map((mark) => mark.getAttribute('data-template-place')),
    title: element.querySelector('[data-card-title]')?.textContent,
  }))
}

test('the templates are one gallery: rules and skills as cards that say what they are, how they are called and where they count', async ({ page }) => {
  await open(page)
  await expect(page.getByRole('heading', { level: 1, name: 'Vorlagen' })).toBeVisible()
  // One list, not two tabs with a list each.
  await expect(page.getByRole('button', { name: /^(Regeln|Skills)/ })).toHaveCount(0)
  await expect(kindSwitch(page).getByRole('radio')).toHaveText([
    'Alle7', 'Anweisungen3', 'Funktionen2', 'Kontextpakete0', 'Skills2',
  ])
  await expect(cards(page)).toHaveCount(7)
  expect(await cards(page).evaluateAll((all) => all.map((element) => element.querySelector('[data-card-title]')?.textContent)))
    .toEqual(['Basis Prompt', 'Executive Briefing', 'Lektor', 'Summarizer', 'Translator', 'E-Mail-Stil', 'Sprechzettel'])
  expect(await cardFacts(card(page, 'Basis Prompt'))).toEqual({
    call: '@rules:base', kind: 'Anweisung', places: ['agent', 'editor'], title: 'Basis Prompt',
  })
  expect(await cardFacts(card(page, 'Translator'))).toMatchObject({ call: '@rules:translator', kind: 'Funktion' })
  // A skill is called with "/" in the Agent Desk; the Editor has no call for it.
  expect(await cardFacts(card(page, 'Sprechzettel'))).toEqual({
    call: '/sprechzettel', kind: 'Skill', places: ['agent'], title: 'Sprechzettel',
  })
  await expect(card(page, 'Basis Prompt').getByRole('img', { name: 'Verfügbar im Agent Desk' })).toBeVisible()

  // The switch narrows to a kind; the search finds a word in title, call
  // name and text, and the counts follow it.
  await kindSwitch(page).getByRole('radio', { name: /^Skills/ }).click()
  await expect(cards(page)).toHaveCount(2)
  await kindSwitch(page).getByRole('radio', { name: /^Alle/ }).click()
  const search = page.getByRole('searchbox', { name: 'Vorlagen durchsuchen' })
  await search.fill('@rules:trans')
  await expect(cards(page)).toHaveCount(1)
  await expect(kindSwitch(page).getByRole('radio')).toHaveText([
    'Alle1', 'Anweisungen0', 'Funktionen1', 'Kontextpakete0', 'Skills0',
  ])

  // Nothing found says so and offers the way back to everything.
  await kindSwitch(page).getByRole('radio', { name: /^Skills/ }).click()
  await expect(cards(page)).toHaveCount(0)
  const none = templates(page).locator('[data-templates-none]')
  await expect(none).toContainText('Nichts gefunden')
  await none.getByRole('button', { name: 'Filter aufheben' }).click()
  await expect(cards(page)).toHaveCount(7)
  await expect(search).toHaveValue('')
  await expect(kindSwitch(page).getByRole('radio', { name: /^Alle/ })).toBeChecked()
})

test('a card opens its template in the sheet beside the gallery: title, call name, kind, text and where it counts', async ({ page }) => {
  await open(page)
  await openCard(page, 'Executive Briefing')
  await expect(card(page, 'Executive Briefing')).toHaveAttribute('aria-current', 'true')
  expect(await sheet(page).evaluate((element) => element.getBoundingClientRect().width)).toBe(480)
  await expect(sheet(page).getByRole('textbox', { name: 'Titel' })).toHaveValue('Executive Briefing')
  await expect(sheet(page).locator('[data-template-call-name]')).toHaveText('@rules:briefing')
  await expect(sheet(page).getByRole('radiogroup', { name: 'Art' }).getByRole('radio')).toHaveText([
    'Anweisung', 'Funktion', 'Kontextpaket',
  ])
  await expect(sheet(page).getByRole('radio', { name: 'Anweisung' })).toBeChecked()
  await expect(sheet(page).getByRole('textbox', { name: 'Text' })).toHaveValue(/Executive Briefing/)
  await expect(sheet(page).locator('[data-template-count]')).toHaveText(/^[\d.]+ Zeichen$/)
  await expect(sheet(page).getByRole('switch', { name: 'Agent Desk' })).toBeChecked()
  await expect(sheet(page).getByRole('switch', { name: 'Editor' })).toBeChecked()
  await expect(state(page)).toHaveText('Gespeichert')
  // Nothing to save: the button says so and looks it, yet stays a stop for
  // the keyboard, so that saving never drops the focus.
  await expect(save(page)).toBeDisabled()
  expect(await save(page).evaluate((element) => ({
    look: getComputedStyle(element).opacity,
    stop: !(element as HTMLButtonElement).disabled,
  }))).toEqual({ look: '0.5', stop: true })
  // The surface that is gone is named nowhere in the sheet.
  await expect(sheet(page)).not.toContainText('Chat')

  // The call name is copied as a person types it, and changed in place.
  await sheet(page).getByRole('button', { name: 'Kopieren' }).click()
  await expect(sheet(page).getByRole('button', { name: 'Kopiert' })).toBeVisible()
  expect(await page.evaluate(() => (window as unknown as { copied?: string }).copied)).toBe('@rules:briefing')
  await sheet(page).getByRole('button', { name: 'Ändern' }).click()
  const callName = sheet(page).getByRole('textbox', { name: 'Rufname' })
  await expect(callName).toBeFocused()
  await callName.fill('Board Briefing 2')
  await expect(callName).toHaveValue('board-briefing-2')
  await expect(state(page)).toHaveText('Ungespeichert')
  await sheet(page).getByRole('button', { name: 'Fertig' }).click()
  await expect(sheet(page).locator('[data-template-call-name]')).toHaveText('@rules:board-briefing-2')

  // Another card shown in the open sheet: the gallery stays in use.
  await page.locator('[data-template-discard]').waitFor({ state: 'detached' })
  await card(page, 'Summarizer').click()
  await unsavedQuestion(page).locator('[data-template-discard]').click()
  await expect(page.getByRole('complementary', { name: 'Summarizer' })).toBeVisible()
  await expect(sheet(page).getByRole('radio', { name: 'Funktion' })).toBeChecked()
  await expect(card(page, 'Executive Briefing')).not.toHaveAttribute('aria-current')
})

test('changes show as unsaved, and closing the sheet or opening another card over them asks first', async ({ page }) => {
  await open(page)
  await openCard(page, 'Lektor')
  const title = sheet(page).getByRole('textbox', { name: 'Titel' })
  await title.fill('Lektorat')
  await expect(state(page)).toHaveText('Ungespeichert')
  await expect(save(page)).toBeEnabled()

  // Escape and the cross ask; "keep editing" leaves everything as it is.
  await page.keyboard.press('Escape')
  await expect(unsavedQuestion(page)).toBeVisible()
  await unsavedQuestion(page).getByRole('button', { name: 'Weiter bearbeiten' }).click()
  await expect(unsavedQuestion(page)).toHaveCount(0)
  await expect(title).toHaveValue('Lektorat')
  await sheet(page).getByRole('button', { name: 'Schließen' }).click()
  await expect(unsavedQuestion(page)).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(unsavedQuestion(page)).toHaveCount(0)
  await expect(sheet(page)).toHaveAttribute('data-state', 'open')

  // Another card asks as well; "discard" opens it, and the change is gone.
  await card(page, 'Translator').click()
  await expect(unsavedQuestion(page)).toBeVisible()
  await unsavedQuestion(page).getByRole('button', { name: 'Verwerfen' }).click()
  await expect(page.getByRole('complementary', { name: 'Translator' })).toBeVisible()
  await openCard(page, 'Lektor')
  await expect(title).toHaveValue('Lektor')

  // "Save" in the question saves and goes on; the card carries the new title.
  await title.fill('Lektorat')
  await card(page, 'Translator').click()
  await unsavedQuestion(page).getByRole('button', { name: 'Speichern' }).click()
  await expect(page.getByRole('complementary', { name: 'Translator' })).toBeVisible()
  await expect(card(page, 'Lektorat')).toHaveCount(1)
  await expect(card(page, 'Lektor')).toHaveCount(1)

  // The keyboard saves too; a saved sheet closes without a question.
  await openCard(page, 'Lektorat')
  await title.fill('Lektor')
  await page.keyboard.press('Control+s')
  await expect(state(page)).toHaveText('Gespeichert')
  await expect(save(page)).toBeDisabled()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(unsavedQuestion(page)).toHaveCount(0)
  await expect(cards(page).filter({ hasText: 'Lektorat' })).toHaveCount(0)
})

test('a new template starts from its kind, needs a call name and a text, and counts in Agent Desk and Editor', async ({ page }) => {
  await open(page)
  // With another template open: the sheet starts afresh for the new one.
  await openCard(page, 'Lektor')
  await page.locator('[data-template-new]').click()
  const kinds = page.getByRole('menu').locator('[data-template-kind]')
  await expect(kinds).toHaveText([
    /^Anweisung.*Rolle, Stil, Verhalten$/, /^Funktion/, /^Kontextpaket.*Langtext mit Dateien$/, /^Skill/,
  ])
  // SKILL.md comes from a server; the demo says so instead of offering it.
  const importing = page.getByRole('menuitem', { name: /SKILL\.md importieren/ })
  await expect(importing).toHaveAttribute('aria-disabled', 'true')
  await expect(importing).toContainText('Im Demo-Modus nicht verfügbar')
  await kinds.nth(2).click()

  await expect(page.getByRole('complementary', { name: 'Neue Vorlage: Kontextpaket' })).toBeVisible()
  await settled(page)
  await expect(sheet(page).getByRole('radio', { name: 'Kontextpaket' })).toBeChecked()
  await expect(state(page)).toHaveText('Noch nicht gespeichert')
  await expect(sheet(page).getByRole('switch', { name: 'Agent Desk' })).toBeChecked()
  await expect(sheet(page).getByRole('switch', { name: 'Editor' })).toBeChecked()
  // A context pack brings files along: the sheet offers those of the resources.
  await expect(sheet(page).getByRole('group', { name: 'Dateien aus den Ressourcen' })).toBeVisible()

  // It asks for what is missing, one thing at a time.
  const callName = sheet(page).getByRole('textbox', { name: 'Rufname' })
  await sheet(page).getByRole('textbox', { name: 'Titel' }).fill('Produktwissen')
  await save(page).click()
  await expect(sheet(page).getByRole('alert')).toHaveText('Gib einen Rufnamen ein.')
  await callName.fill('base')
  await sheet(page).getByRole('textbox', { name: 'Text' }).fill('Unsere Produkte, Zielgruppen und Preise.')
  await save(page).click()
  await expect(sheet(page).getByRole('alert')).toHaveText('Diesen Rufnamen trägt schon eine andere Vorlage.')
  await callName.fill('Produkt Wissen')
  await expect(callName).toHaveValue('produkt-wissen')
  await sheet(page).getByRole('textbox', { name: 'Text' }).fill('')
  await save(page).click()
  await expect(sheet(page).getByRole('alert')).toHaveText('Gib einen Text ein.')
  await sheet(page).getByRole('textbox', { name: 'Text' }).fill('Unsere Produkte, Zielgruppen und Preise.')
  await save(page).click()

  await expect(state(page)).toHaveText('Gespeichert')
  await expect(page.getByRole('complementary', { name: 'Produktwissen' })).toBeVisible()
  await expect(sheet(page).locator('[data-template-call-name]')).toHaveText('@rules:produkt-wissen')
  await expect(cards(page)).toHaveCount(8)
  expect(await cardFacts(card(page, 'Produktwissen'))).toEqual({
    call: '@rules:produkt-wissen', kind: 'Kontextpaket', places: ['agent', 'editor'], title: 'Produktwissen',
  })
  await expect(card(page, 'Produktwissen')).toHaveAttribute('aria-current', 'true')
  await expect(kindSwitch(page).getByRole('radio', { name: /^Kontextpakete/ })).toHaveText('Kontextpakete1')
  // Saving did not take the focus away from where the person is.
  await expect(save(page)).toBeFocused()
})

const COMPOSER = /^Frage stellen oder Auftrag beschreiben/

const RULES = ['Basis Prompt', 'Executive Briefing', 'Lektor', 'Summarizer', 'Translator'] as const

/** Which of the demo's rules the Agent Desk offers behind "@rules:". */
async function rulesOnOffer(page: Page): Promise<string[]> {
  await openView(page, 'Agent Desk')
  await page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Neue Sitzung' }).click()
  const composer = page.getByRole('textbox', { name: COMPOSER })
  await composer.click()
  // The draft outlives a visit of another page: start from an empty one.
  await page.keyboard.press('ControlOrMeta+a')
  await page.keyboard.press('Backspace')
  await page.keyboard.type('@rules:')
  // The menu stands once a rule that always counts is listed.
  await expect(page.getByRole('button', { name: /^Executive Briefing/ })).toBeVisible()
  const offered: string[] = []
  for (const rule of RULES) {
    if (await page.getByRole('button', { name: new RegExp(`^${rule}`) }).count() > 0) offered.push(rule)
  }
  await page.keyboard.press('Escape')
  // Leave the session without the probe's unsent search text.
  await composer.press('ControlOrMeta+a')
  await composer.press('Backspace')
  await expect(composer).toHaveText('')
  return offered
}

test("where a template counts is its owner's choice, and the Agent Desk offers what counts there", async ({ page }) => {
  await open(page)
  // A rule made for the chat counts in the Agent Desk, which took its place.
  const before = await rulesOnOffer(page)
  expect(before).toEqual([...RULES])

  await openView(page, 'Vorlagen')
  await openCard(page, 'Lektor')
  await sheet(page).getByRole('switch', { name: 'Agent Desk' }).click()
  await expect(state(page)).toHaveText('Ungespeichert')
  await save(page).click()
  await expect(state(page)).toHaveText('Gespeichert')
  expect((await cardFacts(card(page, 'Lektor'))).places).toEqual(['editor'])

  expect(await rulesOnOffer(page)).toEqual(RULES.filter((rule) => rule !== 'Lektor'))

  // The choice holds: reopened, the switch is off, and on again it counts again.
  await openView(page, 'Vorlagen')
  await openCard(page, 'Lektor')
  const inAgentDesk = sheet(page).getByRole('switch', { name: 'Agent Desk' })
  await expect(inAgentDesk).not.toBeChecked()
  await expect(sheet(page).getByRole('switch', { name: 'Editor' })).toBeChecked()
  await inAgentDesk.click()
  await save(page).click()
  await expect(state(page)).toHaveText('Gespeichert')
  expect((await cardFacts(card(page, 'Lektor'))).places).toEqual(['agent', 'editor'])
})

test('a copy is a template of its own, and deleting asks first', async ({ page }) => {
  await open(page)
  await openCard(page, 'Translator')
  await openMore(page)
  await page.getByRole('menuitem', { name: 'Duplizieren' }).click()
  await expect(sheet(page).locator('[data-template-call-name]')).toHaveText('@rules:translator-copy')
  await expect(state(page)).toHaveText('Ungespeichert')
  // Not stored yet, the copy cannot be deleted; the original is untouched.
  await openMore(page)
  await expect(page.getByRole('menuitem', { name: 'Löschen' })).toHaveAttribute('aria-disabled', 'true')
  await page.keyboard.press('Escape')
  await sheet(page).getByRole('textbox', { name: 'Titel' }).fill('Translator kurz')
  await save(page).click()
  await expect(state(page)).toHaveText('Gespeichert')
  await expect(cards(page)).toHaveCount(8)
  await expect(card(page, 'Translator kurz')).toHaveAttribute('aria-current', 'true')
  expect((await cardFacts(card(page, 'Translator').first())).call).toBe('@rules:translator')

  // Deleting names the template and waits for the word.
  await openMore(page)
  await page.getByRole('menuitem', { name: 'Löschen' }).click()
  const question = page.getByRole('dialog', { name: 'Vorlage löschen?' })
  await expect(question).toContainText('„Translator kurz“ wird gelöscht')
  await question.getByRole('button', { name: 'Abbrechen' }).click()
  await expect(question).toHaveCount(0)
  await expect(cards(page)).toHaveCount(8)
  await expect(sheet(page)).toHaveAttribute('data-state', 'open')
  // The focus is back on the menu's button: its entry is gone by then.
  await expect(sheet(page).locator('[data-template-more]')).toBeFocused()

  await openMore(page)
  await page.getByRole('menuitem', { name: 'Löschen' }).click()
  await question.locator('[data-template-delete]').click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(cards(page)).toHaveCount(7)
  await expect(cards(page).filter({ hasText: 'Translator kurz' })).toHaveCount(0)
})

test('a skill opens in the same sheet, wider, in parts that fold', async ({ page }) => {
  await open(page)
  await openCard(page, 'Sprechzettel')
  expect(await sheet(page).evaluate((element) => element.getBoundingClientRect().width)).toBe(560)
  const folds = sheet(page).locator('[data-fold]')
  await expect(folds.locator('> summary')).toHaveText([
    'Wozu', 'Anleitung', /^Rückfragen\d\/5$/, 'Ergebnis und Werkzeuge', 'Aufruf',
  ])
  expect(await folds.evaluateAll((all) => all.map((fold) => (fold as HTMLDetailsElement).open)))
    .toEqual([true, true, false, false, false])
  await expect(sheet(page).getByRole('textbox', { name: 'Rufname' })).toHaveValue('sprechzettel')
  await expect(state(page)).toHaveText('Gespeichert')
  await expect(save(page)).toBeDisabled()

  // A part opens under its name and shows its fields; the keyboard opens it too.
  const calling = folds.nth(4)
  await expect(calling.getByRole('combobox', { name: 'Aktivierung' })).toBeHidden()
  await calling.locator('> summary').focus()
  await page.keyboard.press('Enter')
  await expect(calling.getByRole('combobox', { name: 'Aktivierung' })).toBeVisible()
  await folds.nth(3).locator('> summary').click()
  // The answer a skill gives is called as in the Agent Desk's field, not "Chat".
  await folds.nth(3).getByRole('combobox', { name: 'Ergebnisform' }).click()
  await expect(page.getByRole('option')).toHaveText(['Agent entscheidet', 'Antwort', 'Canvas', 'E-Mail', 'Sprechzettel'])
  await page.getByRole('option', { name: 'Antwort' }).click()
  await expect(state(page)).toHaveText('Ungespeichert')

  // A change is saved like a rule's, and the card says the new sentence.
  await sheet(page).getByRole('textbox', { name: 'Beschreibung' }).fill('Drei Punkte für das Gespräch.')
  await save(page).click()
  await expect(state(page)).toHaveText('Gespeichert')
  await expect(card(page, 'Sprechzettel')).toContainText('Drei Punkte für das Gespräch.')
  await openMore(page)
  await expect(page.getByRole('menuitem', { name: 'Als SKILL.md exportieren' })).toHaveAttribute('aria-disabled', 'true')
  await page.keyboard.press('Escape')

  // A rule opened from the skill's sheet takes the rule's width again.
  await openCard(page, 'Basis Prompt')
  expect(await sheet(page).evaluate((element) => element.getBoundingClientRect().width)).toBe(480)
})

test('the keyboard walks the gallery and opens a card; on a phone the sheet takes the page', async ({ page }) => {
  await open(page)
  await expect(templates(page).locator('[data-card][tabindex="0"]')).toHaveCount(1)
  await cards(page).first().focus()
  await page.keyboard.press('ArrowRight')
  await expect(card(page, 'Executive Briefing')).toBeFocused()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('complementary', { name: 'Executive Briefing' })).toBeVisible()
  await expect(sheet(page)).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(card(page, 'Executive Briefing')).toBeFocused()

  await page.setViewportSize({ height: 844, width: 390 })
  await expect(templates(page)).toHaveAttribute('data-fill', '')
  // One column of cards, nothing past the screen.
  const columns = await cards(page).evaluateAll((all) => new Set(all.map((element) => element.getBoundingClientRect().left)).size)
  expect(columns).toBe(1)
  expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390)
  // Five fields with their words do not fit: the kind is a list that opens.
  await expect(kindSwitch(page)).toBeHidden()
  const kindList = page.getByRole('combobox', { name: 'Art der Vorlagen' })
  await kindList.click()
  await page.getByRole('option', { name: 'Skills · 2' }).click()
  await expect(cards(page)).toHaveCount(2)
  await kindList.click()
  await page.getByRole('option', { name: 'Alle · 7' }).click()
  await expect(cards(page)).toHaveCount(7)
  await card(page, 'Lektor').click()
  await settled(page)
  expect(await sheet(page).evaluate((element) => element.getBoundingClientRect().width)).toBe(390)
  await expect(sheet(page).getByRole('button', { name: 'Schließen' })).toBeHidden()
  await sheet(page).getByRole('button', { name: 'Zurück' }).click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(card(page, 'Lektor')).toBeVisible()
})

/** Goes to another page and comes back. The app shows a page a moment after
 * it was asked for, and a quick return would never leave this one: it waits
 * until the templates are gone. */
async function leaveAndReturn(page: Page) {
  await openView(page, 'Ressourcen')
  await expect(templates(page)).toHaveCount(0)
  await openView(page, 'Vorlagen')
  await expect(templates(page)).toBeVisible()
}

test('the last editor notice leaves the skill title and call readable', async ({ page }, info) => {
  await open(page)
  const skill = card(page, 'E-Mail-Stil')
  await expect(skill.locator('[data-card-detail]')).toHaveText('/email-stil')
  for (const width of [1440, 360]) {
    await page.setViewportSize({ width, height: 900 })
    await page.evaluate(() => document.fonts.ready)
    await skill.screenshot({ path: info.outputPath(`skill-${width}.png`) })
    for (const selector of ['[data-card-title]', '[data-card-detail]', '[data-skill-last-editor]']) {
      const field = skill.locator(selector)
      await expect(field).toBeVisible()
      expect(await field.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true)
    }
  }
})

test('a skill another user saved says so, and adopting it makes the version the owner\'s own', async ({ page }) => {
  // The owner's model does not load such a version on its own until the
  // owner adopts it; the gallery and the sheet say why.
  await open(page)
  const mark = card(page, 'E-Mail-Stil').locator('[data-skill-last-editor]')
  await expect(mark).toHaveText('Zuletzt von anderen gespeichert')
  await expect(card(page, 'Sprechzettel').locator('[data-skill-last-editor]')).toHaveCount(0)

  await openCard(page, 'E-Mail-Stil')
  const notice = sheet(page).locator('[data-skill-last-editor]')
  await expect(notice).toContainText('Diese Fassung hat zuletzt ein anderer Nutzer gespeichert.')
  await expect(notice).toContainText('Bis du sie übernimmst, lädt das Modell den Skill nicht selbst.')
  await expect(notice).toContainText('Prüfe die Fassung vor dem Übernehmen, auch Freigaben und Erlaubte Werkzeuge.')
  await expect(state(page)).toHaveText('Gespeichert')

  await notice.getByRole('button', { name: 'Fassung übernehmen' }).click()
  await expect(notice).toHaveCount(0)
  await expect(mark).toHaveCount(0)
  await expect(state(page)).toHaveText('Gespeichert')
})

test('a tab of a kind that holds none says so and offers a new one of its kind, not a filter to clear', async ({ page }) => {
  // With templates of other kinds but no skill, the tab "Skills" said
  // "nothing found" and offered to clear a filter, though nobody searched.
  await open(page)
  await kindSwitch(page).getByRole('radio', { name: /^Skills/ }).click()
  for (let left = await cards(page).count(); left > 0; left -= 1) {
    await cards(page).first().click()
    await expect(sheet(page)).toHaveAttribute('data-state', 'open')
    await settled(page)
    await openMore(page)
    await page.getByRole('menuitem', { name: 'Löschen' }).click()
    await page.locator('[data-template-delete]').click()
    await expect(cards(page)).toHaveCount(left - 1)
  }
  const empty = templates(page).locator('[data-templates-kind-empty="skill"]')
  await expect(empty).toContainText('Noch keine Skills')
  await expect(empty).toContainText('Ablauf mit Rückfragen, per / aufgerufen')
  await expect(templates(page).locator('[data-templates-none]')).toHaveCount(0)
  await empty.getByRole('button', { name: 'Neue Vorlage' }).click()
  await expect(sheet(page).getByRole('heading', { level: 2, name: 'Neue Vorlage: Skill' })).toBeVisible()
})

test('adopting a version with the keyboard leaves the focus on the sheet\'s title, not on the page', async ({ page }) => {
  // The button goes with the notice once it has done its work; the focus
  // went to the page with it, and the keyboard started over at its top.
  await open(page)
  await openCard(page, 'E-Mail-Stil')
  const adopt = sheet(page).getByRole('button', { name: 'Fassung übernehmen' })
  await adopt.focus()
  await page.keyboard.press('Enter')
  await expect(sheet(page).locator('[data-skill-last-editor]')).toHaveCount(0)
  await expect(sheet(page).getByRole('heading', { level: 2, name: 'E-Mail-Stil' })).toBeFocused()
})

test('an unsaved draft waits when the page is left and is open again on return', async ({ page }) => {
  await open(page)
  await openCard(page, 'Summarizer')
  await sheet(page).getByRole('textbox', { name: 'Titel' }).fill('Zusammenfassen')
  await expect(state(page)).toHaveText('Ungespeichert')

  await leaveAndReturn(page)
  await expect(page.getByRole('complementary', { name: 'Summarizer' })).toBeVisible()
  await expect(sheet(page).getByRole('textbox', { name: 'Titel' })).toHaveValue('Zusammenfassen')
  await expect(state(page)).toHaveText('Ungespeichert')
  await expect(card(page, 'Summarizer')).toHaveAttribute('aria-current', 'true')

  // Saved or dropped, nothing waits: the page opens with its gallery alone.
  // (The cross, not Escape: the menu that led back here has the focus.)
  await sheet(page).getByRole('button', { name: 'Schließen' }).click()
  await unsavedQuestion(page).getByRole('button', { name: 'Verwerfen' }).click()
  await expect(sheet(page)).toHaveCount(0)
  await leaveAndReturn(page)
  await expect(cards(page)).toHaveCount(7)
  await expect(sheet(page)).toHaveCount(0)
  // A sheet without changes is no draft: it does not come back either.
  await openCard(page, 'Translator')
  await leaveAndReturn(page)
  await expect(cards(page)).toHaveCount(7)
  await expect(sheet(page)).toHaveCount(0)
})
