import { expect, test, type Page } from '@playwright/test'
import axe from 'axe-core'

const fixture = '/browser-tests/fixtures/status-colors.html'
const presets = ['petrol', 'standard', 'slate', 'graphite', 'sage'] as const

type Theme = { contrast: 'high' | null; dark: boolean; name: string; preset: (typeof presets)[number] }

const themes: Theme[] = [
  ...presets.flatMap((preset) => [false, true].map((dark) => ({
    contrast: null, dark, name: `${preset}, ${dark ? 'dark' : 'light'}`, preset,
  }))),
  { contrast: 'high', dark: false, name: 'light with high contrast', preset: 'petrol' },
  { contrast: 'high', dark: true, name: 'dark with high contrast', preset: 'petrol' },
]

/** Opens the page in a theme and makes sure the page really shows it. */
async function open(page: Page, theme: Theme) {
  const query = new URLSearchParams({ theme: theme.dark ? 'dark' : 'light', themePreset: theme.preset })
  if (theme.contrast) query.set('contrastMode', theme.contrast)
  await page.goto(`${fixture}?${query}`)
  const root = page.locator('html')
  await expect(root).toHaveAttribute('data-theme-preset', theme.preset)
  await expect(root).toHaveClass(theme.dark ? /(^|\s)dark(\s|$)/ : /^(?!.*(^|\s)dark(\s|$))/)
  if (theme.contrast) await expect(root).toHaveAttribute('data-contrast-mode', theme.contrast)
  else await expect(root).not.toHaveAttribute('data-contrast-mode', 'high')
  await expect(page.locator('[data-status="destructive"] [data-status-role="fill"]')).toBeVisible()
}

test('every status colour is readable in each of its roles, in every theme', async ({ page }) => {
  const unreadable: string[] = []
  for (const theme of themes) {
    await open(page, theme)
    await page.addScriptTag({ content: axe.source })
    const found = await page.evaluate(async () => (
      await window.axe.run(document, { runOnly: { type: 'rule', values: ['color-contrast'] } })
    ).violations.flatMap((violation) => violation.nodes.map((node) => `${node.target.join(' ')}: ${node.failureSummary}`)))
    unreadable.push(...found.map((entry) => `${theme.name}: ${entry}`))
  }
  expect(unreadable).toEqual([])
})

test('the error colour has a pale surface of its own and its own text on the fill', async ({ page }) => {
  for (const theme of themes) {
    await open(page, theme)
    const colours = await page.evaluate(() => {
      const role = (name: string) => getComputedStyle(
        document.querySelector(`[data-status="destructive"] [data-status-role="${name}"]`)!,
      )
      const named = (value: string) => {
        const probe = document.body.appendChild(document.createElement('span'))
        probe.style.color = `var(${value})`
        const colour = getComputedStyle(probe).color
        probe.remove()
        return colour
      }
      return {
        fill: role('fill').backgroundColor,
        fillText: role('fill').color,
        onFill: named('--destructive-foreground'),
        pageText: getComputedStyle(document.body).color,
        subtle: named('--destructive-subtle'),
        surface: role('surface').backgroundColor,
      }
    })
    expect(colours.surface, theme.name).toBe(colours.subtle)
    expect(colours.surface, theme.name).not.toBe(colours.fill)
    expect(colours.fillText, theme.name).toBe(colours.onFill)
    expect(colours.fillText, theme.name).not.toBe(colours.pageText)
  }
})
