import { useEffect, useSyncExternalStore, type MutableRefObject } from 'react'
import type { Node as ProseMirrorNode } from '@tiptap/pm/model'
import type { Editor } from '@tiptap/react'

/** A heading of the open document as the file area's outline lists it. */
export type EditorOutlineEntry = {
  /** How far the entry is indented: 0 for the highest heading level the
   * document uses. */
  depth: number
  id: string
  text: string
}

export type EditorOutline = {
  /** The heading a reader is at: the one just jumped to, else the last one
   * that has reached the top of the text's window, or the first while none
   * has. */
  activeId: string | null
  entries: readonly EditorOutlineEntry[]
}

/**
 * How the open Editor hands its document's outline to the file area: the
 * Editor publishes, the outline listens. The shell only holds the channel,
 * so a heading that changes re-draws the outline and nothing else.
 */
export type EditorOutlineChannel = {
  get: () => EditorOutline | null
  /** The open Editor's way to roll its text to a heading; null while closed. */
  jumpRef: MutableRefObject<((id: string) => void) | null>
  publish: (outline: EditorOutline | null) => void
  subscribe: (listener: () => void) => () => void
}

export function createEditorOutlineChannel(): EditorOutlineChannel {
  let outline: EditorOutline | null = null
  const listeners = new Set<() => void>()
  return {
    get: () => outline,
    jumpRef: { current: null },
    publish: (next) => {
      if (next === outline) return
      outline = next
      listeners.forEach((listener) => listener())
    },
    subscribe: (listener) => {
      listeners.add(listener)
      return () => {
        listeners.delete(listener)
      }
    },
  }
}

const noOutline = () => null
const noListener = () => () => undefined

/** The outline the open Editor publishes; null while none is open, and
 * wherever the list is drawn without a browser. */
export function useEditorOutline(channel: EditorOutlineChannel | null): EditorOutline | null {
  return useSyncExternalStore(channel?.subscribe ?? noListener, channel?.get ?? noOutline, noOutline)
}

type Heading = { level: number; position: number; text: string }

/** How far below the top of the text's window a heading counts as reached. */
const REACHED_WITHIN_PX = 24
/** The air a heading keeps above itself after a jump; within what counts as
 * reached, so the heading jumped to is the one a reader is at. */
const JUMP_AIR_PX = 16
/** What a person does to move through the text by themselves. */
const OWN_MOVES = ['wheel', 'touchmove', 'keydown', 'pointerdown'] as const

/** The headings of a document in reading order; one without text is left out. */
export function headingsOf(doc: ProseMirrorNode): Heading[] {
  const headings: Heading[] = []
  doc.descendants((node, position) => {
    // No heading stands inside a paragraph: do not walk through the text.
    if (node.type.name !== 'heading') return !node.isTextblock
    const text = node.textContent.trim()
    if (text) headings.push({ level: Number(node.attrs.level) || 1, position, text })
    return false
  })
  return headings
}

/**
 * The outline's entries. They are indented from the highest level the
 * document uses, so a document that starts at its second level does not
 * hang in the air.
 */
export function outlineEntries(headings: ReadonlyArray<{ level: number; text: string }>): EditorOutlineEntry[] {
  if (headings.length === 0) return []
  const top = Math.min(...headings.map((heading) => heading.level))
  return headings.map((heading, index) => ({ depth: heading.level - top, id: outlineId(index), text: heading.text }))
}

function outlineId(index: number): string {
  return `heading-${index}`
}

function sameEntries(a: readonly EditorOutlineEntry[], b: readonly EditorOutlineEntry[]): boolean {
  return a.length === b.length && a.every((entry, index) => entry.depth === b[index].depth && entry.text === b[index].text)
}

/** The element that scrolls the text, or null when nothing does. */
function scrollerOf(element: Element): HTMLElement | null {
  for (let parent = element.parentElement; parent; parent = parent.parentElement) {
    const overflow = window.getComputedStyle(parent).overflowY
    if ((overflow === 'auto' || overflow === 'scroll') && parent.scrollHeight > parent.clientHeight) return parent
  }
  return null
}

/** The text's own element, or null while the text is not on the page (the
 * Editor exists before it is shown and after its text was taken away). */
function textOnThePage(editor: Editor): HTMLElement | null {
  if (editor.isDestroyed || !editor.isInitialized) return null
  const text = editor.view.dom
  return text.isConnected ? text : null
}

function headingElement(editor: Editor, heading: Heading | undefined): HTMLElement | null {
  if (!heading || !textOnThePage(editor)) return null
  const element = editor.view.nodeDOM(heading.position)
  return element instanceof HTMLElement ? element : null
}

/** The heading a reader is at: the last that has reached the top of the
 * text's window, or the first while none has. */
function readingAt(editor: Editor, headings: readonly Heading[]): string | null {
  if (headings.length === 0) return null
  const text = textOnThePage(editor)
  if (!text) return outlineId(0)
  const reachedAbove = (scrollerOf(text)?.getBoundingClientRect().top ?? 0) + REACHED_WITHIN_PX
  let reached = 0
  for (let index = 0; index < headings.length; index += 1) {
    const element = headingElement(editor, headings[index])
    if (!element) continue
    if (element.getBoundingClientRect().top > reachedAbove) break
    reached = index
  }
  return outlineId(reached)
}

/**
 * Publishes the outline of the document an Editor shows: its headings as
 * they change, the one a reader is at as the text scrolls, and the way to
 * jump to one. Without an Editor, or once it is gone, nothing is published.
 * The Editor's own component keeps no state for this and is not re-drawn.
 */
export function usePublishedEditorOutline(channel: EditorOutlineChannel | null, editor: Editor | null): void {
  useEffect(() => {
    if (!channel || !editor) return undefined
    let frame = 0
    let read: { doc: ProseMirrorNode; headings: Heading[] } | null = null
    let entries: readonly EditorOutlineEntry[] = []
    // A heading near the end cannot reach the top of the window. The one a
    // person jumped to stays theirs until they move through the text again.
    let jumpedTo: string | null = null

    const headings = () => {
      const doc = editor.state.doc
      if (read?.doc !== doc) read = { doc, headings: headingsOf(doc) }
      return read.headings
    }
    const refresh = () => {
      frame = 0
      if (editor.isDestroyed) return
      const next = outlineEntries(headings())
      if (!sameEntries(entries, next)) {
        entries = next
        jumpedTo = null
      }
      const activeId = jumpedTo ?? readingAt(editor, headings())
      const published = channel.get()
      if (published?.entries !== entries || published.activeId !== activeId) channel.publish({ activeId, entries })
    }
    const schedule = () => {
      if (!frame) frame = window.requestAnimationFrame(refresh)
    }
    const onTransaction = ({ transaction }: { transaction: { docChanged: boolean } }) => {
      if (transaction.docChanged) schedule()
    }
    const onOwnMove = () => {
      if (jumpedTo === null) return
      jumpedTo = null
      schedule()
    }

    channel.jumpRef.current = (id) => {
      const list = headings()
      const element = headingElement(editor, list.find((_, index) => outlineId(index) === id))
      if (!element) return
      jumpedTo = id
      const scroller = scrollerOf(element)
      if (scroller) {
        scroller.scrollTo({
          behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth',
          top: scroller.scrollTop + element.getBoundingClientRect().top - scroller.getBoundingClientRect().top - JUMP_AIR_PX,
        })
      }
      schedule()
    }
    refresh()
    editor.on('transaction', onTransaction)
    editor.on('create', schedule)
    // Whatever scrolls the text: a scroll does not bubble, so it is heard as
    // it is captured.
    document.addEventListener('scroll', schedule, true)
    window.addEventListener('resize', schedule)
    OWN_MOVES.forEach((move) => document.addEventListener(move, onOwnMove, { capture: true, passive: true }))
    return () => {
      window.cancelAnimationFrame(frame)
      editor.off('transaction', onTransaction)
      editor.off('create', schedule)
      document.removeEventListener('scroll', schedule, true)
      window.removeEventListener('resize', schedule)
      OWN_MOVES.forEach((move) => document.removeEventListener(move, onOwnMove, true))
      channel.jumpRef.current = null
      channel.publish(null)
    }
  }, [channel, editor])
}
