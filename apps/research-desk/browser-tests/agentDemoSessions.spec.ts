import { expect, test, type Page } from '@playwright/test'

import { enableDemoMode, installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: does the demo bring its conversations into the Agent Desk as
// sessions in the sidebar, does each open as a finished conversation (a chat
// with its answers, the knowledge question with its cited passages), do its
// research runs stay out of them (they stand under "Deep Research"), and does
// none of it reach a server?

const writes: string[] = []

test.beforeEach(async ({ page }) => {
  writes.length = 0
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  page.on('pageerror', (error) => {
    throw error
  })
  page.on('request', (request) => {
    if (/\/v1\/agent-session/.test(request.url()) && request.method() !== 'GET') {
      writes.push(`${request.method()} ${new URL(request.url()).pathname}`)
    }
  })
  await page.setViewportSize({ height: 900, width: 1_440 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await enableDemoMode(page)
  // The demo switch is in the settings; the sessions are the Agent Desk's.
  await openView(page, 'Agent Desk')
})

test.afterEach(() => {
  expect(writes).toEqual([])
})

function session(page: Page, title: string) {
  return page.getByRole('complementary', { name: 'Sitzungen' }).getByRole('button', { exact: true, name: title })
}

test('the demo lists its chats and its knowledge question as sessions, its research runs not', async ({ page }) => {
  for (const title of [
    'Darstellungsstandard',
    'Digitaler Zwilling eines Batteriespeichers',
    'Wann gilt ein KI-System nach dem AI Act als Hochrisiko-System?',
  ]) {
    await expect(session(page, title)).toBeVisible()
  }
  await expect(session(page, 'Gibt es ein Tool für einen digitalen Kleiderschrank, was sind die aktuellen Entwicklungen auf diesem Gebiet?')).toHaveCount(0)
})

test('a question a restart of the server ended offers to start it again, and that puts the question into the input', async ({ page }) => {
  await session(page, 'Pflichten für Anbieter von Hochrisiko-KI').click()
  await expect(page.getByText('Ein Neustart des Servers hat den Auftrag unterbrochen.', { exact: false })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Arbeit abgeschlossen' })).toHaveCount(0)
  await page.getByTestId('agent-run-restart').click()
  await expect(page.locator('.agent-inline-input').first())
    .toContainText('Welche Pflichten haben Anbieter von Hochrisiko-KI-Systemen nach dem AI Act?')
})

test('navigation and session names have the same rhythm beside the chat', async ({ page }) => {
  await session(page, 'Darstellungsstandard').click()
  const sidebar = page.locator('[data-frame-sidebar]')
  const buttons = sidebar.locator('[data-frame-areas] button')
  const rows = sidebar.locator('[data-agent-session-section] [data-agent-session-id]')
  const pitch = async (list: typeof rows) => list.evaluateAll((items) =>
    items[1].getBoundingClientRect().top - items[0].getBoundingClientRect().top)
  await expect(buttons.first()).toHaveCSS('font-size', '13px')
  await expect(rows.first().locator('[data-explorer-name]')).toHaveCSS('font-size', '13px')
  await expect(page.getByTestId('agent-answer').locator('.chat-markdown p').first()).toHaveCSS('font-size', '14px')
  expect.soft(await pitch(buttons)).toBe(32)
  expect.soft(await pitch(rows)).toBe(32)
})

test('a chat opens with its question and its whole answer as a finished run', async ({ page }) => {
  await session(page, 'Darstellungsstandard').click()
  const answer = page.getByTestId('agent-answer')
  await expect(answer.getByRole('heading', { name: 'Darstellungsstandard am Beispiel einer Pumpstation' })).toBeVisible()
  await expect(answer.getByRole('heading', { name: '1. Tabellen' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Arbeit abgeschlossen' })).toBeVisible()
})

test('the same knowledge references travel with a folded answer and its canvas copy', async ({ page }) => {
  await page.evaluate(() => {
    Object.defineProperty(navigator, 'clipboard', {
      value: { writeText: async (value: string) => { document.documentElement.dataset.copied = value } },
      configurable: true,
    })
  })
  await session(page, 'Wann gilt ein KI-System nach dem AI Act als Hochrisiko-System?').click()
  const answer = page.getByTestId('agent-answer')
  const sources = answer.getByTestId('agent-sources')
  const summary = sources.getByRole('button', { name: '2 Quellen' })
  await expect(summary).toHaveAttribute('aria-expanded', 'false')
  await answer.getByRole('button', { name: 'Antwort kopieren' }).click()
  const clipboard = () => page.locator('html').getAttribute('data-copied')
  await expect.poll(clipboard).toContain('EU-AI-Act-Volltext.pdf')
  const text = await clipboard()
  expect(text?.match(/^## Quellen$/gm)).toHaveLength(1)
  expect(text).toContain('Abschnitt 2, 8')
  expect(text).not.toContain('kdoc-')
  await answer.getByRole('button', { name: 'Im Canvas öffnen' }).click()
  const panel = page.locator('#agent-canvas-panel')
  const row = panel.getByRole('button', { name: /EU-AI-Act-Volltext/ }).first()
  await expect(row.locator('svg').last()).toBeVisible()
  await expect(row).toHaveAttribute('aria-expanded', 'false')
  await row.press('Enter')
  await expect(row).toHaveAttribute('aria-expanded', 'true')
  await page.evaluate(() => { delete document.documentElement.dataset.copied })
  await panel.getByRole('button', { name: 'Markdown kopieren' }).click()
  await expect.poll(clipboard).toBe(text)
})

test('the chat cannot copy an older version while the same canvas has an unsaved change', async ({ page }) => {
  await session(page, 'Wann gilt ein KI-System nach dem AI Act als Hochrisiko-System?').click()
  const answer = page.getByTestId('agent-answer')
  await answer.getByRole('button', { name: 'Im Canvas öffnen' }).click()
  const panel = page.locator('#agent-canvas-panel')
  await panel.getByRole('button', { name: 'Memo bearbeiten' }).click()
  await page.route(/\/v1\/runs\/[^/]+\/artifacts\/[^/]+$/, route => route.fulfill({ status: 503, json: {} }))
  const editor = panel.getByRole('textbox', { name: 'Dokumentinhalt' })
  await editor.click()
  await page.keyboard.type('Entwurf')
  await expect(panel.getByRole('button', { name: 'Markdown kopieren' })).toBeDisabled()
  await expect(panel.getByRole('alert')).toContainText('Speichern fehlgeschlagen')
  await expect(answer.getByRole('button', { name: 'Antwort kopieren' })).toBeDisabled()
})

test('the knowledge question opens the evidence of a citation', async ({ page }) => {
  await session(page, 'Wann gilt ein KI-System nach dem AI Act als Hochrisiko-System?').click()
  const answer = page.getByTestId('agent-answer')
  await expect(answer).toContainText('zwei Konstellationen')
  await answer.locator('a[href="#kref-K1"]').first().click()
  // The evidence names the cited document. Its passage the view reads from
  // the server, which the demo does not have: there it stays empty.
  await expect(page.getByRole('tab', { name: 'Beleg K1' })).toBeVisible()
  const panel = page.locator('[data-evidence-provenance="knowledge"]')
  await expect(panel).toBeVisible()
  expect(await page.locator('[data-scroll-area-viewport]').filter({ has: panel }).last().innerText()).not.toContain('kdoc-ai-act-volltext')
  const details = panel.getByText('Technische Details', { exact: true })
  await details.click()
  await expect(panel.getByText('kdoc-ai-act-volltext', { exact: true })).toBeVisible()
  await expect(page.getByText('EU-AI-Act-Volltext.pdf').first()).toBeVisible()
})
