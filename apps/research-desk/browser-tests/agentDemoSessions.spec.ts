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
  await expect(page.getByText('Arbeit abgeschlossen')).toHaveCount(0)
  await page.getByTestId('agent-run-restart').click()
  await expect(page.locator('.agent-inline-input').first())
    .toContainText('Welche Pflichten haben Anbieter von Hochrisiko-KI-Systemen nach dem AI Act?')
})

test('a chat opens with its question and its whole answer as a finished run', async ({ page }) => {
  await session(page, 'Darstellungsstandard').click()
  const answer = page.getByTestId('agent-answer')
  await expect(answer.getByRole('heading', { name: 'Darstellungsstandard am Beispiel einer Pumpstation' })).toBeVisible()
  await expect(answer.getByRole('heading', { name: '1. Tabellen' })).toBeVisible()
  await expect(page.getByText('Arbeit abgeschlossen')).toBeVisible()
})

test('the knowledge question opens the evidence of a citation', async ({ page }) => {
  await session(page, 'Wann gilt ein KI-System nach dem AI Act als Hochrisiko-System?').click()
  const answer = page.getByTestId('agent-answer')
  await expect(answer).toContainText('zwei Konstellationen')
  await answer.getByRole('link', { exact: true, name: 'K1' }).first().click()
  // The evidence names the cited document. Its passage the view reads from
  // the server, which the demo does not have: there it stays empty.
  await expect(page.getByRole('tab', { name: 'Beleg K1' })).toBeVisible()
  await expect(page.locator('[data-evidence-provenance="knowledge"]')).toContainText('kdoc-ai-act-volltext')
  await expect(page.getByText('EU-AI-Act-Volltext.pdf').first()).toBeVisible()
})
