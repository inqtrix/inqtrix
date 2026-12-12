import { expect, test, type Locator, type Page } from '@playwright/test'

// The question: does a sheet glide in at the end of its place and push the
// content aside, which stays in use; does its edge set a width the browser
// keeps; does Escape close it after whatever lies on top, with the focus back
// on what opened it; and does it take the whole place where sheet and content
// do not fit side by side?

const fixture = '/browser-tests/fixtures/sheet.html'
const WIDTH_KEY = 'inqtrix.researchDesk.sheetWidth.fixture'

test.beforeEach(async ({ page }) => {
  page.on('pageerror', (error) => {
    throw error
  })
  await page.setViewportSize({ height: 800, width: 1280 })
})

async function open(page: Page, query = 'theme=light&themePreset=petrol') {
  await page.goto(`${fixture}?${query}`)
  await expect(thing(page, 'Briefing')).toBeVisible()
  await page.mouse.move(2, 2)
}

const sheet = (page: Page) => page.locator('[data-sheet]')
const slot = (page: Page) => page.locator('.inqtrix-sheet-slot')
const beside = (page: Page) => page.locator('[data-beside]')
const edge = (page: Page) => page.locator('[data-sheet-edge]')
const layout = (page: Page) => page.locator('[data-sheet-layout]')
const thing = (page: Page, name: string) => page.locator(`[data-thing="${name}"]`)
const storedWidth = (page: Page) => page.evaluate((key) => window.localStorage.getItem(key), WIDTH_KEY)

/** Waits until sheet and content stand: their motions have ended. */
async function settled(page: Page) {
  await page.evaluate(() => Promise.all(
    [...document.querySelectorAll('[data-sheet], .inqtrix-sheet-slot')]
      .flatMap((element) => element.getAnimations())
      .map((animation) => animation.finished),
  ))
}

async function openSheet(page: Page, name = 'Briefing') {
  await thing(page, name).click()
  await expect(sheet(page)).toBeVisible()
  await settled(page)
}

function box(locator: Locator) {
  return locator.evaluate((element) => {
    const rect = element.getBoundingClientRect()
    return { height: rect.height, left: rect.left, top: rect.top, width: rect.width }
  })
}

/** The computed colour of a theme value as a background. */
function ground(page: Page, name: string): Promise<string> {
  return page.evaluate((token) => {
    const probe = document.body.appendChild(document.createElement('span'))
    probe.style.backgroundColor = `var(${token})`
    const colour = getComputedStyle(probe).backgroundColor
    probe.remove()
    return colour
  }, name)
}

test('a sheet glides in at the end of its place and pushes the content aside, which stays in use', async ({ page }) => {
  await open(page)
  expect((await box(beside(page))).width).toBe(1280)
  await thing(page, 'Briefing').click()
  await expect(sheet(page)).toBeVisible()

  // On the way in, the content's edge and the sheet's edge travel together:
  // only the edge's line lies between them.
  const onTheWay = await page.evaluate(() => {
    const panel = document.querySelector('[data-sheet]')!
    const motions = [panel, document.querySelector('.inqtrix-sheet-slot')!].flatMap((element) => element.getAnimations())
    for (const motion of motions) {
      motion.pause()
      motion.currentTime = 40
    }
    const measured = {
      content: document.querySelector('[data-beside]')!.getBoundingClientRect().right,
      motions: motions.length,
      sheet: panel.getBoundingClientRect().left,
    }
    for (const motion of motions) motion.play()
    return measured
  })
  expect(onTheWay.motions).toBe(2)
  expect(onTheWay.sheet).toBeGreaterThan(810)
  expect(onTheWay.sheet).toBeLessThan(1270)
  expect(Math.abs(onTheWay.sheet - onTheWay.content - 1)).toBeLessThan(0.5)

  await settled(page)
  expect(await box(sheet(page))).toEqual({ height: 800, left: 800, top: 0, width: 480 })
  expect(await box(edge(page))).toMatchObject({ left: 799, width: 1 })
  expect((await box(beside(page))).width).toBe(799)

  // It lies in the page's plane: the page's ground, no shadow, a head as
  // high as a page's first row and a foot that ends the place.
  const look = await sheet(page).evaluate((element) => {
    const style = getComputedStyle(element)
    const title = getComputedStyle(element.querySelector('h2')!)
    return {
      footEnds: element.querySelector('footer')!.getBoundingClientRect().bottom,
      ground: style.backgroundColor,
      head: element.querySelector('header')!.getBoundingClientRect().height,
      shadow: style.boxShadow,
      title: `${Number.parseFloat(title.fontSize)}/${title.fontWeight}`,
    }
  })
  expect(look).toEqual({
    footEnds: 800,
    ground: await ground(page, '--background'),
    head: 40,
    shadow: 'none',
    title: '16/600',
  })

  // A named part of the page that took the focus, not a dialog: the content
  // beside it stays within reach.
  await expect(page.getByRole('complementary', { name: 'Briefing' })).toBeVisible()
  await expect(sheet(page)).toBeFocused()
  await expect(sheet(page)).not.toHaveAttribute('aria-modal')
  await expect(page.locator('#root')).not.toHaveAttribute('inert')
  const search = page.getByRole('textbox', { name: 'Search the things' })
  await search.fill('gloss')
  await expect(search).toHaveValue('gloss')
  await expect(sheet(page)).toHaveAttribute('data-state', 'open')
})

test('another thing opened in the open sheet changes what it shows and takes the focus, which returns to that thing', async ({ page }) => {
  await open(page)
  await openSheet(page)
  await expect(thing(page, 'Briefing')).toHaveAttribute('aria-pressed', 'true')
  await page.getByRole('textbox', { name: 'A field in the sheet' }).click()

  await thing(page, 'Glossary').click()
  await expect(page.getByRole('complementary', { name: 'Glossary' })).toBeVisible()
  await expect(page.getByRole('textbox', { name: 'A field in the sheet' })).toHaveValue('Glossary')
  await expect(sheet(page)).toBeFocused()
  // The sheet stays where it stands: it does not glide in a second time.
  expect(await box(sheet(page))).toMatchObject({ left: 800, width: 480 })

  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(thing(page, 'Glossary')).toBeFocused()
  expect((await box(beside(page))).width).toBe(1280)

  // Opened by something that never had the focus, the sheet returns it to
  // nothing: not to what opened an earlier sheet.
  await page.evaluate(() => {
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
    document.querySelector<HTMLElement>('[data-thing="Briefing"]')!.click()
  })
  await expect(sheet(page)).toBeFocused()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect.poll(() => page.evaluate(() => document.activeElement === document.body)).toBe(true)
})

test('Escape closes what lies on top, a menu, then a dialog, then the sheet, from within it and from beside it', async ({ page }) => {
  await open(page)
  await thing(page, 'Briefing').focus()
  await page.keyboard.press('Enter')
  await expect(sheet(page)).toBeFocused()
  // The way back is no stop here: it shows only where the sheet takes the
  // whole place.
  await page.keyboard.press('Tab')
  await expect(page.locator('[data-sheet-menu]')).toBeFocused()

  await page.keyboard.press('Enter')
  await expect(page.locator('[data-sheet-menu-content]')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-sheet-menu-content]')).toHaveCount(0)
  await expect(sheet(page)).toHaveAttribute('data-state', 'open')

  await page.locator('[data-sheet-ask]').click()
  const question = page.getByRole('dialog', { name: 'A question' })
  await expect(question).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(question).toHaveCount(0)
  await expect(sheet(page)).toHaveAttribute('data-state', 'open')
  await expect(page.locator('[data-sheet-ask]')).toBeFocused()

  // Pressed while the focus is nowhere, the key closes the dialog on top
  // and not the sheet below it; without a dialog it closes the sheet.
  const pressNowhere = () => page.evaluate(() => {
    if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
    document.body.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, key: 'Escape' }))
  })
  await page.locator('[data-sheet-ask]').click()
  await expect(question).toBeVisible()
  await pressNowhere()
  await expect(question).toHaveCount(0)
  await expect(sheet(page)).toHaveAttribute('data-state', 'open')
  await pressNowhere()
  await expect(sheet(page)).toHaveCount(0)
  await expect(thing(page, 'Briefing')).toBeFocused()

  await openSheet(page)
  await page.getByRole('textbox', { name: 'A field in the sheet' }).click()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(thing(page, 'Briefing')).toBeFocused()

  // From beside it: the key closes the sheet, and the focus stays where the
  // person is working.
  await openSheet(page)
  const search = page.getByRole('textbox', { name: 'Search the things' })
  await search.click()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(search).toBeFocused()

  // The cross closes it as well and names the key.
  await openSheet(page)
  const cross = page.getByRole('button', { name: 'Close the sheet' })
  await cross.hover()
  await expect(page.getByRole('tooltip')).toContainText('Esc')
  await cross.click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(thing(page, 'Briefing')).toBeFocused()
})

test('the edge sets the width, the browser keeps it, and the content keeps its share', async ({ page }) => {
  await open(page)
  await openSheet(page)
  await expect(edge(page)).toHaveAttribute('role', 'separator')
  await expect(edge(page)).toHaveAccessibleName('Resize the sheet')
  expect(await storedWidth(page)).toBeNull()

  // Pulled 100 px towards the content, the sheet is 100 px wider.
  await page.mouse.move(799.5, 400)
  await page.mouse.down()
  await page.mouse.move(699.5, 400, { steps: 4 })
  await expect(layout(page)).toHaveAttribute('data-resizing', '')
  await expect(edge(page)).toHaveAttribute('data-separator', 'drag')
  await page.mouse.up()
  await expect(layout(page)).not.toHaveAttribute('data-resizing')
  expect(await box(sheet(page))).toMatchObject({ left: 700, width: 580 })
  expect((await box(beside(page))).width).toBe(699)
  await expect.poll(() => storedWidth(page)).toBe('36.25')

  // The browser keeps the width for every sheet of this kind.
  await open(page)
  await openSheet(page, 'Glossary')
  expect((await box(sheet(page))).width).toBe(580)

  // The keyboard moves the edge by one rem; Home and End reach the limits.
  await edge(page).focus()
  await page.keyboard.press('ArrowLeft')
  expect((await box(sheet(page))).width).toBe(596)
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('ArrowRight')
  expect((await box(sheet(page))).width).toBe(564)
  await page.keyboard.press('Home')
  expect((await box(sheet(page))).width).toBe(360)
  await page.keyboard.press('End')
  expect((await box(sheet(page))).width).toBe(720)
  await expect(edge(page)).toHaveAttribute('aria-valuenow', '45')

  // The pointer cannot pull it past the limits either.
  await page.mouse.move(559.5, 400)
  await page.mouse.down()
  await page.mouse.move(1270, 400, { steps: 4 })
  await page.mouse.up()
  expect((await box(sheet(page))).width).toBe(360)

  // A double click returns to the width the sheet came with.
  await edge(page).dblclick()
  expect((await box(sheet(page))).width).toBe(480)
  await expect.poll(() => storedWidth(page)).toBeNull()

  // In a narrower place the content keeps 20rem, the edge's line included.
  await page.setViewportSize({ height: 800, width: 900 })
  await edge(page).focus()
  await page.keyboard.press('End')
  expect((await box(sheet(page))).width).toBe(580)
  expect((await box(beside(page))).width + 1).toBe(320)
  await expect.poll(() => storedWidth(page)).toBe('36.25')
})

test('where sheet and content do not fit side by side the sheet takes the whole place and shows the way back', async ({ page }) => {
  await page.setViewportSize({ height: 700, width: 375 })
  await open(page)
  await expect(layout(page)).toHaveAttribute('data-fill', '')
  await openSheet(page)
  expect(await box(sheet(page))).toEqual({ height: 700, left: 0, top: 0, width: 375 })
  await expect(edge(page)).toBeHidden()
  await expect(slot(page)).toBeHidden()
  await expect(page.getByRole('button', { name: 'Close the sheet' })).toBeHidden()
  // Covered, the content is out of reach.
  await expect(beside(page)).toBeHidden()
  await expect(sheet(page)).toBeFocused()
  await page.keyboard.press('Tab')
  const back = page.getByRole('button', { name: 'Back to the things' })
  await expect(back).toBeFocused()
  expect((await box(back)).left).toBe(8)

  await back.click()
  await expect(sheet(page)).toHaveCount(0)
  await expect(beside(page)).toBeVisible()
  await expect(thing(page, 'Briefing')).toBeFocused()

  // The place decides, not the screen: below 680 px (the narrowest sheet
  // and the content's share) the sheet fills it, from there on it stands
  // beside the content.
  await page.setViewportSize({ height: 700, width: 679 })
  await expect(layout(page)).toHaveAttribute('data-fill', '')
  await page.setViewportSize({ height: 700, width: 680 })
  await expect(layout(page)).not.toHaveAttribute('data-fill')
  await openSheet(page)
  expect(await box(sheet(page))).toMatchObject({ left: 320, width: 360 })
  await expect(page.getByRole('button', { name: 'Back to the things' })).toBeHidden()
  await expect(page.getByRole('button', { name: 'Close the sheet' })).toBeVisible()
})

test('a closing sheet keeps what it showed and is out of reach until it has moved out; with less motion it only fades', async ({ page }) => {
  await open(page)
  const motion = () => page.evaluate(() => {
    const panel = getComputedStyle(document.querySelector('[data-sheet]')!)
    const room = getComputedStyle(document.querySelector('.inqtrix-sheet-slot')!)
    return { room: room.animationName, sheet: `${panel.animationName} ${panel.animationDuration}` }
  })
  /** Notes how the sheet stands the moment it closes. */
  const watchItLeave = () => page.evaluate(() => {
    const panel = document.querySelector('[data-sheet]')!
    const record = window as unknown as { gone?: number; leaving?: unknown }
    record.leaving = undefined
    record.gone = undefined
    let closedAt = 0
    new MutationObserver((_, observer) => {
      observer.disconnect()
      closedAt = performance.now()
      record.leaving = {
        inert: panel.hasAttribute('inert'),
        motion: getComputedStyle(panel).animationName,
        state: panel.getAttribute('data-state'),
        title: panel.querySelector('h2')?.textContent,
      }
    }).observe(panel, { attributeFilter: ['data-state'], attributes: true })
    new MutationObserver((_, observer) => {
      if (panel.isConnected) return
      observer.disconnect()
      record.gone = performance.now() - closedAt
    }).observe(panel.parentElement!, { childList: true })
  })
  const leaving = () => page.evaluate(() => (window as unknown as { leaving?: unknown }).leaving)
  const goneAfter = () => page.evaluate(() => (window as unknown as { gone?: number }).gone)

  await thing(page, 'Briefing').click()
  await expect(sheet(page)).toBeVisible()
  expect(await motion()).toEqual({ room: 'inqtrix-sheet-room', sheet: 'inqtrix-sheet-enter 0.26s' })
  await settled(page)
  await watchItLeave()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  await expect(slot(page)).toHaveCount(0)
  await expect(edge(page)).toHaveCount(0)
  expect(await leaving()).toEqual({ inert: true, motion: 'inqtrix-sheet-leave', state: 'closed', title: 'Briefing' })
  // It leaves the page with the end of its motion (260 ms), not by the net
  // under a motion that never ends (1 s).
  expect(await goneAfter()).toBeLessThan(800)

  await page.emulateMedia({ reducedMotion: 'reduce' })
  await thing(page, 'Briefing').click()
  await expect(sheet(page)).toBeVisible()
  expect(await motion()).toEqual({ room: 'none', sheet: 'inqtrix-sheet-fade 0.15s' })
  await watchItLeave()
  await page.keyboard.press('Escape')
  await expect(sheet(page)).toHaveCount(0)
  expect(await leaving()).toMatchObject({ motion: 'inqtrix-sheet-fade-back', title: 'Briefing' })
  await expect(thing(page, 'Briefing')).toBeFocused()

  // In the dark it lies on the page's ground as well.
  await open(page, 'theme=dark&themePreset=petrol')
  await openSheet(page)
  expect(await sheet(page).evaluate((element) => getComputedStyle(element).backgroundColor))
    .toBe(await ground(page, '--background'))
})
