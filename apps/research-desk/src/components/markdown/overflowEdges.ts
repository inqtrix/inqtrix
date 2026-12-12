import { useLayoutEffect, useState, type RefObject } from 'react'

/** Whether a sideways scroller holds more than it shows before its start
 * and after its end. */
export type OverflowEdges = { end: boolean; start: boolean }

const NONE: OverflowEdges = { end: false, start: false }

/**
 * Where a scroller goes on, read from its measures. Less than a pixel is
 * no more: browsers round the measures of a scroller that fits exactly.
 */
export function overflowEdges(measures: { clientWidth: number; scrollLeft: number; scrollWidth: number }): OverflowEdges {
  return {
    end: measures.scrollWidth - measures.clientWidth - measures.scrollLeft >= 1,
    start: measures.scrollLeft >= 1,
  }
}

/**
 * Follows a scroller: on scrolling, and whenever it or its content changes
 * size. Returns the same object while nothing changes, so a reader renders
 * only when an edge does. A scroller that appears only later (a diagram
 * once it is drawn) passes what it shows as `content`, so that the hook
 * finds it then.
 */
export function useOverflowEdges(ref: RefObject<HTMLElement | null>, content?: unknown): OverflowEdges {
  const [edges, setEdges] = useState<OverflowEdges>(NONE)
  useLayoutEffect(() => {
    const element = ref.current
    if (!element) return undefined
    const measure = () => {
      const next = overflowEdges(element)
      setEdges((current) => (current.start === next.start && current.end === next.end ? current : next))
    }
    measure()
    element.addEventListener('scroll', measure, { passive: true })
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure)
    observer?.observe(element)
    if (element.firstElementChild) observer?.observe(element.firstElementChild)
    return () => {
      element.removeEventListener('scroll', measure)
      observer?.disconnect()
    }
  }, [ref, content])
  return edges
}
