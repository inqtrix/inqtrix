import { expect, test, type Page, type Route } from '@playwright/test'

import { installBackendFreeDiscoveryRoutes, openView } from './demoApp'

// The question: does a start load the result of a finished research once,
// and never the result of a finished knowledge ask, which nothing reads? A
// server lists one of each, the knowledge ask first; the page counts the
// requests for their results.

const KNOWLEDGE = 'run-finished-knowledge'
const RESEARCH = 'run-finished-research'

function finished(runId: string, mode: 'knowledge' | 'research', question: string) {
  return {
    access: { mode: 'owner' },
    agent_overrides: {},
    created_at: 1_795_000_000,
    elapsed_seconds: 95,
    error: null,
    events_url: `/v1/runs/${runId}/events`,
    finished_at: 1_795_000_100,
    mode,
    question,
    queue_position: null,
    run_id: runId,
    snapshot: {},
    stack: 'fixture',
    started_at: 1_795_000_005,
    status: 'completed',
  }
}

async function serveTwoFinishedRuns(page: Page): Promise<Map<string, number>> {
  const resultRequests = new Map<string, number>()
  const json = (route: Route, body: unknown) => route.fulfill({
    body: JSON.stringify(body),
    contentType: 'application/json',
    status: 200,
  })
  await page.route('**/v1/runs?*', (route) => json(route, {
    data: [
      finished(KNOWLEDGE, 'knowledge', 'Was sagen die Verträge zur Kündigung?'),
      finished(RESEARCH, 'research', 'Wie entwickeln sich die Preise für Wärmepumpen in Europa?'),
    ],
    next_cursor: null,
  }))
  await page.route(/\/v1\/runs\/[^/?]+\/result$/, (route) => {
    const runId = new URL(route.request().url()).pathname.split('/')[3]
    resultRequests.set(runId, (resultRequests.get(runId) ?? 0) + 1)
    return json(route, {
      answer: 'Die Preise sinken.',
      metrics: {
        answer_bound_claims_count: 0, aspect_coverage: 0, claims: { quality_score: 0, status_counts: {} },
        completion_tokens: 0, confidence: 8, elapsed_seconds: 95, evidence_consistency: 0,
        evidence_contract_status: 'unknown', evidence_sufficiency: 0, prompt_tokens: 0, rounds: 1,
        sources: { quality_score: 0, tier_counts: {} }, total_citations: 0, total_queries: 1,
        unbound_answer_citations_count: 0, verified_claims_used_count: 0,
      },
      references: [],
      run_id: runId,
      status: 'completed',
      top_claims: [],
      top_sources: [],
    })
  })
  return resultRequests
}

test('a start loads the result of a finished research once and never that of a knowledge ask', async ({ page }) => {
  await page.addInitScript(() => {
    window.localStorage.setItem('inqtrix.researchDesk.locale', 'de')
  })
  await installBackendFreeDiscoveryRoutes(page)
  const resultRequests = await serveTwoFinishedRuns(page)
  await page.setViewportSize({ height: 1_080, width: 1_600 })
  await page.goto('/', { waitUntil: 'domcontentloaded' })
  await openView(page, 'Deep Research')

  await expect(page.locator('.inqtrix-research-card-place').filter({ hasText: 'Wärmepumpen' })).toBeVisible()
  await expect.poll(() => resultRequests.get(RESEARCH) ?? 0).toBe(1)
  // Long past the time a start needs to ask for every result it wants.
  await page.waitForTimeout(1_500)
  expect(resultRequests.get(RESEARCH)).toBe(1)
  expect(resultRequests.get(KNOWLEDGE) ?? 0).toBe(0)
})
