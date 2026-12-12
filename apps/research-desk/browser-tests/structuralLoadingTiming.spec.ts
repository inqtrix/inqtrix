import { expect, test } from '@playwright/test'

test('sub-threshold cold work never paints a fallback', async ({ page }) => {
  await page.goto('/browser-tests/fixtures/structural-loading.html?readyAfterMs=750')
  const region = page.locator('[data-structural-region]')
  await expect(region).toHaveAttribute('data-structural-state', 'ready', { timeout: 5_000 })
  await expect(page.locator('[data-structural-fallback]')).toHaveCount(0)
  await expect(page.locator('[data-fixture-target]')).toBeVisible()
})

test('a painted fallback observes its minimum dwell and single reveal', async ({ page }) => {
  await page.goto('/browser-tests/fixtures/structural-loading.html?readyAfterMs=900')
  const fallback = page.locator('[data-structural-fallback]')
  await expect(fallback).toBeVisible({ timeout: 2_000 })
  const appearedAt = await page.evaluate(() => performance.now())
  await expect(fallback).toHaveCount(0, { timeout: 3_000 })
  const disappearedAt = await page.evaluate(() => performance.now())

  expect(disappearedAt - appearedAt).toBeGreaterThanOrEqual(280)
  await expect(page.locator('[data-fixture-target]')).toBeVisible()
  await expect(page.locator('[data-structural-region]')).toHaveAttribute(
    'data-structural-state',
    'ready',
  )
})

test('geometry blockers delay publication without introducing another fallback', async ({ page }) => {
  await page.goto(
    '/browser-tests/fixtures/structural-loading.html?readyAfterMs=100&blockerAfterMs=900',
  )
  const region = page.locator('[data-structural-region]')
  const fallback = page.locator('[data-structural-fallback]')
  await expect(fallback).toBeVisible({ timeout: 2_000 })
  await expect(region).toHaveAttribute('data-structural-blockers', '1')
  await expect(fallback).toHaveCount(0, { timeout: 3_000 })
  await expect(region).toHaveAttribute('data-structural-blockers', '0')
  await expect(page.locator('[data-fixture-target]')).toHaveCount(1)
})

test('a switch while the update after paint still waits reveals the new identity once instead of looping', async ({ page }) => {
  // A pending region queues the update that mounts its target after a
  // painted frame as a transition. When a synchronous switch arrives while
  // that update still waits, React renders the switch without it; the region
  // must still settle, show the new identity and throw nothing (it once fell
  // into an endless loop of updates there, React #185).
  const errors: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text())
  })
  await page.goto('/browser-tests/fixtures/structural-loading.html?scenario=waiting-update')
  const region = page.locator('[data-structural-region]')
  await expect(region).toHaveAttribute('data-structural-state', 'pending')

  const frames = await page.evaluate(() => {
    const fixture = window.__structuralFixture!
    // The first frame schedules the second; the second queues the update
    // after paint. The switch follows in the same task, before React could
    // render that update.
    const ran = [fixture.frame(), fixture.frame()]
    fixture.show('fixture:second', 'ready')
    return ran
  })
  expect(frames.every((count) => count > 0)).toBe(true)

  await expect(page.locator('[data-fixture-error]')).toHaveCount(0)
  await expect(region).toHaveAttribute('data-structural-requested-identity', 'fixture:second')
  await expect(region).toHaveAttribute('data-structural-visible-identity', 'fixture:second')
  await expect(region).toHaveAttribute('data-structural-state', 'ready')
  await expect(page.locator('[data-structural-layer="visible"] [data-fixture-target="fixture:second"]')).toBeVisible()
  expect(errors).toEqual([])
})

test('reduced motion disables shimmer and the fallback exit animation', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/browser-tests/fixtures/structural-loading.html?readyAfterMs=900')
  const fallback = page.locator('[data-structural-fallback]')
  await expect(fallback).toBeVisible({ timeout: 2_000 })
  const animationNames = await fallback.locator('.animate-pulse').evaluateAll((elements) => (
    elements.map((element) => getComputedStyle(element).animationName)
  ))
  expect(animationNames.every((name) => name === '' || name === 'none')).toBe(true)
  await expect(fallback).toHaveCount(0, { timeout: 3_000 })
})
