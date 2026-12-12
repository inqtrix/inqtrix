import { expect, test, type Page } from '@playwright/test'

const fixture = '/browser-tests/fixtures/building-blocks.html'
const presets = ['petrol', 'standard', 'slate', 'graphite', 'sage'] as const

async function open(page: Page, query = 'theme=light&themePreset=petrol') {
  await page.goto(`${fixture}?${query}`)
  await expect(page.locator('[data-block="button"]').first()).toBeVisible()
  await page.mouse.move(2, 2)
}

/** The computed colour of a theme value, as the browser writes it for a
 * property (an engine may write the same colour differently as a fill). */
function named(page: Page, name: string, property: 'backgroundColor' | 'color' = 'color'): Promise<string> {
  return page.evaluate(([token, cssProperty]) => {
    const probe = document.body.appendChild(document.createElement('span'))
    probe.style[cssProperty] = `var(${token})`
    const colour = getComputedStyle(probe)[cssProperty]
    probe.remove()
    return colour
  }, [name, property] as const)
}

test('a control has one of the three heights of the compact density', async ({ page }) => {
  await open(page)
  const heights = await page.evaluate(() => {
    const box = (selector: string) => {
      const rect = document.querySelector(selector)!.getBoundingClientRect()
      return { height: rect.height, width: rect.width }
    }
    const button = (size: string, variant: string) => box(`[data-block="button"][data-size="${size}"][data-variant="${variant}"]`)
    return {
      buttons: ['default', 'outline', 'ghost', 'destructive'].map((variant) => [
        button('sm', variant).height, button('default', variant).height, button('lg', variant).height,
      ]),
      iconButton: button('icon', 'ghost'),
      input: box('[data-block="input"]').height,
      segmented: box('[data-block="segmented"]').height,
      selects: ['default', 'toolbar', 'table'].map((density) => box(`[data-block="select"][data-density="${density}"]`).height),
      tabs: box('[data-block="tabs"]').height,
    }
  })
  expect(heights.buttons).toEqual([[26, 30, 34], [26, 30, 34], [26, 30, 34], [26, 30, 34]])
  expect(heights.iconButton).toEqual({ height: 26, width: 26 })
  expect(heights.input).toBe(30)
  expect(heights.selects).toEqual([30, 26, 26])
  expect(heights.tabs).toBe(30)
  expect(heights.segmented).toBe(26)
})

test('a control is flat at rest, and only what floats or slides casts a shadow', async ({ page }) => {
  await open(page)
  const shadows = await page.evaluate(() => {
    const shadow = (element: Element) => getComputedStyle(element).boxShadow
    const all = (selector: string) => [...document.querySelectorAll(selector)].map(shadow)
    return {
      chosenTab: shadow(document.querySelector('[data-block="tab"][data-state="active"]')!),
      controls: all('[data-block="button"], [data-block="input"], [data-block="textarea"], [data-block="select"], [data-block="switch"]'),
      restingTab: shadow(document.querySelector('[data-block="tab"][data-state="inactive"]')!),
    }
  })
  expect(shadows.controls.length).toBeGreaterThan(20)
  expect([...new Set(shadows.controls)]).toEqual(['none'])
  expect(shadows.restingTab).toBe('none')
  expect(shadows.chosenTab).not.toBe('none')
})

test('weight names a title and marks a name, and nothing is set in capitals', async ({ page }) => {
  await open(page)
  const roles = await page.evaluate(() => Object.fromEntries(
    [...document.querySelectorAll<HTMLElement>('[data-role]')].map((element) => {
      const style = getComputedStyle(element)
      return [element.dataset.role, `${Number.parseFloat(style.fontSize)}/${style.fontWeight}/${style.textTransform}`]
    }),
  ))
  expect(roles).toEqual({
    't-body': '14/400/none',
    't-caption': '11/500/none',
    't-card': '14/600/none',
    't-display': '24/600/none',
    't-hint': '10/400/none',
    't-label': '12/500/none',
    't-list': '13/500/none',
    't-list-regular': '13/400/none',
    't-meta': '12/400/none',
    't-meta-sm': '11/400/none',
    't-section': '14/600/none',
    't-title': '16/600/none',
  })
  const labels = await page.evaluate(() => ['sm', 'default', 'lg'].map((size) => {
    const style = getComputedStyle(document.querySelector(`[data-block="button"][data-size="${size}"][data-variant="outline"]`)!)
    return `${Number.parseFloat(style.fontSize)}/${style.fontWeight}`
  }))
  expect(labels).toEqual(['12/500', '13/500', '13/500'])
})

test('the main action carries the brand colour, a second action a hairline, a quiet one nothing', async ({ page }) => {
  await open(page)
  const tokens = {
    border: await named(page, '--border'),
    brand: await named(page, '--brand'),
    card: await named(page, '--card'),
    foreground: await named(page, '--foreground'),
    muted: await named(page, '--muted-foreground'),
    onBrand: await named(page, '--brand-foreground'),
  }
  const look = (variant: string) => page
    .locator(`[data-block="button"][data-size="default"][data-variant="${variant}"]`)
    .evaluate((button) => {
      const style = getComputedStyle(button)
      return {
        border: Number.parseFloat(style.borderTopWidth) > 0 ? style.borderTopColor : 'none',
        fill: style.backgroundColor,
        icon: button.querySelector('svg') ? getComputedStyle(button.querySelector('svg')!).color : null,
        text: style.color,
      }
    })
  expect(await look('default')).toEqual({ border: 'none', fill: tokens.brand, icon: tokens.onBrand, text: tokens.onBrand })
  expect(await look('outline')).toEqual({ border: tokens.border, fill: tokens.card, icon: tokens.foreground, text: tokens.foreground })
  const transparent = await page.evaluate(() => {
    const probe = document.body.appendChild(document.createElement('span'))
    const colour = getComputedStyle(probe).backgroundColor
    probe.remove()
    return colour
  })
  expect(await look('ghost')).toEqual({ border: 'none', fill: transparent, icon: null, text: tokens.muted })

  const quiet = page.locator('[data-block="button"][data-size="icon"][data-variant="ghost"]')
  const resting = await quiet.evaluate((button) => getComputedStyle(button.querySelector('svg')!).color)
  expect(resting).toBe(tokens.muted)
  await quiet.hover()
  await expect.poll(() => quiet.evaluate((button) => getComputedStyle(button.querySelector('svg')!).color)).toBe(tokens.foreground)
  // The fill fades in like the icon's colour; while it does, a browser may
  // name the colour in another notation.
  const veil = await named(page, '--accent', 'backgroundColor')
  await expect.poll(() => quiet.evaluate((button) => getComputedStyle(button).backgroundColor)).toBe(veil)
})

test('the chosen row shows as a veil of the text colour on every ground, in every preset', async ({ page }) => {
  for (const preset of presets) {
    for (const theme of ['light', 'dark'] as const) {
      await open(page, `theme=${theme}&themePreset=${preset}`)
      await expect(page.locator('html')).toHaveAttribute('data-theme-preset', preset)
      const rows = await page.evaluate(() => {
        const probe = document.body.appendChild(document.createElement('span'))
        probe.style.backgroundColor = 'var(--accent)'
        const accent = getComputedStyle(probe).backgroundColor
        probe.style.backgroundColor = 'color-mix(in oklab, var(--foreground) 50%, transparent)'
        const halfInk = getComputedStyle(probe).backgroundColor
        probe.remove()
        const colour = (ground: string, row: string) => getComputedStyle(
          document.querySelector(`[data-ground="${ground}"] [data-row="${row}"]`)!,
        ).backgroundColor
        return {
          accent,
          chosen: ['page', 'sidebar', 'card'].map((ground) => colour(ground, 'chosen')),
          halfInk,
          resting: ['page', 'sidebar', 'card'].map((ground) => colour(ground, 'resting')),
          weight: getComputedStyle(document.querySelector('[data-ground="page"] [data-row="chosen"]')!).fontWeight,
        }
      })
      const name = `${preset}, ${theme}`
      expect(rows.chosen, name).toEqual([rows.accent, rows.accent, rows.accent])
      expect(rows.resting.every((colour) => colour !== rows.accent), name).toBe(true)
      expect(rows.weight, name).toBe('500')
      // A veil is the text colour with an alpha: the same colour as half ink but
      // for its alpha, which lies between 4 and 12 %.
      const alpha = (colour: string) => Number(colour.match(/[/,]\s*([\d.]+)\s*\)$/)?.[1] ?? '1')
      const withoutAlpha = (colour: string) => colour.replace(/[/,]\s*[\d.]+\s*\)$/, ')')
      expect(alpha(rows.halfInk), name).toBe(0.5)
      expect(withoutAlpha(rows.accent), name).toBe(withoutAlpha(rows.halfInk))
      expect(alpha(rows.accent), name).toBeGreaterThanOrEqual(0.04)
      expect(alpha(rows.accent), name).toBeLessThanOrEqual(0.12)
    }
  }
})

test('the title of a row fades beneath its revealed actions instead of hiding behind a strip', async ({ page }) => {
  await open(page)
  for (const ground of ['page', 'sidebar', 'card']) {
    const row = page.locator(`[data-ground="${ground}"] [data-row="actions"]`)
    const look = () => row.evaluate((element) => {
      const cells = element.querySelector('[data-explorer-cells]')!
      const style = getComputedStyle(cells)
      const buttons = [...element.querySelectorAll('button[aria-label]')]
      return {
        actions: buttons.map((button) => getComputedStyle(button).opacity),
        fade: (style.maskImage || style.webkitMaskImage || 'none').replace(/\s+/g, ' '),
        // How far the actions reach in from the end of the title's cell.
        reach: Math.round(cells.getBoundingClientRect().right - Math.min(...buttons.map((button) => button.getBoundingClientRect().left))),
        strips: [...element.querySelectorAll('*')].filter((node) => getComputedStyle(node).backgroundImage !== 'none').length,
      }
    })
    await page.mouse.move(2, 2)
    await expect.poll(async () => (await look()).actions, ground).toEqual(['0', '0'])
    expect((await look()).fade, ground).toBe('none')
    await row.hover()
    await expect.poll(async () => (await look()).actions, ground).toEqual(['1', '1'])
    const shown = await look()
    // The title is gone as far as the actions reach and back 24 px before them.
    expect(shown.reach, ground).toBeGreaterThan(40)
    expect(shown.fade, ground).toBe(`linear-gradient(to left, rgba(0, 0, 0, 0) ${shown.reach}px, rgb(0, 0, 0) ${shown.reach + 24}px)`)
    expect(shown.strips, ground).toBe(0)
  }
  // A row that was clicked keeps the focus but shows no actions once the
  // pointer has left, so its title stands whole; the keyboard on an action
  // shows that action and fades the title beneath it.
  const row = page.locator('[data-ground="page"] [data-row="actions"]')
  const fade = () => row.locator('[data-explorer-cells]').evaluate((cells) => {
    const style = getComputedStyle(cells)
    return style.maskImage || style.webkitMaskImage || 'none'
  })
  await row.locator('[data-explorer-cells]').click()
  await page.mouse.move(2, 2)
  await expect.poll(fade).toBe('none')
  await page.keyboard.press('Tab')
  await expect(row.locator('button[aria-label]').first()).toBeFocused()
  await expect.poll(fade).toContain('linear-gradient')
})

test('a switch that is on carries the brand colour, and off it stays visible', async ({ page }) => {
  await open(page)
  const track = (name: string) => page
    .locator(`[data-block="switch"][data-state-name="${name}"]`)
    .evaluate((element) => {
      const box = element.getBoundingClientRect()
      return { colour: getComputedStyle(element).backgroundColor, height: box.height, width: box.width }
    })
  expect(await track('on')).toEqual({ colour: await named(page, '--brand'), height: 18, width: 30 })
  expect(await track('off')).toEqual({ colour: await named(page, '--input'), height: 18, width: 30 })
  const thumb = await page.locator('[data-block="switch"][data-state-name="on"] span').evaluate((element) => {
    const box = element.getBoundingClientRect()
    const track = element.parentElement!.getBoundingClientRect()
    return { gapEnd: Math.round(track.right - box.right), gapTop: Math.round(box.top - track.top), size: box.width }
  })
  expect(thumb).toEqual({ gapEnd: 2, gapTop: 2, size: 14 })
})

test('an entry of a menu is a row of the compact density under a quiet heading', async ({ page }) => {
  await open(page)
  await page.locator('[data-menu-trigger]').click()
  await expect(page.locator('[data-block="menu"]')).toBeVisible()
  // The menu grows while it opens: measure once it has its size.
  await page.locator('[data-block="menu"]').evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)))
  const menu = await page.evaluate(() => {
    const style = (selector: string) => getComputedStyle(document.querySelector(selector)!)
    const item = style('[data-menu-item]')
    const label = style('[data-menu-label]')
    return {
      heights: [...document.querySelectorAll('[data-menu-item]')].map((element) => element.getBoundingClientRect().height),
      item: `${Number.parseFloat(item.fontSize)}/${item.fontWeight}`,
      label: `${Number.parseFloat(label.fontSize)}/${label.fontWeight}/${label.textTransform}`,
      labelColour: label.color,
    }
  })
  expect(menu.heights).toEqual([26, 26])
  expect(menu.item).toBe('13/400')
  expect(menu.label).toBe('11/500/none')
  expect(menu.labelColour).toBe(await named(page, '--muted-foreground'))
})

test('a menu and a list of options float with one radius and the shadow of the theme', async ({ page }) => {
  for (const theme of ['light', 'dark']) {
    await open(page, `theme=${theme}&themePreset=petrol`)
    const shadow = await named(page, '--shadow-soft')
    const look = async (surface: ReturnType<Page['locator']>) => {
      await expect(surface).toBeVisible()
      await surface.evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)))
      return surface.evaluate((element) => {
        const style = getComputedStyle(element)
        return { radius: style.borderTopLeftRadius, shadow: style.boxShadow }
      })
    }
    await page.locator('[data-menu-trigger]').click()
    const menu = await look(page.locator('[data-block="menu"]'))
    await page.keyboard.press('Escape')
    await page.locator('[data-block="select"][data-density="default"]').click()
    const options = await look(page.getByRole('listbox'))
    await page.keyboard.press('Escape')
    for (const surface of [menu, options]) {
      expect(surface.radius).toBe('12px')
      expect(surface.shadow).toBe(`${shadow} 0px 10px 15px -3px, ${shadow} 0px 4px 6px -4px`)
    }
  }
})

const windowLayer = (page: Page) => page.locator('[data-window-layer]')
const theWindow = (page: Page) => page.locator('[data-window]')

/** Opens the fixture's window and waits until it stands at its size. */
async function openWindow(page: Page) {
  await page.locator('[data-window-trigger]').click()
  await expect(theWindow(page)).toBeVisible()
  await settled(page)
}

/** Waits for the window's and its veil's motion to end. */
async function settled(page: Page) {
  await windowLayer(page).evaluate((layer) => Promise.all(
    [layer, layer.firstElementChild!].flatMap((element) => element.getAnimations()).map((animation) => animation.finished),
  ))
}

function windowBox(page: Page) {
  return theWindow(page).evaluate((element) => {
    const box = element.getBoundingClientRect()
    return { height: box.height, left: box.left, top: box.top, width: box.width }
  })
}

test('a window lies in the middle over the app, which blurs behind a veil and is out of reach', async ({ page }) => {
  await page.setViewportSize({ height: 800, width: 1280 })
  await open(page)
  await expect(page.locator('#root')).not.toHaveAttribute('inert')
  await openWindow(page)

  expect(await windowBox(page)).toEqual({ height: 640, left: 170, top: 80, width: 940 })
  const look = await page.evaluate(() => {
    const layer = getComputedStyle(document.querySelector('[data-window-layer]')!)
    const panel = getComputedStyle(document.querySelector('[data-window]')!)
    const title = getComputedStyle(document.querySelector('[data-window] h2')!)
    return {
      blur: layer.backdropFilter,
      corners: panel.borderTopLeftRadius,
      ground: panel.backgroundColor,
      shadow: panel.boxShadow !== 'none',
      title: `${Number.parseFloat(title.fontSize)}/${title.fontWeight}`,
      veil: layer.backgroundColor,
    }
  })
  expect(look).toEqual({
    blur: 'blur(4px)',
    corners: '14px',
    ground: await named(page, '--card', 'backgroundColor'),
    shadow: true,
    title: '16/600',
    veil: await named(page, '--veil', 'backgroundColor'),
  })
  // The veil lets the app through: the sidebar's ground at 58 %.
  expect(look.veil).toMatch(/[/,]\s*0\.58\s*\)$/)

  // The app behind is out of reach for the pointer, the keyboard and
  // assistive technology; the focus is in the window and stays there.
  await expect(page.locator('#root')).toHaveAttribute('inert', '')
  await expect(theWindow(page)).toHaveAttribute('aria-modal', 'true')
  await expect(page.getByRole('dialog', { name: 'A window' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Close the window' })).toBeFocused()
  await page.keyboard.press('Shift+Tab')
  await expect(page.locator('[data-window-menu]')).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(page.getByRole('button', { name: 'Close the window' })).toBeFocused()
})

test('Escape closes what lies on top, a menu, then a dialog, then the window, and the focus returns', async ({ page }) => {
  await open(page)
  await openWindow(page)

  await page.locator('[data-window-menu]').click()
  await expect(page.locator('[data-window-menu-content]')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(page.locator('[data-window-menu-content]')).toHaveCount(0)
  await expect(theWindow(page)).toBeVisible()
  await expect(windowLayer(page)).toHaveAttribute('data-state', 'open')

  await page.locator('[data-window-ask]').click()
  const question = page.getByRole('dialog', { name: 'A question' })
  await expect(question).toBeVisible()
  await expect(question.getByRole('button', { name: 'Close the question' })).toBeFocused()
  // One veil for everything that lies over the app: the dialog's is the
  // window's, in colour and in blur.
  const veils = await page.evaluate(() => {
    const of = (element: Element) => {
      const style = getComputedStyle(element)
      return `${style.backgroundColor} ${style.backdropFilter}`
    }
    return {
      dialog: of(document.querySelector('[role="dialog"][aria-modal="true"]:not([data-window])')!.parentElement!),
      window: of(document.querySelector('[data-window-layer]')!),
    }
  })
  expect(veils.dialog).toBe(veils.window)
  expect(veils.dialog).toBe(`${await named(page, '--veil', 'backgroundColor')} blur(4px)`)
  // It lies over the app as the window does, with the window's corners and shadow.
  const frames = await page.evaluate(() => {
    const of = (element: Element) => {
      const style = getComputedStyle(element)
      return `${style.borderTopLeftRadius} ${style.boxShadow}`
    }
    return {
      dialog: of(document.querySelector('[role="dialog"][aria-modal="true"]:not([data-window])')!),
      window: of(document.querySelector('[data-window]')!),
    }
  })
  expect(frames.dialog).toBe(frames.window)
  expect(frames.dialog).toMatch(/^14px /)
  // The keyboard stays in the dialog on top: Tab does not reach the window.
  await page.keyboard.press('Tab')
  await expect(page.locator('[data-window-answer]')).toBeFocused()
  await page.keyboard.press('Tab')
  await expect(question.getByRole('button', { name: 'Close the question' })).toBeFocused()
  // Something older than both takes the focus: the dialog on top takes it
  // back, and the window below keeps the place its own focus returns to.
  expect(await page.evaluate(() => {
    const older = document.body.insertBefore(document.createElement('button'), document.body.firstChild)
    older.id = 'older-than-the-window'
    older.focus()
    return document.activeElement?.closest('[role="dialog"]')?.querySelector('h2')?.textContent
  })).toBe('A question')
  await page.keyboard.press('Escape')
  await expect(question).toHaveCount(0)
  await expect(windowLayer(page)).toHaveAttribute('data-state', 'open')
  await expect(page.locator('[data-window-ask]')).toBeFocused()

  await page.keyboard.press('Escape')
  // The window fades and then leaves the page; the app is within reach at once.
  await expect(page.locator('#root')).not.toHaveAttribute('inert')
  await expect(page.locator('[data-window-trigger]')).toBeFocused()
  await expect(windowLayer(page)).toHaveCount(0)
  await page.locator('#older-than-the-window').evaluate((element) => element.remove())
})

test('the focus stays in a window whose controls are all disabled, as while it works', async ({ page }) => {
  // While a dialog works it may disable every control it has: Tab then has no
  // place inside it and must not move on to what lies after it on the page.
  await open(page)
  await openWindow(page)
  await page.evaluate(() => {
    const after = document.body.appendChild(document.createElement('button'))
    after.id = 'after-the-window'
    after.textContent = 'After the window'
    const panel = document.querySelector('[data-window]')!
    for (const control of panel.querySelectorAll<HTMLElement>('button, input, textarea, select')) {
      control.setAttribute('disabled', '')
    }
    for (const link of panel.querySelectorAll('a[href]')) link.removeAttribute('href')
    for (const stop of panel.querySelectorAll('[tabindex]:not([tabindex="-1"])')) stop.setAttribute('tabindex', '-1')
  })
  const inWindow = () => page.evaluate(() => document.activeElement?.closest('[data-window]') != null)
  await expect.poll(inWindow).toBe(true)
  for (const key of ['Tab', 'Tab', 'Shift+Tab']) {
    await page.keyboard.press(key)
    expect(await inWindow(), `after ${key}`).toBe(true)
  }
  await page.locator('#after-the-window').evaluate((element) => element.remove())
})

test('a window opens in one of two sizes and keeps it, and closes on a click beside it and on its cross', async ({ page }) => {
  await page.setViewportSize({ height: 900, width: 1400 })
  await open(page)
  await openWindow(page)
  expect(await windowBox(page)).toEqual({ height: 640, left: 230, top: 130, width: 940 })
  // A window has no motion for its size: what a person looks at neither
  // grows nor shrinks while it is open.
  expect(await theWindow(page).evaluate((element) => getComputedStyle(element).transitionDuration)).toBe('0s')
  await page.keyboard.press('Escape')
  await expect(windowLayer(page)).toHaveCount(0)

  // The wide size, for lists and tables beside a navigation.
  await page.locator('[data-window-trigger-wide]').click()
  await expect(theWindow(page)).toBeVisible()
  await settled(page)
  await expect(theWindow(page)).toHaveAttribute('data-size', 'wide')
  expect(await windowBox(page)).toEqual({ height: 760, left: 110, top: 70, width: 1180 })

  // Never more than the screen less 24 px on each side.
  await page.setViewportSize({ height: 600, width: 1000 })
  await expect.poll(() => windowBox(page)).toEqual({ height: 552, left: 24, top: 24, width: 952 })

  // A click in the window keeps it; a click beside it closes it.
  await page.getByRole('textbox', { name: 'A field in the window' }).click()
  await expect(windowLayer(page)).toHaveAttribute('data-state', 'open')
  await page.mouse.click(10, 10)
  await expect(windowLayer(page)).toHaveCount(0)

  await openWindow(page)
  await page.getByRole('button', { name: 'Close the window' }).click()
  await expect(windowLayer(page)).toHaveCount(0)
  await expect(page.locator('[data-window-trigger]')).toBeFocused()

  // The focus never rests behind an open window. Lost, it returns into the
  // window; so it does from something older than the window, such as a menu
  // that is still fading out.
  await openWindow(page)
  const inTheWindow = () => page.evaluate(() => document.querySelector('[data-window]')!.contains(document.activeElement))
  await page.evaluate(() => (document.activeElement as HTMLElement).blur())
  await expect.poll(inTheWindow).toBe(true)
  expect(await page.evaluate(() => {
    const older = document.body.insertBefore(document.createElement('button'), document.body.firstChild)
    older.focus()
    const back = document.querySelector('[data-window]')!.contains(document.activeElement)
    older.remove()
    return back
  })).toBe(true)
  // Escape closes the window also in the moment in which nothing holds the focus.
  await page.evaluate(() => {
    ;(document.activeElement as HTMLElement).blur()
    document.body.dispatchEvent(new KeyboardEvent('keydown', { bubbles: true, key: 'Escape' }))
  })
  await expect(windowLayer(page)).toHaveCount(0)
})

test('on a phone a window fills the screen, with less motion it only fades, in high contrast nothing blurs', async ({ page }) => {
  await page.setViewportSize({ height: 700, width: 375 })
  await open(page)
  await openWindow(page)
  expect(await windowBox(page)).toEqual({ height: 700, left: 0, top: 0, width: 375 })
  expect(await theWindow(page).evaluate((element) => getComputedStyle(element).borderTopLeftRadius)).toBe('0px')
  // No key to name where there is no keyboard.
  await expect(page.locator('[data-window-dismiss] kbd')).toBeHidden()
  await page.getByRole('button', { name: 'Close the window' }).click()
  await expect(windowLayer(page)).toHaveCount(0)

  await page.setViewportSize({ height: 800, width: 1280 })
  await expect(page.locator('[data-window-trigger]')).toBeVisible()
  const motion = () => page.evaluate(() => {
    const layer = getComputedStyle(document.querySelector('[data-window-layer]')!)
    const panel = getComputedStyle(document.querySelector('[data-window]')!)
    return { layer: `${layer.animationName} ${layer.animationDuration}`, panel: panel.animationName }
  })
  await page.locator('[data-window-trigger]').click()
  await expect(theWindow(page)).toBeVisible()
  expect(await motion()).toEqual({ layer: 'inqtrix-window-veil 0.32s', panel: 'inqtrix-window-enter' })
  await expect(page.locator('[data-window-dismiss] kbd')).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(windowLayer(page)).toHaveCount(0)

  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.locator('[data-window-trigger]').click()
  await expect(theWindow(page)).toBeVisible()
  expect(await motion()).toEqual({ layer: 'inqtrix-window-fade 0.15s', panel: 'none' })
  await page.keyboard.press('Escape')
  await expect(windowLayer(page)).toHaveCount(0)

  await open(page, 'theme=light&themePreset=petrol&contrastMode=high')
  await openWindow(page)
  const veil = await windowLayer(page).evaluate((layer) => {
    const style = getComputedStyle(layer)
    return { blur: style.backdropFilter, colour: style.backgroundColor }
  })
  expect(veil.blur).toBe('none')
  expect(veil.colour).toMatch(/[/,]\s*0\.88\s*\)$/)

  // In the dark the veil dims the app: darker than the sidebar's ground.
  await open(page, 'theme=dark&themePreset=petrol')
  await openWindow(page)
  const dark = await windowLayer(page).evaluate((layer) => getComputedStyle(layer).backgroundColor)
  expect(dark).toBe(await named(page, '--veil', 'backgroundColor'))
  expect(dark).toMatch(/[/,]\s*0\.55\s*\)$/)
})

test('keyboard focus shows in every contrast mode, in high contrast as one solid outline in the text colour', async ({ page }) => {
  const focusLook = () => page.evaluate(() => {
    const element = document.activeElement as HTMLElement
    const style = getComputedStyle(element)
    return {
      outline: `${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor}`,
      ring: style.boxShadow.split(/,(?![^(]*\))/).some((layer) => !/rgba\(0, 0, 0, 0\)|^none$/.test(layer.trim())),
      tag: element.tagName,
    }
  })

  await open(page)
  await page.keyboard.press('Tab')
  const standard = await focusLook()
  expect(standard.tag).toBe('BUTTON')
  expect(standard.ring || !standard.outline.startsWith('none')).toBe(true)

  await open(page, 'theme=light&themePreset=petrol&contrastMode=high')
  await page.keyboard.press('Tab')
  const foreground = await named(page, '--foreground')
  // A control fades its colours, the outline's too: wait for it to settle.
  await expect.poll(async () => (await focusLook()).outline).toBe(`solid 2px ${foreground}`)
  const high = await focusLook()
  expect(high.tag).toBe('BUTTON')
  expect(high.ring).toBe(false)

  // A row keeps its focus inside, where an outline outside would be cut off.
  const row = page.getByRole('button', { name: /^A row whose long title/ }).first()
  await row.focus()
  await page.keyboard.press('Shift+Tab')
  await page.keyboard.press('Tab')
  await expect(row).toBeFocused()
  await expect.poll(() => row.evaluate((element) => {
    const style = getComputedStyle(element)
    return `${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor} ${style.outlineOffset}`
  })).toBe(`solid 2px ${foreground} -2px`)
})

test('keyboard focus is one outline in the colour of the ring, outside a button and inside a row', async ({ page }) => {
  await open(page)
  const ring = await named(page, '--ring')
  const focusLook = () => page.evaluate(() => {
    const style = getComputedStyle(document.activeElement!)
    return `${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor} ${style.outlineOffset}`
  })
  await page.keyboard.press('Tab')
  // A control fades its colours, the outline's too: wait for it to settle.
  await expect.poll(focusLook).toBe(`solid 2px ${ring} 2px`)

  const row = page.getByRole('button', { name: /^A row whose long title/ }).first()
  await row.focus()
  await page.keyboard.press('Shift+Tab')
  await page.keyboard.press('Tab')
  await expect(row).toBeFocused()
  await expect.poll(focusLook).toBe(`solid 2px ${ring} -2px`)
})

test('keyboard focus shows the same outline on a button or a link that names no focus of its own', async ({ page }) => {
  await open(page)
  const ring = await named(page, '--ring')
  await page.evaluate(() => {
    const plain = document.createElement('button')
    plain.type = 'button'
    plain.textContent = 'A plain button'
    const link = document.createElement('a')
    link.href = '#plain'
    link.textContent = 'A plain link'
    document.body.prepend(plain, link)
  })
  const focusLook = () => page.evaluate(() => {
    const style = getComputedStyle(document.activeElement!)
    return `${document.activeElement!.textContent} ${style.outlineStyle} ${style.outlineWidth} ${style.outlineColor} ${style.outlineOffset}`
  })
  await page.keyboard.press('Tab')
  await expect.poll(focusLook).toBe(`A plain button solid 2px ${ring} 2px`)
  // Some engines skip a link on Tab; after a key the focus still shows.
  await page.getByRole('link', { name: 'A plain link' }).focus()
  await expect.poll(focusLook).toBe(`A plain link solid 2px ${ring} 2px`)
})

test('a narrow rule of the editor ends where the wide one begins, at 640 px', async ({ page }) => {
  await open(page)
  const paddingAt = async (width: number) => {
    await page.setViewportSize({ height: 800, width })
    return page.evaluate(() => {
      const layer = document.body.appendChild(document.createElement('div'))
      layer.className = 'editor-document-diff-layer'
      const padding = getComputedStyle(layer).paddingLeft
      layer.remove()
      return padding
    })
  }
  const wide = await paddingAt(1_024)
  expect(await paddingAt(640)).toBe(wide)
  expect(await paddingAt(639)).not.toBe(wide)
})

const library = (page: Page) => page.locator('[data-library]')
const cards = (page: Page) => library(page).locator('[data-card]')

function rect(page: Page, selector: string) {
  return library(page).locator(selector).first().evaluate((element) => {
    const box = element.getBoundingClientRect()
    return { bottom: box.bottom, height: box.height, left: box.left, right: box.right, top: box.top, width: box.width }
  })
}

test("a page's head is one row as high as the frame's corner: the name at its start, search and main action at its end", async ({ page }) => {
  await page.setViewportSize({ height: 900, width: 1280 })
  await open(page)
  const head = await rect(page, '[data-page-head]')
  const title = await rect(page, '[data-page-head] h1')
  const search = await rect(page, '[data-search-field]')
  const action = await rect(page, '[data-page-head] button:last-child')
  expect(head.height).toBe(40)
  // An engine may place a box a fraction of a pixel off: to a tenth.
  expect(title.left - head.left).toBeCloseTo(16, 1)
  expect(head.right - action.right).toBeCloseTo(16, 1)
  expect(action.left - search.right).toBeCloseTo(8, 1)
  expect({ height: search.height, width: search.width }).toEqual({ height: 26, width: 220 })
  expect(await library(page).locator('[data-page-head] h1').evaluate((element) => {
    const style = getComputedStyle(element)
    return `${Number.parseFloat(style.fontSize)}/${style.fontWeight}`
  })).toBe('16/600')

  // The search filters while it is typed in. Escape clears a query and is
  // spent on that; in the empty field the key goes on to what lies around.
  await page.evaluate(() => {
    const seen = window as unknown as { escapes: number }
    seen.escapes = 0
    document.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') seen.escapes += 1
    })
  })
  const escapes = () => page.evaluate(() => (window as unknown as { escapes: number }).escapes)
  const field = page.getByRole('searchbox', { name: 'Search the templates' })
  await expect(page.getByRole('button', { name: 'Clear the search' })).toHaveCount(0)
  await field.fill('brief')
  await expect(cards(page)).toHaveCount(1)
  await page.keyboard.press('Escape')
  await expect(field).toHaveValue('')
  await expect(cards(page)).toHaveCount(6)
  expect(await escapes()).toBe(0)
  await page.keyboard.press('Escape')
  expect(await escapes()).toBe(1)
  await field.fill('mail')
  const cross = page.getByRole('button', { name: 'Clear the search' })
  expect(await cross.evaluate((element) => {
    const box = element.getBoundingClientRect()
    return `${box.width}x${box.height}`
  })).toBe('20x20')
  await cross.click()
  await expect(field).toHaveValue('')
})

test('a card is a flat button: a tile, a title and what it is called by, two lines and a foot; the open one carries the brand colour', async ({ page }) => {
  await page.setViewportSize({ height: 900, width: 1280 })
  await open(page)
  await expect(cards(page)).toHaveCount(6)
  const look = await cards(page).first().evaluate((card) => {
    const style = getComputedStyle(card)
    const tile = card.querySelector('[data-icon-tile]')!
    const tileStyle = getComputedStyle(tile)
    const icon = tile.querySelector('svg')!.getBoundingClientRect()
    const title = getComputedStyle(card.querySelector('[data-card-title]')!)
    const detail = getComputedStyle(card.querySelector('[data-card-detail]')!)
    const text = card.querySelector('.inqtrix-card-text')!
    const lines = text.getBoundingClientRect().height / Number.parseFloat(getComputedStyle(text).lineHeight)
    return {
      border: `${style.borderTopWidth} ${style.borderTopColor}`,
      clipped: text.scrollHeight > text.clientHeight,
      corners: style.borderTopLeftRadius,
      detail: `${Number.parseFloat(detail.fontSize)} ${detail.fontFamily.includes('mono')}`,
      ground: style.backgroundColor,
      icon: `${icon.width}x${icon.height} ${tileStyle.color}`,
      lines: Math.round(lines * 100) / 100,
      padding: style.paddingTop,
      shadow: style.boxShadow,
      tag: card.tagName,
      tile: `${tile.getBoundingClientRect().width}x${tile.getBoundingClientRect().height} ${tileStyle.borderTopLeftRadius} ${tileStyle.backgroundColor}`,
      title: `${Number.parseFloat(title.fontSize)}/${title.fontWeight}`,
    }
  })
  expect(look).toEqual({
    border: `1px ${await named(page, '--border')}`,
    clipped: true,
    corners: '10px',
    detail: '11 true',
    ground: await named(page, '--card', 'backgroundColor'),
    icon: `18x18 ${await named(page, '--brand')}`,
    lines: 2,
    padding: '14px',
    shadow: 'none',
    tag: 'BUTTON',
    tile: `36x36 8px ${await named(page, '--brand-subtle', 'backgroundColor')}`,
    title: '13/500',
  })
  expect(await rect(page, '[data-tile="lg"]')).toMatchObject({ height: 48, width: 48 })

  // A gallery lays cards out from 250 px: three in a row here.
  const places = await cards(page).evaluateAll((all) => all.map((card) => {
    const box = card.getBoundingClientRect()
    return { top: box.top, width: box.width }
  }))
  expect(places.every((place) => place.width >= 250)).toBe(true)
  expect(new Set(places.slice(0, 3).map((place) => place.top)).size).toBe(1)
  expect(places[3].top).toBeGreaterThan(places[0].top)

  // The open card says so to assistive technology and shows it on its border.
  await expect(library(page).locator('[aria-current="true"]')).toHaveCount(0)
  await cards(page).nth(1).click()
  await page.mouse.move(2, 2)
  await expect(cards(page).nth(1)).toHaveAttribute('aria-current', 'true')
  await expect(library(page).locator('[aria-current="true"]')).toHaveCount(1)
  await expect.poll(() => cards(page).nth(1).evaluate((card) => getComputedStyle(card).borderTopColor))
    .toBe(await named(page, '--brand'))
})

test('the arrow keys walk a gallery, which is one stop for Tab', async ({ page }) => {
  await page.setViewportSize({ height: 900, width: 1280 })
  await open(page)
  const focused = () => page.evaluate(() => document.activeElement?.querySelector('[data-card-title]')?.textContent)
  await expect(library(page).locator('[data-card][tabindex="0"]')).toHaveCount(1)
  await page.getByRole('radio', { name: /^All/ }).focus()
  await page.keyboard.press('Tab')
  expect(await focused()).toBe('Base prompt')

  await page.keyboard.press('ArrowRight')
  expect(await focused()).toBe('Executive briefing')
  await page.keyboard.press('ArrowDown')
  expect(await focused()).toBe('Talking points')
  await page.keyboard.press('ArrowLeft')
  expect(await focused()).toBe('Summarise')
  await page.keyboard.press('ArrowUp')
  expect(await focused()).toBe('Base prompt')
  // Past the gallery's ends the focus stays where it is.
  await page.keyboard.press('ArrowUp')
  await page.keyboard.press('ArrowLeft')
  expect(await focused()).toBe('Base prompt')
  await page.keyboard.press('End')
  expect(await focused()).toBe('Mail style')
  await page.keyboard.press('ArrowDown')
  await page.keyboard.press('ArrowRight')
  expect(await focused()).toBe('Mail style')
  await page.keyboard.press('Home')
  expect(await focused()).toBe('Base prompt')

  // Tab leaves the gallery; back in it, the stop is the open card.
  await page.keyboard.press('ArrowRight')
  await page.keyboard.press('Enter')
  await expect(cards(page).nth(1)).toHaveAttribute('aria-current', 'true')
  await page.keyboard.press('Tab')
  expect(await focused()).toBeUndefined()
  await page.keyboard.press('Shift+Tab')
  expect(await focused()).toBe('Executive briefing')

  // In a row that is shorter than the one above, down reaches its nearest card.
  await page.getByRole('searchbox', { name: 'Search the templates' }).fill('a')
  await expect(cards(page)).toHaveCount(4)
  await cards(page).nth(2).focus()
  await page.keyboard.press('ArrowDown')
  expect(await focused()).toBe('Mail style')
})

test('a field of a switch may carry the count of what it holds, quieter than its word', async ({ page }) => {
  await open(page)
  const all = page.getByRole('radio', { name: 'All 6' })
  await expect(all).toBeChecked()
  const count = await all.locator('.inqtrix-segmented-count').evaluate((element) => {
    const style = getComputedStyle(element)
    return { colour: style.color, text: element.textContent, weight: style.fontWeight }
  })
  expect(count).toEqual({ colour: await named(page, '--muted-foreground'), text: '6', weight: '400' })
  await page.getByRole('radio', { name: 'Skills 2' }).click()
  await expect(cards(page)).toHaveCount(2)
  await expect(page.getByRole('radio', { name: 'Skills 2' })).toBeChecked()
})

const list = (page: Page) => page.getByRole('table', { name: 'Files' })
const listRows = (page: Page) => list(page).locator('[data-list-row]')
const listOpened = (page: Page) => page.locator('[data-list-opened]')
const selectionBar = (page: Page) => page.locator('[data-selection-bar]')

/** Gives the place of the list a width of its own. */
async function listPlaceWidth(page: Page, width: number) {
  await page.locator('[data-list-place]').evaluate((element, px) => {
    ;(element as HTMLElement).style.width = `${px}px`
  }, width)
}

/** The names of the columns that show, and how far every fact of the first
 * two rows stands from the start of its column's name. */
function listColumns(page: Page) {
  return list(page).evaluate((element) => {
    const shown = (cell: Element) => getComputedStyle(cell).display !== 'none'
    const lefts = (row: Element) => [...row.children].filter(shown).map((cell) => cell.getBoundingClientRect().left)
    const head = element.querySelector('[role="row"]')!
    const headLefts = lefts(head)
    const rows = [...element.querySelectorAll('[data-list-row]')].slice(0, 2)
    const columns = [...head.querySelectorAll('[role="columnheader"]')].filter(shown)
    return {
      // The width the last column has left of its own: 8 px of it are the
      // row's free end.
      last: Math.round(columns[columns.length - 1].getBoundingClientRect().width),
      names: columns.map((cell) => cell.textContent),
      off: rows.flatMap((row) => lefts(row).map((left, at) => Math.round(Math.abs(left - headLefts[at])))),
      past: Math.round(element.scrollWidth - element.clientWidth),
    }
  })
}

test('a list with a head row keeps every fact under its name, and its place decides which columns show', async ({ page }) => {
  await page.setViewportSize({ height: 1000, width: 1400 })
  await open(page)
  await list(page).scrollIntoViewIfNeeded()
  await page.mouse.move(2, 2)

  // A wide place shows every column.
  await listPlaceWidth(page, 1000)
  const wide = await listColumns(page)
  expect(wide.names).toEqual(['Name', 'Collection', 'Size', 'Added', 'In the knowledge'])
  expect(wide.off.every((distance) => distance === 0)).toBe(true)
  expect(wide.past).toBe(0)
  expect(wide.last).toBe(120)

  // A row is 36 px high, the head row 28 px, with a hairline below it.
  const heights = await list(page).evaluate((element) => {
    const head = element.querySelector('[role="row"]')!
    return {
      head: head.getBoundingClientRect().height,
      line: getComputedStyle(head).borderBottomWidth,
      rows: [...element.querySelectorAll('[data-list-row]')].map((row) => row.getBoundingClientRect().height),
    }
  })
  expect(heights).toEqual({ head: 28, line: '1px', rows: [36, 36, 36, 36, 36] })

  // One with room drops what is marked for a wide place, a narrow one keeps
  // the name and what has no mark; facts stay under their names.
  await listPlaceWidth(page, 800)
  const roomy = await listColumns(page)
  expect(roomy.names).toEqual(['Name', 'Collection', 'In the knowledge'])
  expect(roomy.off.every((distance) => distance === 0)).toBe(true)
  expect(roomy.past).toBe(0)
  // The list has a template of its own for this width: the last column
  // keeps the width it was given.
  expect(roomy.last).toBe(120)

  await listPlaceWidth(page, 420)
  const narrow = await listColumns(page)
  expect(narrow.names).toEqual(['Name', 'In the knowledge'])
  expect(narrow.off.every((distance) => distance === 0)).toBe(true)
  expect(narrow.past).toBe(0)
  // A long name gives way to the facts beside it instead of pushing them out.
  await expect(listRows(page).first().locator('[data-list-title]')).toHaveCSS('text-overflow', 'ellipsis')
})

test('a row opens its thing wherever it is pressed; its check and a button of its own do not', async ({ page }) => {
  await page.setViewportSize({ height: 1000, width: 1400 })
  await open(page)
  await listPlaceWidth(page, 1000)
  await list(page).scrollIntoViewIfNeeded()

  // A press on a fact of the row, far from its name, opens the row's thing.
  const second = listRows(page).nth(1)
  const fact = await second.locator('[role="cell"]').nth(3).boundingBox()
  if (!fact) throw new Error('The row has no fourth cell.')
  await page.mouse.click(fact.x + fact.width / 2, fact.y + fact.height / 2)
  await expect(listOpened(page)).toHaveText('AI-Act-Annex-III.pdf')
  await expect(second).toHaveAttribute('aria-current', 'true')
  await page.mouse.move(2, 2)
  // The open row carries the quiet ground of a chosen row and, at its
  // start, a straight mark of the brand.
  const openRow = await second.evaluate(async (element) => {
    await Promise.all(element.getAnimations().map((animation) => animation.finished))
    const style = getComputedStyle(element)
    return { ground: style.backgroundColor, mark: `${style.backgroundImage} ${style.backgroundSize} ${style.backgroundPosition}` }
  })
  expect(openRow.ground).toBe(await named(page, '--accent', 'backgroundColor'))
  expect(openRow.mark).toMatch(/^linear-gradient\(.+\) 2px 20px 0% 50%$/)
  expect(await listRows(page).first().evaluate((element) => getComputedStyle(element).backgroundImage)).toBe('none')

  // The check of another row checks it and opens nothing.
  const third = listRows(page).nth(2)
  await third.getByRole('checkbox').click()
  await expect(third).toHaveAttribute('aria-selected', 'true')
  await expect(third.getByRole('checkbox')).toBeChecked()
  await expect(listOpened(page)).toHaveText('AI-Act-Annex-III.pdf')

  // Nor does a button of the row's own.
  await third.locator('[data-list-action]').click()
  await expect(page.locator('[data-list-acted]')).toHaveText('1')
  await expect(listOpened(page)).toHaveText('AI-Act-Annex-III.pdf')

  // The keyboard has one stop per row: arrows go from name to name, and
  // the name opens its thing.
  const focused = () => page.evaluate(() => document.activeElement?.querySelector('[data-list-title]')?.textContent)
  await listRows(page).first().locator('[data-list-name]').focus()
  await page.keyboard.press('ArrowDown')
  expect(await focused()).toBe('AI-Act-Annex-III.pdf')
  await page.keyboard.press('End')
  expect(await focused()).toBe('Risk-register-2026.xlsx')
  await page.keyboard.press('Home')
  expect(await focused()).toBe('EU-AI-Act.pdf')
  await page.keyboard.press('ArrowUp')
  expect(await focused()).toBe('EU-AI-Act.pdf')
  await page.keyboard.press('Enter')
  await expect(listOpened(page)).toHaveText('EU-AI-Act.pdf')
})

test('a check shows under the pointer and, once a row is checked, on every row; the head checks all', async ({ page }) => {
  await page.setViewportSize({ height: 1000, width: 1400 })
  await open(page)
  await listPlaceWidth(page, 1000)
  await list(page).scrollIntoViewIfNeeded()
  await page.mouse.move(2, 2)
  const opacity = (at: number) => listRows(page).nth(at).getByRole('checkbox').evaluate(
    (element) => getComputedStyle(element).opacity,
  )
  await expect.poll(() => opacity(0)).toBe('0')
  await listRows(page).first().hover()
  await expect.poll(() => opacity(0)).toBe('1')
  expect(await opacity(3)).toBe('0')

  await listRows(page).first().getByRole('checkbox').click()
  await page.mouse.move(2, 2)
  await expect.poll(() => opacity(3)).toBe('1')
  const checked = await listRows(page).first().getByRole('checkbox').evaluate((element) => {
    const style = getComputedStyle(element)
    return { ground: style.backgroundColor, size: `${element.clientWidth + 2}x${element.clientHeight + 2}` }
  })
  expect(checked).toEqual({ ground: await named(page, '--brand', 'backgroundColor'), size: '16x16' })

  // Some checked: the head's check says so; it checks all, then none.
  const all = list(page).getByRole('checkbox', { name: 'All files' })
  await expect(all).toHaveAttribute('aria-checked', 'mixed')
  await all.click()
  await expect(list(page).locator('[data-list-row][aria-selected="true"]')).toHaveCount(5)
  await expect(all).toHaveAttribute('aria-checked', 'true')
  await all.click()
  await expect(list(page).locator('[data-list-row][aria-selected="true"]')).toHaveCount(0)
  await expect(selectionBar(page)).toHaveCount(0)
})

test("the bar for the selection rises in the middle of its place's foot, acts and gives the selection up", async ({ page }) => {
  await page.setViewportSize({ height: 1000, width: 1400 })
  await open(page)
  await listPlaceWidth(page, 1000)
  await list(page).scrollIntoViewIfNeeded()
  await expect(selectionBar(page)).toHaveCount(0)
  await listRows(page).nth(0).getByRole('checkbox').click()
  await listRows(page).nth(1).getByRole('checkbox').click()
  const bar = page.getByRole('toolbar', { name: '2 selected' })
  await expect(bar).toBeVisible()
  await bar.evaluate((element) => Promise.all(element.getAnimations().map((animation) => animation.finished)))
  const stands = await bar.evaluate((element) => {
    const box = element.getBoundingClientRect()
    const place = element.closest('[data-list-place]')!.getBoundingClientRect()
    const style = getComputedStyle(element)
    return {
      fromFoot: Math.round(place.bottom - box.bottom),
      ground: style.backgroundColor,
      height: box.height,
      ink: style.color,
      offCentre: Math.round(Math.abs((box.left + box.right) / 2 - (place.left + place.right) / 2)),
    }
  })
  expect(stands).toEqual({
    fromFoot: 21,
    ground: await named(page, '--foreground', 'backgroundColor'),
    height: 40,
    ink: await named(page, '--background'),
    offCentre: 0,
  })

  // An action acts; the cross gives the selection up, and the bar leaves.
  await bar.locator('[data-selection-move]').click()
  await expect(page.locator('[data-list-acted]')).toHaveText('1')
  await bar.getByRole('button', { name: 'Give the selection up' }).click()
  await expect(list(page).locator('[data-list-row][aria-selected="true"]')).toHaveCount(0)
  await expect(selectionBar(page)).toHaveCount(0)
})

test("a job on a row's thing draws its line along the row's lower edge; a thing on its way out is quieter", async ({ page }) => {
  await page.setViewportSize({ height: 1000, width: 1400 })
  await open(page)
  await listPlaceWidth(page, 1000)
  const line = (at: number) => listRows(page).nth(at).evaluate((element) => {
    const style = getComputedStyle(element, '::before')
    return {
      colour: style.backgroundColor,
      height: style.height,
      runs: style.animationName !== 'none',
      share: Math.round(Number.parseFloat(style.width) / element.getBoundingClientRect().width * 100),
    }
  })
  const brand = await named(page, '--brand', 'backgroundColor')
  expect(await line(2)).toEqual({ colour: brand, height: '2px', runs: false, share: 40 })
  expect(await line(3)).toEqual({ colour: brand, height: '2px', runs: true, share: 30 })
  expect(await listRows(page).nth(0).evaluate((element) => getComputedStyle(element, '::before').content)).toBe('none')
  await expect(listRows(page).nth(4)).toHaveCSS('opacity', '0.55')
})

test('a window for looking at one thing is as large as the screen allows', async ({ page }) => {
  await page.setViewportSize({ height: 900, width: 1400 })
  await open(page)
  await page.locator('[data-window-trigger-full]').click()
  await expect(theWindow(page)).toBeVisible()
  await settled(page)
  await expect(theWindow(page)).toHaveAttribute('data-size', 'full')
  expect(await windowBox(page)).toEqual({ height: 852, left: 24, top: 24, width: 1352 })
})

test('a class on an element beats a building block, a surface and a content rule', async ({ page }) => {
  await open(page)
  // Each rule sets the property itself (a cell's gap of 10 px, the padding of
  // a template's call name, the room above a paragraph of the document
  // style); the class on the same element says otherwise and wins.
  const set = await page.evaluate(() => {
    const host = document.body.appendChild(document.createElement('div'))
    host.innerHTML = '<div class="inqtrix-list-cell gap-1"></div>'
      + '<span class="inqtrix-call-name p-2">x</span>'
      + '<div class="report-markdown"><p class="mt-2">x</p></div>'
    const style = (selector: string) => getComputedStyle(host.querySelector(selector)!)
    const found = {
      block: style('.inqtrix-list-cell').columnGap,
      content: style('.report-markdown p').marginTop,
      surface: style('.inqtrix-call-name').paddingTop,
    }
    host.remove()
    return found
  })
  expect(set).toEqual({ block: '4px', content: '8px', surface: '8px' })
})
