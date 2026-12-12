import { expect, test } from '@playwright/test'

const fixture = '/browser-tests/fixtures/icons.html'

test('every icon paints at the size its class names, and at 24 px without one', async ({ page }) => {
  await page.goto(fixture)
  await expect(page.locator('[data-icon-tile]').first()).toBeVisible()
  const tiles = await page.evaluate(() => (
    [...document.querySelectorAll<HTMLElement>('[data-icon-tile]')].map((tile) => {
      const measure = (size: string) => {
        const svg = tile.querySelector<SVGSVGElement>(`[data-icon-size="${size}"]`)!
        const box = svg.getBoundingClientRect()
        const drawn = svg.getBBox()
        return { drawn: drawn.width * drawn.height > 0, height: box.height, icon: svg.dataset.icon, width: box.width }
      }
      return {
        name: tile.dataset.iconTile,
        sizes: { md: measure('md'), sm: measure('sm'), unset: measure('unset'), xs: measure('xs') },
      }
    })
  ))
  expect(tiles.length).toBeGreaterThan(0)
  for (const { name, sizes } of tiles) {
    expect(sizes.xs, name).toEqual({ drawn: true, height: 12, icon: name, width: 12 })
    expect(sizes.sm, name).toEqual({ drawn: true, height: 14, icon: name, width: 14 })
    expect(sizes.md, name).toEqual({ drawn: true, height: 16, icon: name, width: 16 })
    expect(sizes.unset, name).toEqual({ drawn: true, height: 24, icon: name, width: 24 })
  }
})

test('the icon of a right-hand panel is the left-hand one flipped', async ({ page }) => {
  await page.goto(fixture)
  // Where the glyph's left edge lands on the screen: at the right of its box
  // once the icon is flipped, however the flip is made.
  const leftEdgeLandsRight = (name: string) => page
    .locator(`[data-icon-tile="${name}"] [data-icon-size="md"]`)
    .evaluate((svg: SVGSVGElement) => svg.querySelector('path')!.getScreenCTM()!.a < 0)
  expect(await leftEdgeLandsRight('PanelLeftClose')).toBe(false)
  expect(await leftEdgeLandsRight('PanelRightClose')).toBe(true)
})
