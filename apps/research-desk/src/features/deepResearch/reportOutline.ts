import { useCallback, useEffect, useMemo, useRef, useState, type RefObject } from 'react'

/** One heading of a report as its outline lists it. */
export type OutlineEntry = {
  element: HTMLElement
  level: 2 | 3
  text: string
}

/** How far below the top of the scroller a heading counts as being read:
 * just past where a heading the outline jumps to comes to rest
 * (deepResearch.css, its scroll margin), so the heading below it is not yet. */
const READ_LINE_PX = 32

/**
 * The outline of a report drawn in `body`: its second and third level
 * headings, and the one being read, the last whose top has passed a line a
 * little below the top of `scroller`. It follows the report as it is drawn
 * again (`markdown`), and the reading as the page scrolls. A heading near the
 * report's end never reaches the line: chosen in the outline, it stays the
 * one being read while the page rests at its end.
 */
export function useReportOutline(
  body: RefObject<HTMLElement | null>,
  scroller: RefObject<HTMLElement | null>,
  markdown: string | undefined,
): {
  current: number
  entries: OutlineEntry[]
  focusChosen: () => void
  goTo: (index: number) => void
  /** For each heading the section it belongs to: the index of the second
   * level heading it stands under or is (-1 before the first). */
  sections: number[]
} {
  const [entries, setEntries] = useState<OutlineEntry[]>([])
  const [current, setCurrent] = useState(0)
  const chosen = useRef<number | null>(null)

  useEffect(() => {
    const node = body.current
    if (!node) {
      setEntries([])
      return undefined
    }
    const collect = () => {
      const headings = [...node.querySelectorAll<HTMLElement>('h2, h3')]
      setEntries(headings.map((element): OutlineEntry => ({
        element,
        level: element.tagName === 'H2' ? 2 : 3,
        text: element.textContent?.trim() ?? '',
      })).filter((entry) => entry.text !== ''))
    }
    collect()
    // The renderer may draw parts of the report later (diagrams, formulas).
    const observer = new MutationObserver(collect)
    observer.observe(node, { childList: true, subtree: true })
    return () => observer.disconnect()
  }, [body, markdown])

  useEffect(() => {
    const node = scroller.current
    if (!node || entries.length === 0) return undefined
    const follow = () => {
      const line = node.getBoundingClientRect().top + READ_LINE_PX
      let reading = 0
      entries.forEach((entry, index) => {
        if (entry.element.getBoundingClientRect().top <= line) reading = index
      })
      const atEnd = node.scrollTop + node.clientHeight >= node.scrollHeight - 2
      if (atEnd && chosen.current !== null && chosen.current > reading) reading = chosen.current
      setCurrent(reading)
    }
    follow()
    node.addEventListener('scroll', follow, { passive: true })
    return () => node.removeEventListener('scroll', follow)
  }, [entries, scroller])

  const goTo = useCallback((index: number) => {
    const entry = entries[index]
    if (!entry) return
    chosen.current = index
    const reduce = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
    entry.element.scrollIntoView({ behavior: reduce ? 'auto' : 'smooth', block: 'start' })
    // The keyboard goes along to the chosen section, so the next Tab starts
    // there. A menu that chose it gives the focus back as it closes; it hands
    // it on with `focusChosen` instead.
    if (!entry.element.hasAttribute('tabindex')) entry.element.tabIndex = -1
    entry.element.focus({ preventScroll: true })
  }, [entries])

  /** Puts the keyboard on the heading chosen last, as a menu closes. */
  const focusChosen = useCallback(() => {
    const entry = chosen.current === null ? undefined : entries[chosen.current]
    entry?.element.focus({ preventScroll: true })
  }, [entries])

  const sections = useMemo(() => {
    let section = -1
    return entries.map((entry, index) => {
      if (entry.level === 2) section = index
      return section
    })
  }, [entries])

  return { current, entries, focusChosen, goTo, sections }
}
