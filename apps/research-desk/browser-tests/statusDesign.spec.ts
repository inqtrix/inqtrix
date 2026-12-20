import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { verifyPublishedAnswer, verifySynthesis } from '../../../tests/verification/fixtures/conversation-synthesis.mjs'

import { expect, test, type Page } from '@playwright/test'

// The question: does the run's status read as the status design says, at the
// moments a real run goes through? Each test replays a synthetic copy of a
// recorded run through the desk's reducer into its real transcript (the
// status replay) and reads the DOM at a second of the recording's server time.
// Reduced motion, so a changed line stands at once instead of crossfading.

const FIXTURE = '/browser-tests/fixtures/status-replay.html'
const COPIES = fileURLToPath(new URL('./fixtures/status-replay/', import.meta.url))
const PAGE_CLOCK = 1_800_000_000_000

type StoredEvent = { type: string; created_at: number; data: Record<string, unknown> }

/** The state of the replay, from its probe (`window.__statusReplay`). */
type ReplayWindow = { __statusReplay?: { state: string } }

function storedEvents(name: string): StoredEvent[] {
  const copy = JSON.parse(readFileSync(`${COPIES}${name}.json`, 'utf-8')) as {
    run: string
    events: Record<string, StoredEvent[]>
  }
  return copy.events[copy.run]
}

/** `hh:mm:ss` of whole seconds, as the desk writes a duration. */
function clock(seconds: number): string {
  const whole = Math.max(0, Math.round(seconds))
  return [Math.floor(whole / 3600), Math.floor((whole % 3600) / 60), whole % 60]
    .map((part) => String(part).padStart(2, '0'))
    .join(':')
}

/** Replays *name* on a stopped page clock up to *seconds* after its first
 * step; `stall` lets its stream stand still from that second on. */
async function playTo(page: Page, name: string, seconds: number, stall?: number) {
  await page.clock.install({ time: PAGE_CLOCK })
  await page.clock.pauseAt(PAGE_CLOCK + 1_000)
  await page.goto(`${FIXTURE}?case=${name}&speed=1${stall === undefined ? '' : `&stall=${stall}`}`)
  await expect.poll(() => page.evaluate(() => (window as unknown as ReplayWindow).__statusReplay?.state)).toBe('playing')
  await page.clock.runFor(Math.round(seconds * 1000))
}

/** Moves the replay on by *seconds*. */
async function playOn(page: Page, seconds: number) {
  await page.clock.runFor(Math.round(seconds * 1000))
}

const head = (page: Page) => page.getByTestId('agent-run-status').getByRole('status')
const runClock = (page: Page) => page.getByTestId('agent-run-clock')

const problems: string[] = []

test.beforeEach(async ({ page }) => {
  problems.length = 0
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.addInitScript(() => window.localStorage.setItem('inqtrix.researchDesk.locale', 'de'))
  page.on('pageerror', (error) => {
    throw error
  })
  page.on('console', (message) => {
    // The motion library says once that the person asked for reduced motion.
    if (message.text().startsWith('You have Reduced Motion enabled on your device.')) return
    if (message.type() === 'error' || message.type() === 'warning') problems.push(`${message.type()}: ${message.text()}`)
  })
})

test.afterEach(() => {
  expect(problems).toEqual([])
})

test('loads the desk typeface for replayed answers and Markdown samples', async ({ page }) => {
  await playTo(page, 'web-search', 15.5)
  for (const width of [390, 1060]) {
    await page.setViewportSize({ width, height: 800 })
    await expectDeskFont(page, '[data-testid="agent-answer"] .chat-markdown p')
  }
  await page.goto('/browser-tests/fixtures/markdown-rendering.html?variant=chat')
  await expectDeskFont(page, '.chat-markdown p')
  await expectDeskFont(page, '.katex-display .mathnormal', 'KaTeX_Math')
})

async function expectDeskFont(page: Page, selector: string, family = 'Inter Variable') {
  const sample = page.locator(selector).first()
  await expect(sample).toBeVisible()
  const loaded = await sample.evaluate(async (element) => {
    const style = getComputedStyle(element)
    const faces = await document.fonts.load(
      `${style.fontStyle} ${style.fontWeight} ${style.fontSize} ${style.fontFamily}`,
      element.textContent ?? '',
    )
    return faces.map((face) => face.family.replace(/["']/g, ''))
  })
  expect.soft(loaded, selector).toContain(family)
}

test('names the activity in the head: the wait with its own time, the answer while its text flows, the review', async ({ page }) => {
  // child-run: parked on an approval from 4.47 s to 5.09 s, its answer's text
  // flows from 100.6 s to 102.6 s, its review runs from 102.6 s to 116.6 s.
  await playTo(page, 'child-run', 4.8)
  await expect(head(page)).toHaveText('Wartet auf deine Freigabe')
  // The clock counts the wait itself, not the run's time since its start.
  await expect(runClock(page)).toHaveText('00:00:00')

  await playOn(page, 25.7)
  // At 30.5 s, read at its tick at 30 s: the run worked 30.06 s since its
  // start, 0.62 s of them waiting for the approval.
  await expect(runClock(page)).toHaveText('00:00:29')

  await playOn(page, 71)
  await expect(head(page)).toHaveText('Schreibt die Antwort')
  await page.getByRole('button', { exact: true, name: 'EN' }).click()
  await expect(head(page)).toHaveText('Writing the answer')
  await page.getByRole('button', { exact: true, name: 'DE' }).click()

  await playOn(page, 8.5)
  await expect(head(page)).toHaveText('Prüft die Antwort')
})

async function trackAnswerStatus(page: Page) {
  const status = head(page)
  await expect(status).toHaveText('Schreibt die Antwort')
  const seen = await status.evaluateHandle((node) => {
    const values = [node.textContent]
    new MutationObserver(() => {
      if (values.at(-1) !== node.textContent) values.push(node.textContent)
    }).observe(node, { childList: true, characterData: true, subtree: true })
    return values
  })
  return { seen, status }
}

test('publishing a reviewed answer never reopens the search or the writing stage', async ({ page }) => {
  await playTo(page, 'web-search', 9.8)
  const { seen } = await trackAnswerStatus(page)
  await playOn(page, 6)
  await expect(page.getByTestId('agent-answer')).toHaveAttribute('data-answer-state', 'ready')
  expect(await seen.jsonValue()).toEqual(['Schreibt die Antwort', 'Prüft die Antwort'])
})

test('moves from the last answer frame to review without flashing an idle or thinking state', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await playTo(page, 'no-tools', 7)
  const firstLine = page.getByTestId('agent-answer').locator('.chat-markdown p').first()
  const positions = async () => {
    const tops = []
    for (const width of [360, 375, 390, 412, 768]) {
      await page.setViewportSize({ width, height: 844 })
      await page.evaluate(() => document.fonts.ready)
      tops.push((await firstLine.boundingBox())!.y)
    }
    return tops
  }
  const start = await positions()
  const { seen, status } = await trackAnswerStatus(page)
  await playOn(page, 2)
  await expect(status).toHaveText('Prüft die Antwort')
  expect(await positions()).toEqual(start)
  expect(await seen.jsonValue()).toEqual(['Schreibt die Antwort', 'Prüft die Antwort'])
})

test('requests and approvals share the tool text edge during work and in the recap', async ({ page }) => {
  await page.setViewportSize({ width: 1100, height: 840 })
  await playTo(page, 'web-search', 6)
  const transcript = page.getByTestId('status-replay')
  const request = transcript.getByText('Werkzeug-Freigabe angefragt', { exact: true })
  const approval = transcript.getByText('Werkzeug freigegeben', { exact: true })
  const search = transcript.getByTestId('agent-activity-text')
  const aligned = async () => {
    // Measure the first word, since a full-width box can still align its text to the right.
    const left = (node: Element) => {
      const first = document.createTreeWalker(node, NodeFilter.SHOW_TEXT).nextNode()!
      const range = document.createRange()
      range.selectNodeContents(first)
      return range.getBoundingClientRect().left
    }
    await expect(approval).toBeVisible()
    const anchor = await search.evaluate(left)
    expect(Math.abs(await request.evaluate(left) - anchor)).toBeLessThan(1)
    expect(Math.abs(await approval.evaluate(left) - anchor)).toBeLessThan(1)
  }
  await aligned()
  await playOn(page, 10)
  await transcript.getByRole('button', { name: /Verlauf.*Schritte/ }).click()
  await page.setViewportSize({ width: 375, height: 812 })
  await playOn(page, 0.4)
  await aligned()
  await expect(transcript.locator('[data-icon="ShieldCheck"]')).toHaveCount(1)
})

test('keeps one review line and the chosen history open across publication', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await playTo(page, 'web-search', 13)
  await expect(head(page)).toHaveText('Prüft die Antwort')
  const transcript = page.getByTestId('status-replay')
  expect(await transcript.innerText()).not.toContain('Verifikations-Durchlauf')
  const toggle = transcript.getByRole('button', { name: /Verlauf.*Schritte/ })
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await toggle.focus()
  await page.keyboard.press('Space')
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  const history = page.locator('[id="' + await toggle.getAttribute('aria-controls') + '"]')
  const request = 'Werkzeug-Freigabe angefragt'
  const granted = 'Werkzeug freigegeben'
  const search = /^Websuche · /
  const order = history.getByTestId('agent-activity-text')
    .or(history.getByText(request, { exact: true }))
    .or(history.getByText(granted, { exact: true }))
  await expect(order).toHaveText([search, request, granted])
  await playOn(page, 3)
  await expect(page.locator('[data-run-recap="complete"]')).toBeVisible()
  await expect(order).toHaveText([request, granted, search])
  await expect(toggle).toBeFocused()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await expect(page.getByTestId('agent-run-settings')).toBeVisible()
  await page.keyboard.press('Enter')
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  await expect(page.getByTestId('agent-run-settings')).not.toBeInViewport()
})

test('the conversation check reads the published text and opens the saved settings', async ({ page }, info) => {
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Gespeicherte Antwort' }).click()
  const turn = page.locator('main > div')
  const answer = turn.getByTestId('agent-answer')
  await expect(answer).toHaveAttribute('data-answer-state', 'ready')
  await expect(answer.locator('.chat-markdown')).toHaveCount(0)
  await turn.screenshot({ path: info.outputPath('before-text.png') })
  await Promise.all([
    verifyPublishedAnswer(turn, 'budget beträgt', 'The saved result must name the budget.'),
    verifySynthesis(turn, info.project.name),
    page.getByRole('button', { name: 'Antworttext geladen' }).click(),
  ])
  await expect(turn.getByTestId('agent-run-settings')).toBeVisible()
  await turn.screenshot({ path: info.outputPath('with-text.png') })
})

test('a research row keeps the executed question after progress and completion', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Rechercheauftrag' }).click()
  const row = page.getByTestId('agent-activity-text')
  await expect(row).toHaveCount(1)
  await expect(row).toContainText('Web-Recherche (Unterauftrag)')
  await expect(row).toContainText('Nenne für jede Frist die Fundstelle im Original.', { timeout: 2000 })
  const before = (await row.boundingBox())!
  await row.click()
  await expect(row).toHaveAttribute('aria-expanded', 'true')
  expect((await row.boundingBox())!.height).toBeGreaterThan(before.height)
  expect(await row.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true)
  await page.locator('main > div').screenshot({ path: info.outputPath('research-question.png') })
  await row.press('Space')
  await expect(row).toHaveAttribute('aria-expanded', 'false')
})

test('only a clipped activity offers a visible toggle and opens in place', async ({ page }, info) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  const row = page.getByTestId('agent-activity-text').filter({ hasText: 'Quellen vergleichen und Aussagen belegen' })
  const arrow = row.locator('[data-icon="ChevronRight"]')
  await expect(row).toBeVisible()
  await expect(arrow).toBeVisible({ timeout: 2000 })
  await expect(row).toHaveAttribute('aria-expanded', 'false')
  const closed = (await row.boundingBox())!
  await row.locator('..').screenshot({ path: info.outputPath('assignment-closed.png') })
  await row.press('Enter')
  await expect(row).toHaveAttribute('aria-expanded', 'true')
  await expect(arrow).toBeVisible()
  expect((await row.boundingBox())!.height).toBeGreaterThan(closed.height)
  await expect(row).toBeFocused()
  await row.locator('..').screenshot({ path: info.outputPath('assignment-open.png') })
  await row.press('Space')
  await expect(row).toHaveAttribute('aria-expanded', 'false')
  await page.setViewportSize({ width: 1152, height: 900 })
  await expect(arrow).toBeHidden()
  await expect(row).toBeDisabled()
  await page.setViewportSize({ width: 360, height: 780 })
  await expect(arrow).toBeVisible()
  await row.click()
  await expect(row).toHaveAttribute('aria-expanded', 'true')
})

test('a search spanning the history boundary is one step with its original detail', async ({ page }) => {
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Langer Verlauf' }).click()
  const history = page.getByRole('button', { name: /Verlauf.*Schritte/ })
  await expect(history).toContainText('2 Schritte geladen')
  await history.click()
  await page.getByTestId('agent-hidden-steps').getByRole('button').click()
  await expect(page.getByTestId('agent-hidden-steps')).toHaveCount(0)
  await expect(history).toHaveText('3 Schritte')
  const search = page.getByTestId('agent-activity-item')
  await expect(search).toHaveCount(1)
  await expect(search).toContainText('Fachliteratur')
  await expect(search.locator('[data-icon="Check"]')).toHaveCount(1)
})

test('a finished search displaced with its start still follows the decision after loading', async ({ page }) => {
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Ältere Ergebnisse' }).click()
  const history = page.getByRole('button', { name: /Verlauf.*Schritte/ })
  await history.click()
  await page.getByTestId('agent-hidden-steps').getByRole('button').click()
  await expect(history).toHaveText('4 Schritte')
  const rows = page.getByTestId('agent-activity-item')
  await expect(rows.or(page.getByText('Werkzeug freigegeben', { exact: true })))
    .toHaveText(['Werkzeug freigegeben', /Fachliteratur/, /Zweite Suche/])
  await expect(rows.locator('[data-icon="Check"]')).toHaveCount(2)
})

test('the history offers the missing part again when the live window advances', async ({ page }) => {
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Verlauf bis zur Freigabe' }).click()
  const older = page.getByTestId('agent-hidden-steps')
  await older.getByRole('button').click()
  await expect(older).toHaveCount(0)
  await expect(page.getByTestId('agent-activity-item')).toContainText('Fachliteratur')
  await page.getByRole('button', { name: 'Langer Verlauf' }).click()
  await page.locator('[data-run-recap]').getByRole('button', { name: /Verlauf/ }).click()
  await expect(older).toContainText('1 älterer Schritt ausgeblendet')
  await older.getByRole('button').click()
  await expect(older).toHaveCount(0)
  await expect(page.getByText('Werkzeug-Freigabe angefragt', { exact: true })).toBeVisible()
  await expect(page.getByTestId('agent-activity-item')).toHaveCount(1)
})

test('a later gap never turns a displaced refusal into a successful search', async ({ page }) => {
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Verlauf bis zur Freigabe' }).click()
  const older = page.getByTestId('agent-hidden-steps')
  await older.getByRole('button').click()
  await expect(older).toHaveCount(0)
  await page.getByRole('button', { name: 'Ablehnung im älteren Verlauf' }).click()
  await page.locator('[data-run-recap]').getByRole('button', { name: /Verlauf/ }).click()
  await expect(older).toBeVisible()
  const row = page.getByTestId('agent-activity-item')
  await expect(row).toContainText('Fachliteratur')
  await expect(row.locator('[data-icon="Check"]')).toHaveCount(0)
  await older.getByRole('button').click()
  await expect(row).toContainText('Abgelehnt')
  await expect(row.locator('[data-icon="X"]')).toHaveCount(1)
})

test('the decision owns the scope and the review keeps its reasons one click away', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 })
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Offene Änderungen' }).click()
  const request = page.getByText('Werkzeug-Freigabe angefragt', { exact: true })
  await expect(request).toBeVisible()
  const grant = page.getByText('Für den Rest des Laufs freigegeben', { exact: true })
  await expect(grant).toBeVisible()
  expect(await grant.evaluate((node) => node.getBoundingClientRect().left))
    .toBeCloseTo(await request.evaluate((node) => node.getBoundingClientRect().left), 0)
  await expect(page.getByText('Werkzeug freigegeben', { exact: true })).toHaveCount(0)
  const narration = page.getByText('Ich vergleiche die Quellen.', { exact: true })
  const size = (n: Element) => getComputedStyle(n).fontSize
  await expect(narration).toBeVisible()
  expect(await narration.evaluate(size)).toBe(await request.evaluate(size))
  const result = page.getByText(/Die Hinweise gelten für Anträge/)
  expect(await result.evaluate((node) => node.scrollHeight <= node.clientHeight + 1)).toBe(true)
  const button = page.getByRole('button', { name: 'Nur ein Teil der Änderungen wurde übernommen' })
  const reason = page.getByText('Quelle ergänzen. · Dokument wurde zwischenzeitlich geändert', { exact: true })
  await expect(reason).toBeHidden()
  await button.focus()
  await page.keyboard.press('Space')
  await expect(reason).toBeVisible()
  await expect(button).toBeFocused()
  await page.getByRole('button', { name: 'EN', exact: true }).click()
  await expect(page.getByText('Quelle ergänzen. · the document changed meanwhile')).toBeVisible()
})

test('parallel evidence reads keep the open group and its focus when the results change order', async ({ page }) => {
  await page.clock.install({ time: PAGE_CLOCK })
  await page.clock.pauseAt(PAGE_CLOCK + 1_000)
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: '5 Belegabrufe starten' }).click()
  await page.getByRole('button', { name: 'Antwort schreiben' }).click()
  const history = page.getByRole('button', { name: /Verlauf.*Schritte/ })
  await history.click()
  const group = page.getByTestId('agent-evidence-reads')
  const toggle = group.getByRole('button')
  await toggle.click()
  const items = group.getByRole('listitem')
  await expect(items).toHaveCount(5)
  const order = await items.allTextContents()
  expect(order[0]).toContain('Originaldefinition')
  await page.getByRole('button', { name: 'Abrufe in umgekehrter Folge beenden' }).click()
  await toggle.focus()
  await page.clock.runFor(1200)
  await expect(page.locator('[data-run-recap="complete"]')).toBeVisible()
  await expect(toggle).toBeFocused()
  await expect(toggle).toHaveAttribute('aria-expanded', 'true')
  await expect(items).toHaveText(order.reverse())
})

test('keeps the selected passage and its first line still when the draft is published unchanged', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await playTo(page, 'web-search', 13)
  const paragraph = page.getByTestId('agent-answer').locator('.chat-markdown p').first()
  await expect(paragraph).toBeVisible()
  await page.evaluate(() => document.fonts.ready)
  const box = await paragraph.boundingBox()
  if (!box) throw new Error('Missing draft line')
  await page.mouse.move(box.x + 2, box.y + 8)
  await page.mouse.down()
  await page.mouse.move(box.x + 96, box.y + 8, { steps: 4 })
  await page.mouse.up()
  const selected = () => page.evaluate(() => document.getSelection()?.toString())
  const before = await selected()
  expect(before?.length).toBeGreaterThan(5)
  await playOn(page, 3)
  await expect(page.getByTestId('agent-answer')).toHaveAttribute('data-answer-state', 'ready')
  expect.soft(await selected()).toBe(before)
  expect.soft((await paragraph.boundingBox())?.y).toBe(box.y)
})

test('counts only work as the run time of the recap and names the wait for the person apart', async ({ page }) => {
  // The desk takes the run's time from its stored start to its stored end,
  // and its wait from the row that parks it to the row after it.
  const events = storedEvents('child-run')
  const at = (type: string) => events.find((event) => event.type === type)!.created_at
  const elapsed = at('inqtrix.run.completed') - at('inqtrix.run.started')
  const parked = events.findIndex((event) => event.type === 'inqtrix.run.waiting' && event.data.status === 'waiting_for_approval')
  const waited = events[parked + 1].created_at - events[parked].created_at

  await playTo(page, 'child-run', 117.5)

  const recap = page.locator('[data-run-recap]')
  await recap.getByRole('button', { name: /Verlauf.*Schritte/ }).click()
  await expect(recap).toContainText(`${clock(elapsed - waited)} Laufzeit · ${clock(waited)} auf dich gewartet`)
  await expect(recap).not.toContainText(`${clock(elapsed)} Laufzeit`)
})

test('says calmly that nothing new came after a minute without any event, counted from the event time', async ({ page }) => {
  // no-tools: its answer's text flows from 2.2 s on; the stream stands still
  // after 5 s, its newest frame written at about 4.9 s, its newest stored row
  // at 0.2 s.
  await playTo(page, 'no-tools', 62, 5)
  await expect(page.getByTestId('agent-answer-text')).toBeVisible()
  await expect(page.getByTestId('agent-run-quiet')).toHaveCount(0)
  await expect(page.getByTestId('agent-run-status')).not.toContainText('Zwischen')

  await playOn(page, 4)
  await expect(page.getByTestId('agent-run-quiet')).toHaveText('Keine neuen Zwischenstände seit 1 min')

  await playOn(page, 60)
  await expect(page.getByTestId('agent-run-quiet')).toHaveText('Keine neuen Zwischenstände seit 2 min')
})

test('shows a delegation once, as the child line with its stage and counters, and the head names the activity', async ({ page }) => {
  // child-run: its child evaluates its findings from 75.2 s to 80.4 s, after
  // a search of 6 queries, 14 sources and 18 statements.
  await playTo(page, 'child-run', 78)

  await expect(head(page)).toHaveText('Teilauftrag arbeitet')
  const transcript = page.getByTestId('status-replay')
  await expect.poll(async () => (await transcript.textContent())?.split('Web-Recherche (Unterauftrag)').length)
    .toBe(2)
  await expect(page.getByTestId('agent-child-progress'))
    .toHaveText('Unterauftrag · Bewertet die Funde · 6 Suchanfragen · 14 Quellen · 18 Aussagen')
})

test('folds the work plan once the answer is written, shows finished steps as finished, and never dates the plan', async ({ page }) => {
  // child-run: the plan's first step is served by the delegation, which ends
  // at 97.3 s; the answer's text flows from 100.6 s on.
  await playTo(page, 'child-run', 30)
  const plan = page.getByTestId('agent-todo-list')
  await expect(plan.locator('li')).toHaveCount(3)
  await expect(plan).not.toContainText('gemeldet vor')

  await playOn(page, 71.5)
  await expect(page.getByTestId('agent-todo-toggle')).toHaveAttribute('aria-expanded', 'false')
  await expect(plan).toContainText('Aufgabenplan · 1/3 als erledigt gemeldet')
  await expect(plan.locator('li')).toHaveCount(0)
  await expect(plan).not.toContainText('gemeldet vor')

  await page.getByTestId('agent-todo-toggle').click()
  await expect(plan.locator('li').first().locator('[data-icon="Check"]')).toHaveCount(1)
})

test('words the search plainly and keeps the effort off the model mark, in the detail only', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 })
  await playTo(page, 'web-search', 15.5)

  const transcript = page.getByTestId('status-replay')
  await expect(transcript).not.toContainText('Instant')
  const recap = page.locator('[data-run-recap="complete"]')
  const toggle = recap.getByRole('button', { name: /Verlauf.*Schritte/ })
  await expect(toggle).toHaveAttribute('aria-expanded', 'false')
  const answer = page.getByTestId('agent-answer')
  const box = (await recap.boundingBox())!
  const gap = (await answer.boundingBox())!.y - box.y - box.height
  expect(gap).toBeGreaterThanOrEqual(0)
  expect(gap).toBeLessThanOrEqual(4)
  const closed = await recap.innerText()
  expect(closed).toMatch(/Inqtrix.*\d{2}\.\d{2}\.\d{4}.*\d{2}:\d{2}.*gpt-6\.1-terra.*\d+ Schritte/s)
  expect(closed).not.toMatch(/Arbeit abgeschlossen|Laufzeit|Aufwand/)
  expect(await recap.evaluate((el) => el.clientHeight)).toBeLessThanOrEqual(32)
  await toggle.click()
  await expect(recap.getByText('Antwort geprüft', { exact: true })).toBeVisible()
  await expect(page.getByTestId('agent-activity-text').first()).toHaveText(/^Websuche · /)
  await expect(page.getByTestId('agent-answer-model')).toHaveText('gpt-6.1-terra')
  await expect(page.getByTestId('agent-run-settings')).toContainText('gpt-6.1-terra · Aufwand mittel')
})

test('a saved conversation that cannot resume explains the stop and keeps the restart action', async ({ page }, info) => {
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Fortsetzung unsicher' }).click()
  const end = page.getByTestId('agent-run-end')
  for (const width of [390, 1080]) {
    await page.setViewportSize({ width, height: 840 })
    await expect(end).toContainText('Die Reihenfolge der gespeicherten Schritte ist unklar.')
    await expect(end).toContainText('Der bisherige Stand bleibt erhalten.')
    await expect(end).not.toContainText('checkpoint_order_unsafe')
    await expect(page.getByTestId('agent-run-restart')).toBeVisible()
    expect(await end.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true)
    await end.screenshot({ path: info.outputPath(`resume-${width}.png`) })
  }
  await page.getByRole('button', { name: 'EN', exact: true }).click()
  await expect(end).toContainText('The previous state was preserved.')
})


test('keeps the parent and delegated budgets separate on wide and narrow screens', async ({ page }, info) => {
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Verbrauch zeigen' }).click()
  const details = page.getByTestId('agent-budget')
  await expect(details).toContainText('21.290 Tokens')
  await page.getByRole('button', { name: 'Nächster Messwert' }).click()
  await expect(details).toContainText('22.000 Tokens')
  await details.getByRole('button', { name: /Verbrauch/ }).click()
  await expect(details.getByRole('meter', { name: 'Kosten' })).toHaveAttribute('aria-valuemax', '1234500')
  await expect(details.getByRole('meter', { name: 'Tokens' })).toHaveAttribute('aria-valuemax', '75000')
  await expect(details.getByRole('meter', { name: 'Tokens' })).toHaveAttribute('aria-valuenow', '22000')
  await expect(details.getByRole('meter', { name: 'Modellaufrufe' })).toHaveCount(2)
  await expect(details.getByRole('meter', { name: 'Werkzeugaufrufe' }).first()).toHaveAttribute('aria-valuenow', '12')
  for (const width of [1152, 390]) {
    await page.setViewportSize({ width, height: 900 })
    if (width === 390) await page.getByRole('button', { name: 'Hell' }).click()
    await expect.poll(() => details.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true)
    await details.screenshot({ path: info.outputPath(`budget-${width}.png`) })
  }
  await page.getByRole('button', { name: 'EN', exact: true }).click()
  await expect(details.getByRole('meter', { name: 'Model calls' })).toHaveCount(2)
})


test('document reading has its own stop and keeps a partial result visible', async ({ page }, info) => {
  await page.goto('/browser-tests/fixtures/agent-activity.html')
  await page.getByRole('button', { name: 'Dokumentanalyse', exact: true }).click()
  const child = page.getByTestId('agent-child-progress')
  await page.locator('main > div').screenshot({ path: info.outputPath('reading-start.png') })
  await expect(child).toContainText('Wertet die Abschnitte aus')
  await expect(child).toContainText('15/32')
  await expect(child).not.toContainText('Unterauftrag · arbeitet')
  for (const width of [1152, 390]) {
    await page.setViewportSize({ width, height: 900 })
    if (width === 390) await page.getByRole('button', { name: 'Hell' }).click()
    await expect.poll(() => child.evaluate((node) => node.scrollWidth <= node.clientWidth)).toBe(true)
    await page.locator('main > div').screenshot({ path: info.outputPath(`reading-${width}.png`) })
  }
  await child.getByRole('button', { name: 'Unterauftrag stoppen' }).click()
  await expect(page.getByText('Gestoppt fixture-agent-reading', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: 'Teilbefund' }).click()
  await expect(page.getByText('Teilergebnis · Grenze erreicht (Modellaufrufe)', { exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Unterauftrag stoppen' })).toHaveCount(0)
  await page.locator('main > div').screenshot({ path: info.outputPath('reading-partial.png') })
})
