import { readdirSync, readFileSync, statSync } from 'node:fs'
import path from 'node:path'

import Markdown from 'react-markdown'
import { renderToStaticMarkup } from 'react-dom/server'
import remarkMath from 'remark-math'
import { afterEach, describe, expect, it } from 'vitest'

import { REHYPE_KATEX, renderMathHtml } from './katexPlugin'

const SOURCE_ROOT = path.resolve(__dirname, '../..')
const PROBE = '$\\htmlClass{inqtrixprobe}{x}$ and $\\href{https://example.org/inqtrixprobe}{y}$'

function sourceFiles(directory: string): string[] {
  return readdirSync(directory).flatMap((entry) => {
    const full = path.join(directory, entry)
    if (statSync(full).isDirectory()) return sourceFiles(full)
    return /\.(ts|tsx)$/.test(entry) && !/\.test\.(ts|tsx)$/.test(entry) ? [full] : []
  })
}

describe('KaTeX trust', () => {
  afterEach(() => {
    delete (Object.prototype as Record<string, unknown>).trust
  })

  it('keeps trusted commands off even when a trust flag is planted on Object.prototype', () => {
    ;(Object.prototype as Record<string, unknown>).trust = true
    const html = renderToStaticMarkup(
      <Markdown rehypePlugins={[REHYPE_KATEX]} remarkPlugins={[remarkMath]}>
        {PROBE}
      </Markdown>,
    )
    // Rendered through KaTeX at all (the anchor), and neither the class nor
    // the link of a trusted command reached the output.
    expect(html).toContain('class="katex"')
    expect(html).not.toMatch(/class="[^"]*\binqtrixprobe\b/)
    expect(html).not.toContain('href="https://example.org/inqtrixprobe"')
  })

  it('keeps trusted commands off in the HTML of a math node as well', () => {
    ;(Object.prototype as Record<string, unknown>).trust = true
    const html = renderMathHtml('\\htmlClass{inqtrixprobe}{x} \\href{https://example.org/inqtrixprobe}{y}', false)
    expect(html).toContain('class="katex"')
    expect(html).not.toMatch(/class="[^"]*\binqtrixprobe\b/)
    expect(html).not.toContain('href="https://example.org/inqtrixprobe"')
  })

  it('is the only place that uses KaTeX', () => {
    const importers = sourceFiles(SOURCE_ROOT)
      .filter((file) => /from '(rehype-)?katex'/.test(readFileSync(file, 'utf8')))
      .map((file) => path.relative(SOURCE_ROOT, file))
    expect(importers).toEqual([path.join('components', 'markdown', 'katexPlugin.ts')])
  })
})
