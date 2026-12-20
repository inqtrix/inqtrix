import { expect } from '@playwright/test'

export async function verifyPublishedAnswer(turn, text, message) {
  // A restored answer can already be ready while its text is still in flight.
  const answer = turn.getByTestId('agent-answer').last()
  await expect(answer).toHaveAttribute('data-answer-state', 'ready', { timeout: 30_000 })
  const body = answer.locator('.chat-markdown').first()
  await expect(body).toBeVisible({ timeout: 30_000 })
  await expect(body, message).toContainText(text, { useInnerText: true, ignoreCase: true, timeout: 30_000 })
}

export async function verifySynthesis(synthesis, name) {
  await verifyPublishedAnswer(synthesis, /12[.,\s]?500/, `${name} synthesis omitted the revised budget.`)
  const history = synthesis.getByRole('button', { name: /^Verlauf\b/ })
  if (await history.getAttribute('aria-expanded') === 'false') await history.click()
  const settings = synthesis.getByTestId('agent-run-settings')
  await settings.scrollIntoViewIfNeeded()
  await expect(settings).toBeInViewport()
  await expect(settings, `${name} synthesis did not display its disabled web policy.`)
    .toContainText('Web aus', { useInnerText: true })
}
