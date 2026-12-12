import { describe, expect, it } from 'vitest'

import { productSources, stylesheet } from './productSources'

// The question: does what opens at a control (a menu, a list of options, a
// hint) move only its opacity and its transform, and does every building
// block of the interface take that motion from the stylesheet? The animation
// library's keyframes for coming and going also animate a filter, and WebKit
// on Linux at times lost the page while a menu moved with them.

/** The properties the keyframes of one name set, over all their steps. */
function keyframeProperties(css: string, name: string): string[] {
  const text = css.replace(/\/\*[\s\S]*?\*\//g, '')
  const start = text.indexOf(`@keyframes ${name} {`)
  if (start < 0) return []
  const open = text.indexOf('{', start)
  let depth = 0
  let end = open
  for (let index = open; index < text.length; index += 1) {
    if (text[index] === '{') depth += 1
    if (text[index] === '}') depth -= 1
    if (depth === 0) {
      end = index
      break
    }
  }
  const properties = new Set<string>()
  for (const step of text.slice(open + 1, end).matchAll(/\{([^}]*)\}/g)) {
    for (const declaration of step[1].split(';')) {
      const colon = declaration.indexOf(':')
      if (colon > 0) properties.add(declaration.slice(0, colon).trim())
    }
  }
  return [...properties].sort()
}

const buildingBlocks = productSources().filter(({ file }) => file.startsWith('src/components/ui/'))

describe('what opens at a control', () => {
  it('comes and goes by its opacity and its transform alone', () => {
    expect(keyframeProperties(stylesheet(), 'inqtrix-pop-enter')).toEqual(['opacity', 'transform'])
    expect(keyframeProperties(stylesheet(), 'inqtrix-pop-leave')).toEqual(['opacity', 'transform'])
  })

  it('takes its motion from the stylesheet in every building block that opens at one', () => {
    const moving = buildingBlocks.filter(({ text }) => /\binqtrix-pop\b/.test(text)).map(({ file }) => file)
    expect(moving).toEqual([
      'src/components/ui/command-menu.tsx',
      'src/components/ui/dropdown-menu.tsx',
      'src/components/ui/mention-menu.tsx',
      'src/components/ui/select.tsx',
      'src/components/ui/tooltip.tsx',
    ])
  })

  it('is in no building block moved by the animation library', () => {
    const borrowed = buildingBlocks
      .filter(({ text }) => /(?<![\w-])animate-(?:in|out)(?![\w-])/.test(text))
      .map(({ file }) => file)
    expect(borrowed).toEqual([])
  })
})
