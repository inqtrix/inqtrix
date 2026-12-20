import { expect, test } from '@playwright/test'

// The question: does an answer show its text while the model writes it, busy,
// without a screen reader hearing each of its parts, still under reduced
// motion, and from its first word again after a reload in the middle of a
// sentence? And does it say once, politely, that its draft stands? The page
// plays the server; the coalescer, the reducer and the transcript are the
// desk's own.

const FIXTURE = '/browser-tests/fixtures/live-answer.html'

type Said = { answerSaid: string[] }

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
    // Every text a live region of the answer holds, from the first render on.
    const said: string[] = []
    ;(window as unknown as Said).answerSaid = said
    new MutationObserver(() => {
      const regions = document.querySelectorAll(
        '[data-testid="agent-answer"] [role="status"], [data-testid="agent-answer"] [aria-live], [data-testid="agent-answer"][aria-live]',
      )
      for (const region of regions) {
        const text = region.textContent ?? ''
        if (text && said[said.length - 1] !== text) said.push(text)
      }
    }).observe(document, { characterData: true, childList: true, subtree: true })
  })
  page.on('pageerror', (error) => {
    throw error
  })
  await page.emulateMedia({ reducedMotion: 'reduce' })
})

test('reveals only new prose while keeping the first words immediately readable', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  const now = 1_800_000_000_000
  await page.clock.install({ time: now })
  await page.clock.pauseAt(now + 1000)
  await page.goto(FIXTURE)
  await page.clock.runFor(620)
  const text = page.getByTestId('agent-answer-text')
  await expect(text).toContainText('Die Kennzeichnungspflicht')
  await page.clock.runFor(500)
  await expect(text.locator('.markdown-new-text')).toHaveText('Sie trifft Anbieter, deren Systeme Inhalte erzeugen,')
  await expect(text).toContainText('Die Kennzeichnungspflicht gilt ab August 2026. Sie trifft Anbieter')
  await page.clock.runFor(4000)
  await expect(text.locator('.markdown-new-text')).toHaveCount(0)
})

test('the live text of an answer is busy while written, says none of its parts and starts again from its first word after a reload', async ({ page }) => {
  await page.goto(FIXTURE)
  const answer = page.getByTestId('agent-answer')
  const text = answer.getByTestId('agent-answer-text')
  await expect(answer).toHaveAttribute('data-answer-state', 'live')
  await expect(answer).toHaveAttribute('aria-busy', 'true')
  await expect(page.getByTestId('agent-run-status').getByText('Entwurf', { exact: true })).toBeVisible()
  await expect(page.getByTestId('agent-run-status').getByRole('status')).toHaveText('Schreibt die Antwort')
  await expect(text).toContainText('Sie trifft Anbieter')
  // Under reduced motion the caret of the growing text stands still.
  await expect(answer.getByTestId('agent-answer-caret')).toBeVisible()
  await expect(answer.getByTestId('agent-answer-caret')).not.toHaveClass(/animate-pulse/)
  expect(await page.evaluate(() => (window as unknown as Said).answerSaid)).toEqual([])

  // A reload in the middle of a sentence: the text starts again from its
  // first word, each part once, and goes on.
  await expect(text).toContainText('Konformitätsbewertung')
  await page.reload()
  await expect(answer).toHaveAttribute('data-answer-state', 'live')
  const shown = await text.innerText()
  expect(shown.startsWith('Die Kennzeichnungspflicht gilt ab August 2026.')).toBe(true)
  expect(shown.split('Die Kennzeichnungspflicht').length - 1).toBe(1)
  expect(shown.split('Konformitätsbewertung').length - 1).toBe(1)
  await expect(text).toContainText('Die Aufsicht liegt bei den nationalen Behörden.')

  // Written: the draft stands, said once, then the published answer takes its place.
  await expect(answer).toHaveAttribute('data-answer-state', 'draft-reviewing')
  await expect(answer).not.toHaveAttribute('aria-busy', 'true')
  await expect(answer).toHaveAttribute('data-answer-state', 'ready', { timeout: 10_000 })
  expect(await page.evaluate(() => (window as unknown as Said).answerSaid))
    .toEqual(['Der Entwurf der Antwort steht und wird jetzt geprüft.'])
})
