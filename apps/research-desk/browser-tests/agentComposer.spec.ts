import { expect, test, type Locator, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The Agent Desk composer in the real app (demo mode, no backend). The desk
// unmounts a workspace on every view switch, so whatever the agent draft
// carries must live outside the workspace to come back: the sentence with its
// capsules at their places, every attachment and the run setup.
const COMPOSER = /^(Frage stellen oder Auftrag beschreiben|Hinweis geben|Follow-up)/

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.clear()
    window.sessionStorage.clear()
    // These specs address the UI by its German labels.
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await installBackendFreeDiscoveryRoutes(page)
})

async function openAgentDesk(page: Page): Promise<Locator> {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Agent Desk')
  // Turned on behind the open desk, the demo opens one of its sessions;
  // these tests start from a new one.
  await page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Neue Sitzung' }).click()
  const composer = page.getByRole('textbox', { name: COMPOSER })
  await expect(composer).toBeVisible()
  return composer
}

/** Types a menu token and takes the row the menu offers for it. */
async function pick(page: Page, typed: string, row: RegExp) {
  await page.keyboard.type(typed)
  await expect(page.getByRole('button', { name: row }).first()).toBeVisible()
  await page.keyboard.press('Enter')
}

/** What the draft carries: its capsules by kind and title, in sentence
 * order, and the reports attached to it (as chip or capsule). */
async function draftAttachments(page: Page, composer: Locator) {
  return {
    pills: await composer.locator('[data-command-pill-kind]').evaluateAll((nodes) => nodes.map(
      (node) => `${node.getAttribute('data-command-pill-kind')}:${node.getAttribute('data-command-pill-label')}`,
    )),
    reports: await page.locator('[aria-label^="Recherche-Bericht: "]').count(),
  }
}

async function selectReviewedTier(page: Page) {
  await page.locator('.agent-run-setup-trigger').click()
  await page.getByRole('menuitem').filter({ hasText: 'Gründlich ·' }).click()
  await expect(page.locator('.agent-run-setup-trigger')).toContainText('Gründlich')
}

async function startDemoAnswer(page: Page, width: number, height: number) {
  const composer = await openAgentDesk(page)
  await selectReviewedTier(page)
  await page.getByRole('button', { name: /^Berechtigung/ }).click()
  await page.getByRole('menuitem', { name: /^Auto\b/ }).click()
  await page.keyboard.press('Escape')
  await page.setViewportSize({ width, height })
  await composer.fill('Welche Pflichten haben Anbieter?')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await composer.press('Enter')
  await expect(page.getByTestId('agent-run-status')).toBeVisible()
}

test('the demo web history shows the request and decision and counts only visible steps', async ({ page }) => {
  const input = await openAgentDesk(page)
  await page.locator('.agent-run-setup-trigger').click()
  await page.getByRole('menuitem', { name: /^Schnell/ }).click()
  await page.keyboard.press('Escape')
  await input.fill('Welche Pflichten haben Anbieter?')
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await input.press('Enter')
  await page.clock.runFor(4100)
  const request = page.getByText('Werkzeug-Freigabe angefragt', { exact: true })
  await expect(request).toBeVisible()
  await page.getByRole('button', { name: 'Genehmigen', exact: true }).click()
  await page.clock.runFor(20000)
  const recap = page.locator('[data-run-recap="complete"]')
  await recap.getByRole('button', { name: 'Verlauf · 5 Schritte' }).click()
  await page.clock.runFor(400)
  await expect(recap).toContainText('00:00:03 auf dich gewartet')
  await expect(recap).toContainText(/00:00:[0-5]\d Laufzeit/)
  await expect(recap).not.toContainText('00:00:00 Laufzeit')
  const steps = recap.getByText(/^(Auftrag|Ausführung|Werkzeug-Freigabe angefragt|Werkzeug freigegeben)$/)
    .or(recap.getByTestId('agent-activity-text'))
  await expect(steps).toHaveText(['Auftrag', 'Ausführung', 'Werkzeug-Freigabe angefragt', 'Werkzeug freigegeben', /^Websuche/])
})

test('a web search shows its retrieval stage only while it is running', async ({ page }) => {
  await startDemoAnswer(page, 390, 844)
  const stage = page.getByText('Ruft Suchergebnisse ab', { exact: true })
  await expect(stage).toHaveCount(0)
  await page.clock.runFor(1500)
  await expect(page.getByTestId('agent-activity-item').filter({ hasText: 'Websuche' })).toBeVisible()
  await expect(stage).toBeVisible()
  await expect(page.getByTestId('agent-run-status').locator('[data-icon="Globe2"]')).toHaveCount(1)
  await page.clock.runFor(2000)
  await expect(stage).toHaveCount(0)
})

test('the first question is central and the account carries usage outside the composer', async ({ page }) => {
  const input = await openAgentDesk(page)
  const form = page.locator('form.agent-composer-container')
  const y = (await input.boundingBox())!.y
  const height = page.viewportSize()!.height
  expect(y).toBeGreaterThan(height * 0.3)
  expect(y).toBeLessThan(height * 0.65)
  const example = page.getByRole('button', { name: /EU-KI-Regulierung/ })
  expect((await example.boundingBox())!.y).toBeGreaterThan(y)
  await expect(form.getByLabel('Kontingent')).toHaveCount(0)
  await expect(form.locator('[data-icon="ArrowUp"]')).toBeVisible()
  await expect(form.getByRole('button', { name: /^Berechtigung/ })).toBeVisible()
  await expect(form.locator('.agent-run-setup-trigger')).toContainText('Standard')
  await page.locator('[data-account-trigger]:visible').click()
  const quota = page.getByRole('menuitem', { name: /Kontingent/ })
  await expect(quota).toContainText('%')
  await quota.click()
  await expect(page.getByRole('dialog').getByText('Kontingent', { exact: true })).toBeVisible()
  await page.keyboard.press('Escape')
  await example.click()
  await expect(input).toContainText('EU-KI-Regulierung')
  await expect(input).toBeFocused()
})

test('the agent menu shows effective effort and disabled modes before a selection', async ({ page }, testInfo) => {
  await openAgentDesk(page)
  await page.setViewportSize({ width: 375, height: 812 })
  const model = page.locator('.agent-model-trigger')
  const working = page.locator('.agent-run-setup-trigger')
  await model.click()
  await page.getByRole('menuitem').filter({ hasText: 'Claude Opus' }).click()
  await expect(page.getByRole('slider')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(working).toContainText('Standard')
  await working.click()
  const items = page.getByRole('menuitem')
  await expect(items.first()).toContainText('Ultra')
  await expect(items.first()).toBeDisabled()
  const direct = items.filter({ hasText: 'Direkt' })
  await expect(direct).toContainText('Ohne Agent')
  await expect(direct).toBeDisabled()
  await page.screenshot({ path: testInfo.outputPath('tier-menu.png') })
  await items.filter({ hasText: 'Gründlich · Denkaufwand mittel' }).click()
  await expect(working).toContainText('Gründlich')
  await expect(model).toContainText('Claude Opus')
})

test('the editor model controls snap to supported effort levels', async ({ page }) => {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Editor')
  await page.locator('[data-editor-tree-toolbar]:visible').getByRole('button', { exact: true, name: 'Neues Dokument' }).click()
  const model = page.getByRole('button', { name: /^Chatmodell auswählen/ })
  await model.click()
  const slider = page.getByRole('slider', { name: 'Denktiefe' })
  await expect(slider).toHaveCount(0)
  await page.getByRole('menuitem').filter({ hasText: 'Claude Opus' }).click()
  await expect(slider).toHaveAttribute('aria-valuetext', 'Auto')
  const marks = page.locator('[data-effort-tick]')
  await expect(marks).toHaveCount(4)
  const stops = await marks.evaluateAll((nodes) => nodes.map((node) => {
    const { x, y, width, height } = node.getBoundingClientRect()
    return { x: x + width / 2, y: y + height / 2, height }
  }))
  const spacing = stops[1].x - stops[0].x
  for (const [index, stop] of stops.entries()) {
    expect(stop.height).toBeGreaterThan(1)
    expect(Math.abs(stop.x - stops[0].x - index * spacing)).toBeLessThan(1)
  }
  // With the button still down, the nearest marked position wins.
  await page.mouse.move(stops[0].x, stops[0].y)
  await page.mouse.down()
  for (const [fraction, expected, label] of [
    [0.35, 0, 'Auto'], [0.65, 1, 'minimal'], [1.4, 1, 'minimal'], [1.6, 2, 'mittel'],
    [2.8, 3, 'hoch'], [2.2, 2, 'mittel'], [0.1, 0, 'Auto'],
  ] as const) {
    await page.mouse.move(stops[0].x + fraction * spacing, stops[0].y)
    await expect(slider).toHaveValue(String(expected))
    await expect(slider).toHaveAttribute('aria-valuetext', label)
  }
  await page.mouse.up()
  await slider.press('End')
  await expect(slider).toHaveAttribute('aria-valuetext', 'hoch')
  await expect(model).toContainText('hoch')
  await slider.press('ArrowLeft')
  await expect(slider).toHaveAttribute('aria-valuetext', 'mittel')
  await slider.press('Home')
  await expect(slider).toHaveAttribute('aria-valuetext', 'Auto')
  await page.getByRole('menuitem').filter({ hasText: 'Claude Haiku' }).click()
  await expect(slider).toHaveCount(0)
  await expect(marks).toHaveCount(0)
})

test('the first question keeps the selected model without overriding tier effort', async ({ page }) => {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Deep Research')
  await page.locator('[data-research-new]').click()
  await page.getByRole('radio', { name: 'Gespräch' }).click()
  const model = page.locator('.agent-model-trigger')
  await model.click()
  await page.getByRole('menuitem').filter({ hasText: 'Claude Opus' }).click()
  await expect(page.getByRole('slider')).toHaveCount(0)
  await page.keyboard.press('Escape')
  const input = page.getByRole('textbox', { name: COMPOSER })
  await input.fill('My first question')
  await input.press('Enter')
  await expect(page.getByTestId('agent-run-status').or(page.locator('[data-run-recap]')).first()).toBeVisible()
  await expect(model).toContainText('Claude Opus 4.8')
  await expect(model).not.toContainText('hoch')
})

test('an idle conversation expands on focus and returns keyboard focus when a menu closes', async ({ page }) => {
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  await openView(page, 'Agent Desk')
  const form = page.locator('.agent-composer-container')
  const bottom = (await page.locator('[data-account-trigger]:visible').boundingBox())!
  const idle = (await form.boundingBox())!
  expect(idle.height).toBeLessThanOrEqual(44)
  const plus = form.getByRole('button', { name: /Kontext oder Bearbeitungsziel/ })
  await expect(plus).toBeInViewport({ ratio: 1 })
  await expect(form.getByTestId('agent-submit')).toBeDisabled()
  await expect(form.getByTestId('agent-submit')).toBeInViewport({ ratio: 1 })
  await expect(form.locator('.agent-run-setup-trigger')).toBeHidden()
  await plus.click()
  await expect(page.getByRole('menu')).toBeVisible()
  await expect(page.getByRole('menuitem', { name: /Antwortform/ })).toHaveCount(0)
  await page.keyboard.press('Escape')
  expect(idle.y + idle.height).toBeCloseTo(bottom.y + bottom.height)
  await page.getByRole('textbox', { name: COMPOSER }).focus()
  expect((await form.boundingBox())!.height).toBeGreaterThan(idle.height)
  const trigger = form.locator('.agent-run-setup-trigger')
  await trigger.click()
  await page.keyboard.press('Escape')
  await expect(trigger).toBeFocused()
  await expect(form.getByRole('button', { name: /^Berechtigung/ })).toBeVisible()
})

test('switching conversations holds the draft at its origin until a deliberate choice', async ({ page }) => {
  const input = await openAgentDesk(page)
  await input.fill('My unfinished question')
  await page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Neue Sitzung' }).click()
  await expect(page.getByTestId('agent-submit')).toHaveCount(0)
  await expect(page.getByText('My unfinished question', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Zum Entwurf' }).click()
  await expect(input).toHaveText('My unfinished question')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await page.locator('[data-frame-areas]:visible').getByRole('button', { exact: true, name: 'Neue Sitzung' }).click()
  await page.getByRole('button', { name: 'Entwurf verwerfen' }).click()
  await expect(input).toHaveText('')
  await expect(page.getByTestId('agent-submit')).toBeDisabled()
})

test('the review appears once beside the chat and stays with a document opened alone', async ({ page }) => {
  const input = await openAgentDesk(page)
  await selectReviewedTier(page)
  await page.getByRole('button', { name: /^Berechtigung/ }).click()
  await page.getByRole('menuitem', { name: /^Auto\b/ }).click()
  await page.keyboard.press('Escape')
  await input.click()
  await page.keyboard.type('Schreibe einen Bericht ')
  await pick(page, '/canv', /\/canvas/)
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await input.press('Enter')
  await expect(page.getByTestId('agent-run-status')).toBeVisible()
  await page.clock.runFor(25000)
  const outcome = page.getByTestId('agent-run-outcome')
  const chat = page.getByTestId('agent-answer')
  const canvas = page.locator('#agent-canvas-panel')
  await expect(canvas.getByRole('heading', { name: 'Kernaussagen' })).toBeVisible()
  await expect(chat.getByTestId('agent-run-outcome')).toBeVisible()
  const summary = await chat.getByTestId('agent-run-outcome').innerText()
  expect(summary).toContain('Geprüft')
  await expect(outcome).toHaveCount(1)
  await expect(page.getByText(summary.split('\n')[0], { exact: true })).toHaveCount(1)
  await page.setViewportSize({ width: 390, height: 844 })
  await page.clock.runFor(500)
  const opened = page.getByRole('dialog').getByTestId('agent-run-outcome')
  await expect(opened).toBeVisible()
  expect(await opened.innerText()).toBe(summary)
  await page.setViewportSize({ width: 1280, height: 820 })
  await page.clock.runFor(500)
  await expect(outcome).toHaveCount(1)
  await expect(chat.getByTestId('agent-run-outcome')).toBeVisible()
})

test('opening the history with the keyboard keeps the disclosure at the reading position', async ({ page }) => {
  await startDemoAnswer(page, 760, 712)
  await page.clock.runFor(3950)
  const toggle = page.getByRole('button', { name: /Verlauf.*Schritte/ })
  await toggle.focus()
  const top = (await toggle.boundingBox())!.y
  await page.keyboard.press('Space')
  await page.clock.runFor(320)
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await expect(toggle).toBeFocused()
  expect((await toggle.boundingBox())!.y).toBe(top)
  await expect(page.getByRole('button', { name: 'Zum Ende', exact: true })).toBeVisible()
})

test('follows growing live text, releases on a short scroll and resumes at the end', async ({ page }) => {
  await startDemoAnswer(page, 390, 405)
  const text = page.getByTestId('agent-answer-text')
  const viewport = page.locator('[data-scroll-area-viewport]').filter({ has: text })
  const bottom = page.getByRole('button', { name: 'Zum Ende', exact: true })
  const gap = () => viewport.evaluate((el) => el.scrollHeight - el.scrollTop - el.clientHeight)
  await page.clock.runFor(2980)
  await expect(text).toContainText('Konformitätsbewertung')
  expect(await viewport.evaluate((el) => el.scrollTop)).toBeGreaterThan(100)
  expect(await gap()).toBeLessThanOrEqual(1)
  await viewport.hover()
  await page.mouse.wheel(0, -50)
  await expect.poll(gap).toBeGreaterThan(10)
  await expect(bottom).toBeVisible()
  const position = await viewport.evaluate((el) => el.scrollTop)
  const length = (await text.innerText()).length
  const at = await page.evaluate(() => Date.now())
  await page.clock.runFor(140)
  // The frame arrived on the paused clock. Its React commit can finish
  // after the timer callback. No later frame may satisfy this assertion.
  await expect.poll(async () => (await text.innerText()).length).toBeGreaterThan(length)
  expect(await page.evaluate(() => Date.now())).toBe(at + 140)
  expect(await viewport.evaluate((el) => el.scrollTop)).toBe(position)
  await bottom.focus()
  await page.keyboard.press('Enter')
  await expect.poll(gap).toBeLessThanOrEqual(1)
  await expect(bottom).toBeHidden()
  await expect(viewport).toBeFocused()
  await viewport.hover()
  await page.mouse.wheel(0, -100)
  await expect(bottom).toBeVisible()
  await page.mouse.wheel(0, 1000)
  await expect(bottom).toBeHidden()
  await page.clock.runFor(140)
  expect(await gap()).toBeLessThanOrEqual(1)
  await page.clock.runFor(650)
  await expect(page.getByTestId('agent-run-status').getByRole('status')).toHaveText('Prüft die Antwort')
})

test('every hint of the run setup is read in full, in every window width', async ({ page }, testInfo) => {
  await openAgentDesk(page)
  for (const size of [{ height: 844, width: 390 }, { height: 1024, width: 768 }, { height: 768, width: 1366 }]) {
    await page.setViewportSize(size)
    await page.getByRole('button', { exact: true, name: 'Ausführung' }).click()
    await expect(page.getByRole('menuitem')).toHaveCount(7)
    await expect(page.getByRole('menuitem', { name: 'Lauf-Übersicht', exact: true })).toHaveCount(1)
    await expect(page.getByText('Arbeitsweise', { exact: true })).toBeVisible()
    const hints = page.locator('[role="menu"] [data-option-description]')
    await expect(hints).toHaveCount(6)
    await expect(hints.first()).toBeVisible()
    const modes = page.getByRole('menuitem')
    await expect(modes).toHaveText([
      /^Ultra/, /^Tief/, /^Gründlich/, /^Standard/, /^Schnell/, /^Direkt/, /^Lauf-Übersicht/,
    ])
    await page.screenshot({path: testInfo.outputPath(`tiers-${size.width}.png`)})
    const direct = modes.filter({ hasText: /^Direkt/ })
    await expect(direct).toContainText('Ohne Agent')
    await expect(direct).toBeDisabled()
    const rows = await modes.evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().top))
    expect(rows).toEqual([...rows].sort((a, b) => a - b))
    expect(await direct.evaluate(node => {
      const label = node.querySelector('[data-option-description]')!
      return Math.abs(label.getBoundingClientRect().top - node.getBoundingClientRect().top)
        < node.clientHeight / 2 && label.clientHeight <= parseFloat(getComputedStyle(label).lineHeight) + 1
    })).toBe(true)
    const cut = await hints.evaluateAll((nodes) => nodes
      .filter((node) => node.scrollHeight > node.clientHeight + 1 || node.scrollWidth > node.clientWidth + 1)
      .map((node) => node.textContent))
    expect(cut, `${size.width} px`).toEqual([])
    await page.keyboard.press('Escape')
    await expect(page.getByRole('menu')).toHaveCount(0)
  }
})

test('the run setup shows the one engine as text, not as a choice that does nothing', async ({ page }, testInfo) => {
  await openAgentDesk(page)
  await page.setViewportSize({ width: 390, height: 690 })
  await page.getByRole('button', { exact: true, name: 'Ausführung' }).click()
  const menu = page.getByRole('menu')
  await expect(page.getByRole('button', { name: 'Lauf-Übersicht' })).toHaveCount(0)
  await expect(menu.locator('[data-run-setup-engine]')).toContainText('Automatisch')
  await expect(menu.getByRole('menuitem', { name: /^Automatisch/ })).toHaveCount(0)
  await menu.getByRole('menuitem', { name: /Lauf-Übersicht/ }).click()
  await expect(page.getByText('Werkzeugaufrufe', { exact: true })).toBeVisible()
  await expect(page.getByRole('menu').last()).toBeInViewport({ ratio: 1 })
  await page.screenshot({ path: testInfo.outputPath('overview-mobile.png') })
  const value = menu.getByText('Tokens', { exact: true }).locator('..').locator('[title]')
  await value.scrollIntoViewIfNeeded()
  await expect(value).toBeInViewport()
  await expect(value).toHaveText('ohne Laufgrenze')
  await expect(menu.getByText('Kosten', { exact: true }).locator('..')).toContainText('0,185175')
  await menu.getByText(/Es zählen Listenpreise/).scrollIntoViewIfNeeded()
  await page.screenshot({ path: testInfo.outputPath('overview-limits.png') })
  expect(await value.evaluate(node => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(0)
  await page.getByRole('menuitem', { name: 'Zurück', exact: true }).click()
  await expect(menu.locator('[data-run-setup-engine]')).toBeVisible()
  await page.keyboard.press('Escape')
})

test('the next assignment can ask earlier without raising the tier ceiling', async ({ page }, testInfo) => {
  const composer = await openAgentDesk(page)
  await composer.fill('Zeige mir die wichtigsten Punkte.')
  const working = page.locator('.agent-run-setup-trigger')
  await working.click()
  await page.getByRole('menuitem', { name: /Lauf-Übersicht/ }).click()
  const configure = page.getByRole('menuitem', { name: /Vor weiteren Aufrufen fragen/ })
  await configure.click()
  const choice = page.getByRole('combobox', { name: 'Vor weiteren Aufrufen fragen' })
  await choice.click()
  await page.getByRole('option', { name: 'Modellaufrufe' }).click()
  const point = page.getByRole('textbox', { name: 'Früherer Rückfragepunkt' })
  await point.fill('31')
  await expect(point).toHaveAttribute('aria-invalid', 'true')
  const apply = page.getByRole('button', { name: 'Übernehmen', exact: true })
  await expect(apply).toBeDisabled()
  const invalidBorder = await point.evaluate(node => getComputedStyle(node).borderColor)
  await point.fill('12')
  await expect(point).toHaveAttribute('aria-invalid', 'false')
  await expect(apply).toBeEnabled()
  await expect.poll(() => point.evaluate(node => getComputedStyle(node).borderColor))
    .not.toBe(invalidBorder)
  await page.screenshot({path: testInfo.outputPath('budget.png')})
  await apply.click()
  await working.click()
  await page.getByRole('menuitem', { name: /Lauf-Übersicht/ }).click()
  await configure.click()
  await expect(point).toHaveValue('12')
})

test('a view switch keeps the agent draft with its capsules, attachments and run setup', async ({ page }, testInfo) => {
  const composer = await openAgentDesk(page)
  await composer.click()
  await page.keyboard.type('Bitte prüfe den Bericht ')
  await pick(page, '@research:Kleiderschrank', /digitalen Kleiderschrank/)
  await page.keyboard.type(' nach ')
  await pick(page, '@rules:brief', /Executive Briefing/)
  await page.keyboard.type('und nutze ')
  await pick(page, '/sprechz', /\/sprechzettel/)
  await page.keyboard.type('zusammen, ')
  await pick(page, '/canv', /\/canvas/)
  await page.keyboard.type('mit ')
  await pick(page, '/know', /\/knowledge/)
  const chips = composer.locator('[data-command-pill-kind]')
  await expect(chips).toHaveCount(5)
  const geometry = await chips.evaluateAll((nodes) => nodes.map((chip) => {
    const rect = chip.getBoundingClientRect()
    const paragraph = chip.closest('p')!
    const line = parseFloat(getComputedStyle(paragraph).lineHeight)
    const offset = (rect.top + rect.height / 2 - paragraph.getBoundingClientRect().top) % line
    const icon = chip.querySelector('svg')!.getBoundingClientRect()
    return {
      lineOffset: Math.abs(offset - line / 2),
      iconOffset: Math.abs(rect.top + rect.height / 2 - icon.top - icon.height / 2),
      radius: parseFloat(getComputedStyle(chip).borderRadius),
      height: rect.height,
    }
  }))
  for (const chip of geometry) {
    expect(chip.radius).toBeGreaterThanOrEqual(chip.height / 2)
    expect(chip.lineOffset).toBeLessThanOrEqual(1)
    expect(chip.iconOffset).toBeLessThanOrEqual(0.5)
  }
  await page.locator('form.agent-composer-container').screenshot({ path: testInfo.outputPath('inline-context.png') })
  // The run setup belongs to the draft too: the web search.
  const web = page.getByRole('button', { exact: true, name: 'Web' })
  await expect(web).toHaveAttribute('aria-pressed', 'true')
  await web.click()
  await expect(web).toHaveAttribute('aria-pressed', 'false')

  const before = await draftAttachments(page, composer)
  expect(before.pills).toEqual(expect.arrayContaining([
    'rule:Executive Briefing',
    'skill:sprechzettel',
    'responseForm:Canvas',
    'knowledge:Wissen',
  ]))
  expect(before.reports).toBe(1)
  const sentence = await composer.textContent()

  await openView(page, 'Vorlagen')
  await openView(page, 'Agent Desk')

  const restored = page.getByRole('textbox', { name: COMPOSER })
  await expect(restored).toBeVisible()
  expect(await draftAttachments(page, restored)).toEqual(before)
  expect(await restored.textContent()).toBe(sentence)
  await expect(web).toHaveAttribute('aria-pressed', 'false')
})

test('a skill another user saved says so in the slash menu and on its capsule, and the capsule sends its name', async ({ page }) => {
  const note = 'Zuletzt von anderen gespeichert'
  const composer = await openAgentDesk(page)
  await composer.click()
  // The owner's own version carries no note.
  await page.keyboard.type('/sprechz')
  await expect(page.getByRole('button', { name: /\/sprechzettel/ }).first()).toBeVisible()
  await expect(page.getByRole('button', { name: /\/sprechzettel/ }).first()).not.toContainText(note)
  await page.keyboard.press('Enter')
  await page.keyboard.type(' und ')
  await page.keyboard.type('/email')
  await expect(page.getByRole('button', { name: /\/email-stil/ }).first()).toContainText(`${note} · Empfänger und Anliegen`)
  await page.keyboard.press('Enter')

  const capsules = composer.locator('[data-command-pill-kind="skill"]')
  await expect(capsules).toHaveCount(2)
  const mail = composer.locator('[data-command-pill-label="email-stil"]')
  await expect(mail).toContainText(note)
  await expect(composer.locator('[data-command-pill-label="sprechzettel"]')).not.toContainText(note)
})

test('opening the prompt library from the composer keeps the attached rule', async ({ page }) => {
  const composer = await openAgentDesk(page)
  await composer.click()
  await page.keyboard.type('Bitte nach ')
  await pick(page, '@rules:brief', /Executive Briefing/)
  // More rules stay on offer, so no empty row leads to the library: "+" does.
  await page.getByRole('button', { name: 'Kontext oder Bearbeitungsziel hinzufügen' }).click()
  await page.getByRole('menuitem', { name: /^Vorlagen öffnen/ }).click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'prompt-library')

  await openView(page, 'Agent Desk')
  const restored = page.getByRole('textbox', { name: COMPOSER })
  await expect(restored).toBeVisible()
  expect((await draftAttachments(page, restored)).pills).toEqual(['rule:Executive Briefing'])
})

const WELCOME = 'Woran arbeiten wir?'

test('a report picked with "@" sits in the sentence as a capsule and leaves with Backspace', async ({ page }) => {
  const composer = await openAgentDesk(page)
  await composer.click()
  await page.keyboard.type('Vergleiche ')
  await pick(page, '@research:Kleiderschrank', /digitalen Kleiderschrank/)
  const capsule = composer.locator('[data-command-pill-kind="report"]')
  await expect(capsule).toHaveCount(1)
  // Named by its whole title, never a raw id; shortened on screen only.
  await expect(capsule).toHaveAttribute(
    'data-command-pill-label',
    /^Gibt es ein Tool für einen digitalen Kleiderschrank/,
  )
  // No chip above the input: the capsule is the attachment.
  await expect(page.locator('button[aria-label^="Recherche-Bericht: "]')).toHaveCount(0)
  // It stands where "@" was typed: what the user writes next follows it.
  await page.keyboard.type('mit Fokus')
  const sentence = (await composer.textContent()) ?? ''
  expect(sentence.indexOf('Gibt es ein Tool')).toBeGreaterThan(sentence.indexOf('Vergleiche'))
  expect(sentence.indexOf('Gibt es ein Tool')).toBeLessThan(sentence.indexOf('mit Fokus'))
  // A word of the sentence: the typed words and the space after it, then
  // the capsule itself.
  for (let index = 0; index < 'mit Fokus'.length + 1; index += 1) await page.keyboard.press('Backspace')
  await expect(capsule).toHaveCount(1)
  await page.keyboard.press('Backspace')
  await expect(capsule).toHaveCount(0)
})

test('the sent question names each document in quotes, however it was attached', async ({ page }) => {
  const composer = await openAgentDesk(page)
  await composer.click()
  await page.keyboard.type('Vergleiche ')
  await pick(page, '@research:Kleiderschrank', /digitalen Kleiderschrank/)
  await page.keyboard.type('kurz mit')
  // A second report through "+": a capsule at the end of the draft.
  await page.getByRole('button', { name: 'Kontext oder Bearbeitungsziel hinzufügen' }).click()
  await page.getByRole('menuitem', { name: /^Recherche-Berichte/ }).click()
  await page.getByRole('menuitem', { name: /Gemini/ }).click()
  await page.keyboard.press('Escape')
  await expect(composer.locator('[data-command-pill-kind="report"]')).toHaveCount(2)
  await composer.press('End')
  await composer.press('Enter')
  // The question names both reports; it also titles the session.
  const sent = page.getByText(/^Vergleiche „Gibt es ein Tool für einen digitalen Kleiderschrank[^“]*“ kurz mit „Ich habe gehört[^“]*“$/)
  await expect(sent.first()).toBeVisible()
})

test('Enter on a menu row with nothing to pick sends nothing', async ({ page }) => {
  const composer = await openAgentDesk(page)
  await composer.click()
  await page.keyboard.type('Bitte @rules:zzz')
  await expect(page.getByRole('button', { name: /Kein Treffer für „zzz“/ })).toBeVisible()
  await page.keyboard.press('Enter')
  await expect(page.getByRole('button', { name: /Kein Treffer für „zzz“/ })).toHaveCount(0)
  await expect(composer).toContainText('Bitte @rules:zzz')
  // No run started: the desk still greets.
  await expect(page.getByRole('heading', { name: WELCOME })).toBeVisible()
})

test('the editing target stays for the next task', async ({ page }) => {
  const composer = await openAgentDesk(page)
  await composer.click()
  await page.getByRole('button', { name: /^Berechtigung/ }).click()
  await page.getByRole('menuitem', { name: /^Auto\b/ }).click()
  await page.keyboard.press('Escape')
  await composer.click()
  await page.keyboard.type('Überarbeite @')
  await page.getByRole('button', { name: /^Bearbeitungsziel/ }).click()
  await page.keyboard.press('Enter')
  const target = composer.locator('[data-command-pill-kind="editTarget"]')
  await expect(target).toHaveCount(1)
  const title = await target.getAttribute('data-command-pill-label')
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await page.keyboard.type('nach den Kommentaren.')
  await page.keyboard.press('Enter')
  // The question names the target; it also titles the session.
  await expect(page.getByText(`Überarbeite „${title}“ nach den Kommentaren.`, { exact: true }).first())
    .toBeVisible()
  // The draft keeps the target, as a capsule at its start, and nothing else.
  await expect(target).toHaveCount(1)
  await expect(composer).toHaveText(title ?? '')
  await expect(page.getByTestId('agent-run-status')).toBeVisible()
  await page.clock.runFor(25000)
  await expect(page.getByTestId('agent-run-status')).toHaveCount(0)
  await expect(target).toHaveCount(1)
  await expect(composer).toHaveText(title ?? '')
  // The kept target holds the one slot: the menu says so in its own words.
  await composer.press('End')
  await page.keyboard.type('@')
  await expect(page.getByRole('button', { name: /^Bearbeitungsziel/ }))
    .toContainText('Höchstens ein Bearbeitungsziel je Auftrag')
})

test('"+" leads to the prompt library, as in the chat', async ({ page }) => {
  await openAgentDesk(page)
  await page.getByRole('button', { name: 'Kontext oder Bearbeitungsziel hinzufügen' }).click()
  await page.getByRole('menuitem', { name: /^Vorlagen öffnen/ }).click()
  await expect(page.locator('[data-frame]')).toHaveAttribute('data-view', 'prompt-library')
})


async function planFollowup(page: Page, editor: Locator) {
  await editor.focus()
  await editor.press('End')
  if ((await editor.innerText()).trim()) await page.keyboard.type(' ')
  await pick(page, '/fol', /^\/followup/)
  await expect(editor.locator('[data-command-pill-kind="followup"]')).toHaveCount(1)
}

test('a session collection stays available for a follow-up without blocking text hints', async ({ page }, testInfo) => {
  const composer = await openAgentDesk(page)
  await selectReviewedTier(page)
  const add = page.getByRole('button', { name: 'Kontext oder Bearbeitungsziel hinzufügen' })
  await add.click()
  await page.getByRole('menuitem').filter({ hasText: 'Sammlungen auswählen' }).click()
  await page.getByRole('menuitem').filter({ hasText: 'EU-Recht' }).click()
  await page.keyboard.press('Escape')
  const pin = page.getByRole('button', { name: /^Sammlung entfernen: / })
  await expect(pin).toHaveCount(1)
  const collection = await pin.getAttribute('aria-label')
  await composer.fill('Welche Regeln gelten?')
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await composer.press('Enter')
  await expect(page.getByTestId('agent-run-status')).toBeVisible()
  await expect(composer).toHaveAccessibleName(/Hinweis geben/)
  await composer.fill('Beachte die Frist.')
  await page.screenshot({ path: testInfo.outputPath('collection-hint.png') })
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await expect(pin).toHaveCount(0)
  await composer.press('Enter')
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Gespeichert')
  await planFollowup(page, composer)
  await expect(pin).toHaveAttribute('aria-label', collection!)
})

test('a live message stays a hint and a separate follow-up can be withdrawn', async ({ page }, testInfo) => {
  await startDemoAnswer(page, 390, 844)
  const composer = page.getByRole('textbox', { name: COMPOSER })
  await expect(composer).toHaveAccessibleName(/Hinweis geben/)
  await composer.fill('Zeige mir auch die Frist.')
  await expect(page.getByTestId('agent-submit')).toHaveAttribute('aria-label', 'Hinweis senden')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
  await expect(page.locator('form.agent-composer-container').getByRole('button', { name: 'Stoppen' })).toHaveCount(0)
  await expect(page.getByTestId('agent-run-status').getByRole('button', { name: 'Stoppen' })).toBeInViewport({ ratio: 1 })
  await expect(page.getByText(/Geplante Werkzeuge/)).toBeVisible()
  const textBox = (await composer.boundingBox())!
  const actions = (await page.locator('.agent-composer-footer').boundingBox())!
  expect(textBox.y + textBox.height).toBeLessThanOrEqual(actions.y)
  await page.screenshot({ path: testInfo.outputPath('hint-390.png') })
  await composer.press('Enter')
  const rows = page.getByTestId('agent-input-receipt')
  await expect(rows).toHaveCount(1)
  await expect(rows.first()).toContainText('Gespeichert')
  await page.clock.runFor(2500)
  await expect(rows.first()).toContainText('Übernommen')
  await planFollowup(page, composer)
  await page.keyboard.type('Schreibe die Checkliste.')
  await composer.press('Enter')
  await expect(rows).toHaveCount(2)
  await expect(rows.last()).toContainText('Folgeauftrag')
  await page.screenshot({ path: testInfo.outputPath('pending-390.png') })
  await rows.last().getByRole('button', { name: 'Zurückziehen' }).click()
  await expect(rows).toHaveCount(1)
})

test('an editing target holds the whole follow-up draft and never travels as plain text', async ({ page }, testInfo) => {
  const composer = await openAgentDesk(page)
  await composer.click()
  await page.keyboard.type('Bitte bearbeite @')
  await page.getByRole('button', { name: /^Bearbeitungsziel/ }).click()
  await page.keyboard.press('Enter')
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await composer.press('Enter')
  await composer.press('End')
  await page.keyboard.type(' Noch eine Änderung.')
  await planFollowup(page, composer)
  await expect(page.getByTestId('agent-submit')).toBeDisabled()
  await expect(page.locator('form.agent-composer-container').getByRole('button', { name: 'Stoppen' })).toHaveCount(0)
  await expect(page.getByTestId('agent-input-guidance')).toContainText('Bearbeitungsziel')
  await composer.press('Enter')
  await expect(composer).toContainText('Noch eine Änderung.')
  await expect(composer.locator('[data-command-pill-kind="editTarget"]')).toHaveCount(1)
  await expect(page.getByTestId('agent-input-receipt')).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('held.png') })
})

test('the active time question stays usable on wide and narrow screens', async ({ page }, testInfo) => {
  const composer = await openAgentDesk(page)
  await composer.fill('Demo: Zeitlimit')
  await composer.press('Enter')
  const extend = page.getByRole('button', { name: 'Auf 4 h erweitern' })
  const clock = page.getByTestId('agent-run-clock')
  await expect(clock).toHaveAttribute('data-clock', 'work')
  await expect(clock).toHaveText(/^02:00:0[0-9]$/)
  await expect(extend).toBeVisible()
  await expect(page.getByRole('group', { name: 'Rückfrage' })).toBeVisible()
  await expect(clock).toHaveAttribute('data-clock', 'wait')
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 800 })
    await expect(page.getByText(/^Weitermachen\?/)).toBeVisible()
    await expect(page.getByRole('button', { name: 'Teilstand übernehmen' })).toBeInViewport()
    await expect(page.getByRole('button', { name: 'Lauf abbrechen', exact: true })).toBeInViewport()
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
    await page.screenshot({ path: testInfo.outputPath(`active-time-${width}.png`) })
  }
  await extend.click()
  await expect(clock).toHaveAttribute('data-clock', 'work')
  await expect(clock).toHaveText(/^02:00:0[0-9]$/)
  await expect(extend).toHaveCount(0)
  await expect(page.getByRole('group', { name: 'Rückfrage' })).toHaveCount(0)
  await expect(page.getByText(/^Weitermachen\?/)).toBeHidden()
  await page.screenshot({ path: testInfo.outputPath('resumed.png') })
})

test('a clarification never takes a draft written as a hint', async ({ page }, testInfo) => {
  const composer = await openAgentDesk(page)
  await composer.fill('Bitte stelle eine Rückfrage.')
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await composer.press('Enter')
  await composer.fill('Das ist ein Hinweis.')
  await page.clock.runFor(1700)
  await expect(page.getByTestId('agent-submit')).toBeDisabled()
  await composer.press('Enter')
  await expect(composer).toHaveText('Das ist ein Hinweis.')
  await expect(page.getByTestId('agent-input-receipt')).toHaveCount(0)
  await page.getByRole('button', { name: 'Als Antwort verwenden' }).click()
  await expect(page.getByTestId('agent-submit')).toHaveAttribute('aria-label', 'Rückfrage beantworten')
  await expect(page.locator('.agent-composer-container').getByRole('radio')).toHaveCount(0)
  await expect(page.locator('.agent-model-trigger')).toBeHidden()
  await page.screenshot({ path: testInfo.outputPath('answer.png') })
})


test('a follow-up starts once and a hint typed across the finish needs a new choice', async ({ page }) => {
  await startDemoAnswer(page, 1080, 800)
  const composer = page.getByRole('textbox', { name: COMPOSER })
  await planFollowup(page, composer)
  await page.keyboard.type('Checkliste für morgen')
  await composer.press('Enter')
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Gespeichert')
  await composer.fill('Das gehört zur ersten Nachricht.')
  await page.clock.runFor(19000)
  await expect(page.getByTestId('agent-input-receipt')).toHaveCount(0)
  await expect(page.getByTestId('agent-run-status').or(page.locator('[data-run-recap]'))).toHaveCount(2)
  await expect(page.getByText('Checkliste für morgen', { exact: true })).toHaveCount(1)
  await expect(page.getByText(/Das ursprüngliche Ziel/)).toBeVisible()
  await expect(page.getByTestId('agent-submit')).toBeDisabled()
  await composer.press('Enter')
  await expect(composer).toHaveText('Das gehört zur ersten Nachricht.')
})

test('an explicitly queued task remains held when the user stops the active run', async ({ page }) => {
  await startDemoAnswer(page, 390, 844)
  const composer = page.getByRole('textbox', { name: COMPOSER })
  await planFollowup(page, composer)
  await page.keyboard.type('Nur nach vollständiger Antwort')
  await composer.press('Enter')
  await page.locator('form.agent-composer-container').getByRole('button', { name: 'Stoppen' }).click()
  await page.clock.runFor(20000)
  await expect(page.getByTestId('agent-input-receipt')).toContainText('Auftrag gestoppt')
  await expect(page.locator('[data-command-pill-kind="followup"]')).toHaveCount(0)
})


test('a late hint can become a separate run only through its explicit action', async ({ page }) => {
  await startDemoAnswer(page, 390, 844)
  const composer = page.getByRole('textbox', { name: COMPOSER })
  await page.clock.runFor(3500)
  await composer.fill('Zeige mir ein Beispiel.')
  await composer.press('Enter')
  await page.clock.runFor(18000)
  const receipt = page.getByTestId('agent-input-receipt')
  await expect(receipt).toContainText('Nicht mehr übernommen')
  await receipt.getByRole('button', { name: 'Als Folgeauftrag senden' }).click()
  await expect(receipt).toHaveCount(0)
  await expect(page.getByTestId('agent-run-status')).toBeVisible()
  await expect(page.getByText('Zeige mir ein Beispiel.', { exact: true })).toHaveCount(1)
})

test('changing the choice in an empty field never blocks the next manual turn', async ({ page }) => {
  await startDemoAnswer(page, 390, 844)
  const composer = page.getByRole('textbox', { name: COMPOSER })
  await planFollowup(page, composer)
  await composer.press('Control+a')
  await composer.press('Backspace')
  await expect(composer.locator('[data-command-pill-kind="followup"]')).toHaveCount(0)
  await page.clock.runFor(24000)
  await expect(page.getByText(/Das ursprüngliche Ziel/)).toHaveCount(0)
  await page.getByRole('textbox', { name: COMPOSER }).fill('Eine neue Frage')
  await expect(page.getByTestId('agent-submit')).toBeEnabled()
})


test('input, decision and stop remain reachable on a short screen', async ({ page }, testInfo) => {
  const composer = await openAgentDesk(page)
  await composer.fill('Zeige mir ein Beispiel.')
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await composer.press('Enter')
  await page.setViewportSize({ width: 390, height: 405 })
  await page.clock.runFor(1900)
  const form = page.locator('form.agent-composer-container')
  const stop = form.getByRole('button', { name: 'Stoppen', exact: true })
  const send = page.getByTestId('agent-submit')
  await expect(stop).toBeInViewport({ ratio: 1 })
  await expect(send).toHaveCount(0)
  await expect(stop.locator('[data-icon="Square"]')).toBeVisible()
  const appearance = (button: Locator) => button.evaluate((element) => {
    const { width, height, right } = element.getBoundingClientRect()
    const { backgroundColor, borderRadius, color } = getComputedStyle(element)
    return { shape: { width, height, right, borderRadius }, backgroundColor, color }
  })
  const stopped = await appearance(stop)
  // Compare two computed colours. WebKit serialises the raw token at a different precision.
  const stopColor = await page.evaluate(() => {
    const reference = document.createElement('span')
    reference.style.color = 'var(--destructive)'
    document.body.append(reference)
    const color = getComputedStyle(reference).color
    reference.remove()
    return color
  })
  await expect(stop.locator('[data-icon="Square"]')).toHaveCSS('color', stopColor)
  const answer = form.getByRole('textbox', { name: /Antwort schreiben/ })
  await answer.fill('Antwort')
  await expect(stop).toHaveCount(0)
  await expect(send).toBeEnabled()
  await expect(send).toHaveAttribute('aria-label', 'Rückfrage beantworten')
  const sending = await appearance(send)
  expect(sending.shape).toEqual(stopped.shape)
  expect(sending.backgroundColor).not.toBe(stopped.backgroundColor)
  expect(sending.color).not.toBe(stopped.color)
  await answer.fill('')
  await expect(stop).toBeInViewport({ ratio: 1 })
  await expect(send).toHaveCount(0)
  await expect(form.getByRole('radio')).toHaveCount(0)
  await answer.fill('Nenne auch Ausnahmen.')
  await page.screenshot({ path: testInfo.outputPath('short-390.png') })
  await expect(send).toBeInViewport({ ratio: 1 })
  await expect(stop).toHaveCount(0)
  const headerStop = page.getByTestId('agent-run-status').getByRole('button', { name: 'Stoppen' })
  await headerStop.scrollIntoViewIfNeeded()
  await expect(headerStop).toBeInViewport({ ratio: 1 })
  await page.getByRole('button', { name: 'Nur EU', exact: true }).click()
  await page.getByRole('button', { name: 'Pflichten', exact: true }).click()
  await page.getByRole('button', { name: 'Antworten', exact: true }).click()
  await page.clock.runFor(500)
  await expect(page.getByTestId('agent-composer-input').getByRole('textbox')).toHaveText('Nenne auch Ausnahmen.')
})


test('the command menu fits the field and replaces the response format in place', async ({ page }, testInfo) => {
  const editor = await openAgentDesk(page)
  await page.setViewportSize({ width: 390, height: 610 })
  await editor.click()
  await page.keyboard.type('Schreibe einen Bericht /')
  const popup = page.getByTestId('agent-commands')
  await expect(popup).toBeInViewport({ ratio: 1 })
  const box = (await popup.boundingBox())!
  const form = (await page.locator('.agent-composer-container').boundingBox())!
  expect(Math.abs(box.width - form.width)).toBeLessThan(3)
  expect(box.y + box.height).toBeLessThan(form.y)
  await expect(popup.getByRole('button', { name: /^\/followup/ })).toHaveCount(0)
  await page.screenshot({ path: testInfo.outputPath('commands.png') })
  await page.keyboard.type('canvas')
  await editor.press('Tab')
  const format = editor.locator('[data-command-pill-kind="responseForm"]')
  await expect(format).toHaveText('Canvas')
  await pick(page, '/chat', /^\/chat/)
  await expect(format).toHaveCount(1)
  await expect(format).toHaveText('Chat')
  await page.keyboard.type('/missing')
  await editor.press('Enter')
  await expect(page.getByTestId('agent-run-status')).toHaveCount(0)
  await expect(popup).toBeVisible()
  await editor.press('Escape')
  await expect(popup).toHaveCount(0)
})

test('a selected follow-up stays bound even before its first text character', async ({ page }, testInfo) => {
  await startDemoAnswer(page, 390, 844)
  const editor = page.getByTestId('agent-composer-input').getByRole('textbox')
  await planFollowup(page, editor)
  await expect(page.getByTestId('agent-submit')).toHaveCount(0)
  await page.keyboard.type('Erstelle eine Checkliste.')
  await page.screenshot({ path: testInfo.outputPath('followup.png') })
  await editor.press('Control+a')
  await editor.press('Backspace')
  await planFollowup(page, editor)
  await page.clock.runFor(24000)
  await expect(page.getByText(/Das ursprüngliche Ziel/)).toBeVisible()
  await page.keyboard.type('Noch nicht absenden')
  await expect(page.getByTestId('agent-submit')).toBeDisabled()
  await expect(page.getByTestId('agent-input-receipt')).toHaveCount(0)
})

test('a queued request shows elapsed wait without a predicted rank and then starts', async ({ page }, testInfo) => {
  const composer = await openAgentDesk(page)
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await composer.fill('Demo: Warteschlange')
  await composer.press('Enter')
  const header = page.getByTestId('agent-run-status')
  const clock = page.getByTestId('agent-run-clock')
  await expect(header.getByRole('status')).toHaveText('In der Warteschlange')
  await expect(clock).toHaveCount(0)
  await page.clock.runFor(6000)
  await expect(clock).toHaveAttribute('data-clock', 'queue')
  await expect(clock).toHaveText('00:00:06')
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: 800 })
    await expect(header).toBeInViewport()
    expect(await header.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)).toBe(true)
    await page.screenshot({ animations: 'disabled', path: testInfo.outputPath(`queued-${width}.png`) })
  }
  await page.clock.runFor(2200)
  await expect(clock).toHaveAttribute('data-clock', 'work')
  await expect(clock).toHaveText('00:00:00')
})

async function waitForDemoCapacity(page: Page) {
  const composer = await openAgentDesk(page)
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await composer.fill('Demo: Anbieterkapazität')
  await composer.press('Enter')
  const header = page.getByTestId('agent-run-status')
  const clock = page.getByTestId('agent-run-clock')
  await page.clock.runFor(4500)
  return { header, clock }
}

test('the composer stops a run while it waits for provider capacity', async ({ page }) => {
  await waitForDemoCapacity(page)
  const panel = page.getByTestId('agent-timeline-panel')
  await expect(panel.getByTestId('agent-run-status').getByRole('status')
    .filter({ hasText: 'Wartet auf Anbieterkapazität' })).toBeVisible()
  await page.locator('.agent-composer-actions').getByRole('button', { name: 'Stoppen', exact: true }).click()
  await page.clock.runFor(10000)
  await expect(panel.getByTestId('agent-run-end')).toContainText(/abgebrochen/i)
  await expect(panel.getByTestId('agent-run-status')).toHaveCount(0)
})

test('provider admission shows a separate live clock and clears when the model starts', async ({ page }, testInfo) => {
  const { header, clock } = await waitForDemoCapacity(page)
  await expect(header.getByRole('status')).toHaveText('Wartet auf Anbieterkapazität')
  await expect(header.getByTestId('agent-model-turn')).toHaveCount(0)
  await expect(header.getByText('Wartet auf Anbieterkapazität', { exact: true })).toHaveCount(1)
  await expect(clock).toHaveAttribute('data-clock', 'capacity')
  await expect(clock).toHaveText('00:00:02')
  await page.setViewportSize({ width: 390, height: 800 })
  await expect(header).toBeInViewport()
  await page.screenshot({ animations: 'disabled', path: testInfo.outputPath('capacity.png') })
  await page.clock.runFor(5000)
  await expect(header.getByRole('status')).not.toHaveText('Wartet auf Anbieterkapazität')
  await expect(clock).toHaveAttribute('data-clock', 'work')
})
