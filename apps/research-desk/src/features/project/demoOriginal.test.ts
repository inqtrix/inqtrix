import { describe, expect, it } from 'vitest'

import { demoOriginalPdf } from './demoOriginal'

// The question: is the demo's sample a PDF a reader can open? A reader finds
// every object through the table at the file's end, which names the byte
// each object starts at.

async function sample(pages: number, title = 'Übersicht – Ä') {
  const blob = demoOriginalPdf({ pages, title })
  return { blob, text: await blob.text() }
}

describe('the sample PDF of a demo file', () => {
  it('is a PDF with as many pages as the file names', async () => {
    const { blob, text } = await sample(11)
    expect(blob.type).toBe('application/pdf')
    expect(text.startsWith('%PDF-1.4\n')).toBe(true)
    expect(text.trimEnd().endsWith('%%EOF')).toBe(true)
    expect(text).toContain('/Count 11')
    expect(text.match(/\/Type \/Page /g)).toHaveLength(11)
  })

  it('names for every object the byte it starts at', async () => {
    const { text } = await sample(3)
    const start = Number(/startxref\n(\d+)\n/.exec(text)?.[1])
    expect(text.slice(start, start + 5)).toBe('xref\n')
    const table = text.slice(start).split('\n')
    const count = Number(/^0 (\d+)$/.exec(table[1])?.[1])
    // Catalog, pages, two fonts, and a page with its content for each page.
    expect(count).toBe(1 + 4 + 3 * 2)
    for (let id = 1; id < count; id += 1) {
      const offset = Number(table[2 + id].slice(0, 10))
      expect(text.slice(offset, offset + `${id} 0 obj\n`.length)).toBe(`${id} 0 obj\n`)
    }
  })

  it('says how long each page is, and writes every character as one byte', async () => {
    const { blob, text } = await sample(2)
    // One byte per character: what the table counts in characters holds in bytes.
    expect(blob.size).toBe(text.length)
    const streams = [...text.matchAll(/<< \/Length (\d+) >>\nstream\n([\s\S]*?)\nendstream/g)]
    expect(streams).toHaveLength(2)
    for (const [, length, content] of streams) expect(content.length).toBe(Number(length))
    // The title with its umlaut and dash, as the standard fonts' bytes.
    expect(text).toContain('<dc6265727369636874209620c4>')
  })

  it('has at least one page and no more than a demo needs', async () => {
    expect((await sample(0)).text).toContain('/Count 1')
    expect((await sample(500)).text).toContain('/Count 60')
  })
})
