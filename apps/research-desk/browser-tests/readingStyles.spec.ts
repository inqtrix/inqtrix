import { expect, test, type Locator, type Page } from '@playwright/test'

const FIXTURE = '/browser-tests/fixtures/reading-styles.html'

/**
 * The app has two reading styles, the conversation's and the document's.
 * The renderer sets a text in either; the editor draws its own scaffold of
 * the same text and has rules of its own for it. These tests hold the two
 * together: one text, shown and edited, is set the same, kind by kind.
 */

/** How an element is set, as far as a reader can see it. Left out is what
 * editing needs and reading does not: how white space is kept. */
const SET = [
  'fontSize', 'lineHeight', 'fontWeight', 'fontStyle', 'fontFamily', 'color', 'letterSpacing', 'textAlign',
  'marginTop', 'marginBottom', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft',
  'borderLeftWidth', 'borderTopWidth', 'borderRightWidth', 'borderBottomWidth', 'borderRadius',
  'listStyleType', 'textDecorationLine', 'textTransform', 'textUnderlineOffset', 'verticalAlign',
] as const

/** Of a code block only what sets its text: the block's frame is the
 * editor's own (no bar above it; the copy button appears on hover). */
const CODE_BLOCK_SET = ['fontSize', 'lineHeight', 'paddingTop', 'paddingRight', 'paddingBottom', 'paddingLeft'] as const

const KINDS: Record<string, { only?: readonly string[]; selector: string }> = {
  'paragraph': { selector: 'p' },
  'heading 1': { selector: 'h1' },
  'heading 2': { selector: 'h2' },
  'heading 3': { selector: 'h3' },
  'heading 4': { selector: 'h4' },
  'list item': { selector: 'li' },
  'quote': { selector: 'blockquote' },
  'link': { selector: 'a[href]' },
  'bold': { selector: 'strong' },
  'italic': { selector: 'em' },
  'inline code': { selector: ':not(pre) > code' },
  'code block': { only: CODE_BLOCK_SET, selector: 'pre' },
  'code of a block': { only: ['fontSize', 'lineHeight', 'fontFamily'], selector: 'pre code' },
  'table': { selector: 'table' },
  'header cell': { selector: 'th' },
  'cell': { selector: 'td' },
}

type Item = { text: string; values: Record<string, string> }

/** Every element of each kind with how it is set, the room above it where
 * it is a block of its own, and its height where it is a line of text. */
async function measure(page: Page, surface: string): Promise<Record<string, Item[]>> {
  await page.goto(`${FIXTURE}?surface=${surface}`)
  const root = surface.startsWith('renderer') ? '[data-markdown-variant]' : '.editor-prose'
  await expect(page.locator(`${root} h4`)).toBeVisible()
  await expect(page.locator(`${root} pre code`)).toBeVisible()
  await page.evaluate(() => document.fonts.ready)
  return page.evaluate(({ kinds, properties, root: rootSelector }) => {
    const base = document.querySelector(rootSelector)
    if (!base) throw new Error(`No text under ${rootSelector}`)
    const blocks = [...base.querySelectorAll('p, h1, h2, h3, h4, ul, ol, blockquote, pre, table')]
      .filter((block) => !block.parentElement?.closest('li, blockquote, td, th, table, pre'))
    const items: Record<string, { text: string; values: Record<string, string> }[]> = {}
    for (const [name, kind] of Object.entries(kinds)) {
      items[name] = []
      for (const element of base.querySelectorAll(kind.selector)) {
        if (!(element instanceof HTMLElement)) continue
        const style = getComputedStyle(element)
        const values: Record<string, string> = {}
        for (const property of kind.only ?? properties) {
          const value = style.getPropertyValue(property.replace(/[A-Z]/g, (letter) => `-${letter.toLowerCase()}`))
          values[property] = property === 'fontFamily' ? value.split(',')[0].trim() : value
        }
        const at = blocks.indexOf(element)
        // The bar of the renderer's code block stands above its text, so the
        // room above that text is not the room above the block.
        if (at > 0 && name !== 'code block') {
          const room = element.getBoundingClientRect().top - blocks[at - 1].getBoundingClientRect().bottom
          values.roomAbove = `${Math.round(room * 10) / 10}px`
        }
        if (name === 'paragraph' || name.startsWith('heading')) {
          values.height = `${Math.round(element.getBoundingClientRect().height * 10) / 10}px`
        }
        // Found again by its first letters and digits, in either scaffold.
        items[name].push({ text: (element.textContent ?? '').replace(/[^\p{L}\p{N}]+/gu, '').slice(0, 28), values })
      }
    }
    return items
  }, { kinds: KINDS, properties: [...SET], root })
}

/** What the editor sets differently from the renderer, one line per kind
 * and property; and each kind the editor does not show at all. */
function differences(shown: Record<string, Item[]>, edited: Record<string, Item[]>): string[] {
  const found: string[] = []
  for (const name of Object.keys(KINDS)) {
    const candidates = [...edited[name]]
    if (shown[name].length === 0) found.push(`${name}: the text shows none`)
    for (const item of shown[name]) {
      const at = candidates.findIndex((other) => other.text === item.text)
      if (at < 0) {
        found.push(`${name} “${item.text}”: not in the editor`)
        continue
      }
      const [other] = candidates.splice(at, 1)
      for (const [property, value] of Object.entries(item.values)) {
        if (other.values[property] !== value) found.push(`${name} “${item.text}”: ${property} is ${other.values[property]} in the editor, ${value} in the text shown`)
      }
    }
  }
  return found
}

for (const [style, shown, edited] of [
  ['document', 'renderer-report', 'editor'],
  ['conversation', 'renderer-chat', 'editor-embedded'],
] as const) {
  test(`the editor sets a text as the renderer does in the ${style} style`, async ({ page }) => {
    await page.setViewportSize({ height: 900, width: 1440 })
    const text = await measure(page, shown)
    const editor = await measure(page, edited)
    expect(differences(text, editor)).toEqual([])
  })
}

test('the conversation uses the compact paragraph and list rhythm in both readers', async ({ page }) => {
  for (const surface of ['renderer-chat', 'editor-embedded']) {
    await page.goto(`${FIXTURE}?surface=${surface}`)
    const body = page.locator('.chat-markdown')
    await expect(body.locator('p').first()).toBeVisible()
    expect.soft(await body.locator('p').first().evaluate((el) => getComputedStyle(el).marginBottom)).toBe('8px')
    // Compare the line-height ratio. WebKit serialises a 20.3px line
    // as 20.299999px at this font size.
    const ratio = await body.locator('li').first().evaluate((el) => {
      const style = getComputedStyle(el)
      return Number.parseFloat(style.lineHeight) / Number.parseFloat(style.fontSize)
    })
    expect.soft(ratio.toFixed(5)).toBe('1.45000')
  }
})

test('the two styles are two: they set the same text differently', async ({ page }) => {
  // Without this the comparisons above could hold for one style used twice.
  await page.setViewportSize({ height: 900, width: 1440 })
  const conversation = await measure(page, 'renderer-chat')
  const document = await measure(page, 'renderer-report')
  const first = (items: Record<string, Item[]>, kind: string) => items[kind][0].values
  expect(first(conversation, 'paragraph').lineHeight).not.toBe(first(document, 'paragraph').lineHeight)
  expect(first(conversation, 'heading 1').fontSize).not.toBe(first(document, 'heading 1').fontSize)
  expect(first(conversation, 'cell').fontSize).not.toBe(first(document, 'cell').fontSize)
  const editorConversation = await measure(page, 'editor-embedded')
  const editorDocument = await measure(page, 'editor')
  expect(first(editorConversation, 'heading 1').fontSize).toBe(first(conversation, 'heading 1').fontSize)
  expect(first(editorDocument, 'heading 1').fontSize).toBe(first(document, 'heading 1').fontSize)
})

test('a heading is as high with the cursor in it as without', async ({ page }) => {
  // The block with the cursor shows its Markdown sign in front of the text;
  // the sign takes no room of its own in the line.
  await page.setViewportSize({ height: 900, width: 1440 })
  await page.goto(`${FIXTURE}?surface=editor`)
  const surface = page.locator('.editor-prose')
  for (const tag of ['h2', 'h3'] as const) {
    const heading = surface.locator(tag)
    await expect(heading).toBeVisible()
    const height = () => heading.evaluate((element) => element.getBoundingClientRect().height)
    await expect(heading.locator('.editor-syntax-marker')).toHaveCount(0)
    const before = await height()
    await heading.click()
    await expect(heading.locator('.editor-syntax-marker')).toHaveCount(1)
    expect(await height()).toBe(before)
  }
})

test('a block the review changed carries the straight mark of the design, light and dark', async ({ page }) => {
  // A straight bar of 2 px in the brand at the block's start, on the
  // straight part of its edge: it leaves the rounding free at both ends and
  // never bends into the corners. Lines 3, 12 and 32 of the text are a
  // paragraph, an item of a list and a row of a table.
  await page.setViewportSize({ height: 900, width: 1440 })
  for (const theme of ['light', 'dark'] as const) {
    await page.goto(`${FIXTURE}?surface=renderer-chat&changed=3,12,32&theme=${theme}`)
    await expect(page.locator('[data-review-changed]')).toHaveCount(3)
    for (const tag of ['p', 'li'] as const) {
      const look = await page.locator(`${tag}[data-review-changed]`).evaluate((element) => {
        const style = getComputedStyle(element)
        return {
          border: style.borderLeftWidth,
          image: style.backgroundImage,
          padding: parseFloat(style.paddingLeft),
          position: style.backgroundPosition.split(',')[0].trim(),
          radius: parseFloat(style.borderTopLeftRadius),
          repeat: style.backgroundRepeat.split(',')[0].trim(),
          size: style.backgroundSize.split(',')[0].trim(),
        }
      })
      expect(look.border, `${tag} in ${theme}`).toBe('0px')
      expect(look.image, `${tag} in ${theme}`).toMatch(/^linear-gradient\(/)
      expect(look.repeat, `${tag} in ${theme}`).toBe('no-repeat')
      expect(look.position, `${tag} in ${theme}`).toBe('0% 50%')
      expect(look.radius, `${tag} in ${theme}`).toBeGreaterThan(0)
      const inset = look.size.match(/^2px calc\((?:100% - ([\d.]+)px|-([\d.]+)px \+ 100%)\)$/)
      expect(inset, `${tag} in ${theme}: ${look.size}`).not.toBeNull()
      expect(Number(inset?.[1] ?? inset?.[2]), `${tag} in ${theme}`).toBe(2 * look.radius)
      // The text keeps its distance from the bar.
      expect(look.padding, `${tag} in ${theme}`).toBeGreaterThanOrEqual(6)
    }
    // The cells of a row have no rounding: the bar stands in the first cell,
    // the whole height of the row.
    const cell = page.locator('tr[data-review-changed] > :first-child')
    expect(await cell.evaluate((element) => getComputedStyle(element).boxShadow)).toMatch(/inset/)
    await page.locator('[data-reading-text]').screenshot({ path: test.info().outputPath(`review-mark-${theme}.png`) })
  }
})

test('a table wider than its column says at the edge where it goes on, and a table that fits says nothing', async ({ page }) => {
  await page.setViewportSize({ height: 900, width: 1440 })
  const shade = (table: Locator, edge: 'start' | 'end') => table.locator(`.inqtrix-scroll-more[data-edge="${edge}"]`)
  for (const theme of ['light', 'dark'] as const) {
    for (const style of ['chat', 'report'] as const) {
      const at = `${style} in ${theme}`
      await page.goto(`${FIXTURE}?surface=wide-${style}&theme=${theme}`)
      const wide = page.locator('.inqtrix-markdown-table').nth(0)
      const narrow = page.locator('.inqtrix-markdown-table').nth(1)
      const region = wide.getByRole('region')
      expect(await region.evaluate((element) => element.scrollWidth - element.clientWidth), at).toBeGreaterThan(40)
      // Before it is scrolled it goes on at its end only, and the shade shows.
      await expect(shade(wide, 'end'), at).toHaveAttribute('data-shown', '')
      await expect(shade(wide, 'start'), at).not.toHaveAttribute('data-shown')
      await expect.poll(() => shade(wide, 'end').evaluate((element) => getComputedStyle(element).opacity), { message: at }).toBe('1')
      // A table that fits says nothing.
      await expect(shade(narrow, 'start'), at).not.toHaveAttribute('data-shown')
      await expect(shade(narrow, 'end'), at).not.toHaveAttribute('data-shown')
      await expect.poll(() => shade(narrow, 'end').evaluate((element) => getComputedStyle(element).opacity), { message: at }).toBe('0')
      // The shade takes no click, and a saved picture of the table holds none.
      expect(await shade(wide, 'end').evaluate((element) => getComputedStyle(element).pointerEvents), at).toBe('none')
      await expect(region.locator('.inqtrix-scroll-more'), at).toHaveCount(0)
      // The scrollbar is not hidden. Playwright's Firefox hides every
      // scrollbar itself (it reports "none" where only the page's "thin"
      // applies), so this is read where the browser reports the page's value.
      if (test.info().project.name !== 'firefox') {
        expect(await region.evaluate((element) => getComputedStyle(element).getPropertyValue('scrollbar-width')), at).not.toBe('none')
      }
      await wide.screenshot({ path: test.info().outputPath(`wide-${style}-${theme}-start.png`) })
      // In the middle it goes on at both edges; at its end at its start only.
      await region.evaluate((element) => element.scrollTo({ left: 24 }))
      await expect(shade(wide, 'start'), at).toHaveAttribute('data-shown', '')
      await expect(shade(wide, 'end'), at).toHaveAttribute('data-shown', '')
      await region.evaluate((element) => element.scrollTo({ left: element.scrollWidth }))
      await expect(shade(wide, 'end'), at).not.toHaveAttribute('data-shown')
      await expect(shade(wide, 'start'), at).toHaveAttribute('data-shown', '')
      await wide.screenshot({ path: test.info().outputPath(`wide-${style}-${theme}-end.png`) })
      // The keyboard scrolls it as well: the table takes the focus.
      await region.evaluate((element) => element.scrollTo({ left: 0 }))
      await expect(shade(wide, 'start'), at).not.toHaveAttribute('data-shown')
      await region.focus()
      await page.keyboard.press('ArrowRight')
      await expect.poll(() => region.evaluate((element) => element.scrollLeft), { message: at }).toBeGreaterThan(0)
      await expect(shade(wide, 'start'), at).toHaveAttribute('data-shown', '')
    }
  }
})

test('a report of a research shows in both styles, side by side, with the same parts', async ({ page }) => {
  // The page for choosing the style a report uses: the same report in the
  // conversation's style and in the document's, each whole.
  await page.setViewportSize({ height: 900, width: 1440 })
  await page.goto(`${FIXTURE}?surface=report-both`)
  const parts = (style: string) => page.locator(`[data-reading-style="${style}"]`).evaluate((element) => ({
    headings: element.querySelectorAll('h2, h3').length,
    links: element.querySelectorAll('a[href]').length,
    tables: element.querySelectorAll('table').length,
  }))
  const conversation = await parts('conversation')
  const document = await parts('document')
  expect(conversation.headings).toBeGreaterThan(5)
  expect(conversation.tables).toBeGreaterThan(1)
  expect(conversation.links).toBeGreaterThan(10)
  expect(document).toEqual(conversation)
  // The report begins with its first heading: its head of data is not shown.
  await expect(page.locator('[data-reading-style="document"] h2').first()).toHaveText('Executive Summary')
  await expect(page.locator('[data-reading-surface="report-both"]')).not.toContainText('agent_overrides')
})

test('a heading of the document style sits in a line that holds it, with little room of its own', async ({ page }) => {
  // The room around a heading is its margin; the line it sits in adds at
  // most 4 px above and below its letters, in the renderer and the editor.
  await page.setViewportSize({ height: 900, width: 1440 })
  for (const surface of ['renderer-report', 'editor'] as const) {
    await page.goto(`${FIXTURE}?surface=${surface}`)
    const text = page.locator('[data-reading-text]')
    for (const tag of ['h1', 'h2', 'h3', 'h4'] as const) {
      const heading = text.locator(tag).first()
      await expect(heading, `${tag} in ${surface}`).toBeVisible()
      const room = await heading.evaluate((element) => {
        const style = getComputedStyle(element)
        return (parseFloat(style.lineHeight) - parseFloat(style.fontSize)) / 2
      })
      expect(room, `${tag} in ${surface}`).toBeLessThanOrEqual(5)
    }
  }
})
