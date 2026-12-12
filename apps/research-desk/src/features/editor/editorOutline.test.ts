import { Schema } from '@tiptap/pm/model'
import { describe, expect, it, vi } from 'vitest'

import { createEditorOutlineChannel, headingsOf, outlineEntries } from './editorOutline'

// The question: does the outline hold a document's headings as a reader meets
// them, indented from the highest level in use, and does its channel tell a
// listener exactly when the outline is another one?

const schema = new Schema({
  nodes: {
    doc: { content: 'block+' },
    paragraph: { content: 'text*', group: 'block' },
    heading: { attrs: { level: { default: 1 } }, content: 'text*', group: 'block' },
    blockquote: { content: 'block+', group: 'block' },
    text: {},
  },
})

const words = (text: string) => (text ? [schema.text(text)] : [])
const heading = (level: number, text: string) => schema.node('heading', { level }, words(text))
const paragraph = (text: string) => schema.node('paragraph', null, words(text))

describe('the headings of a document', () => {
  it('are read in order, also inside a quote, and one without words is left out', () => {
    const doc = schema.node('doc', null, [
      heading(2, 'Lage'),
      paragraph('# kein Titel'),
      schema.node('blockquote', null, [paragraph('Zitat'), heading(3, ' Im Zitat ')]),
      heading(2, '   '),
      heading(1, 'Schluss'),
    ])
    const headings = headingsOf(doc)
    expect(headings.map(({ level, text }) => ({ level, text }))).toEqual([
      { level: 2, text: 'Lage' },
      { level: 3, text: 'Im Zitat' },
      { level: 1, text: 'Schluss' },
    ])
    // Each position is where its heading starts.
    expect(headings.map(({ position }) => doc.nodeAt(position)?.textContent.trim())).toEqual(['Lage', 'Im Zitat', 'Schluss'])
  })
})

describe('the outline\'s entries', () => {
  it('are indented from the highest level the document uses', () => {
    const entries = outlineEntries([
      { level: 2, text: 'Lage' },
      { level: 3, text: 'Frist' },
      { level: 2, text: 'Folgen' },
      { level: 4, text: 'Kosten' },
    ])
    expect(entries.map(({ depth, text }) => `${depth} ${text}`)).toEqual(['0 Lage', '1 Frist', '0 Folgen', '2 Kosten'])
    expect(new Set(entries.map((entry) => entry.id)).size).toBe(4)
  })

  it('are none for a document without headings', () => {
    expect(outlineEntries([])).toEqual([])
  })
})

describe('the outline\'s channel', () => {
  it('tells a listener when another outline is published, and only then', () => {
    const channel = createEditorOutlineChannel()
    const listener = vi.fn()
    const stop = channel.subscribe(listener)
    expect(channel.get()).toBeNull()

    const outline = { activeId: null, entries: [] }
    channel.publish(outline)
    expect(channel.get()).toBe(outline)
    expect(listener).toHaveBeenCalledTimes(1)
    channel.publish(outline)
    expect(listener).toHaveBeenCalledTimes(1)

    channel.publish(null)
    expect(listener).toHaveBeenCalledTimes(2)
    stop()
    channel.publish(outline)
    expect(listener).toHaveBeenCalledTimes(2)
  })
})
