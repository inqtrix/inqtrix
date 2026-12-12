import type { ReactNode } from 'react'
import { findFirstMatchingTarget, type HighlightRange } from './highlight'

/**
 * Render a cited excerpt with the quoted span(s) strongly highlighted inside the
 * surrounding chunk context — the two-level "passage-in-context" highlight. The
 * SAME markup/colour is reused by the source panel's "Beleg" tab and the answer
 * card's hover preview, so a citation looks identical wherever it appears.
 */
export function HighlightedExcerpt({ ranges, text }: { ranges: HighlightRange[]; text: string }) {
  if (ranges.length === 0) return <>{text}</>
  const sorted = [...ranges].sort((a, b) => a.start - b.start)
  const parts: ReactNode[] = []
  let cursor = 0
  sorted.forEach((range, index) => {
    if (range.start > cursor) {
      parts.push(<span key={`c${index}`}>{text.slice(cursor, range.start)}</span>)
    }
    parts.push(
      <mark
        key={`m${index}`}
        className="rounded bg-brand/20 px-0.5 font-medium text-foreground ring-1 ring-brand/30"
      >
        {text.slice(range.start, range.end)}
      </mark>,
    )
    cursor = range.end
  })
  if (cursor < text.length) parts.push(<span key="tail">{text.slice(cursor)}</span>)
  return <>{parts}</>
}

/** The highlight ranges for the cited span within an excerpt (the grounding
 * quote first, then any other targets). Empty when nothing matches verbatim. */
export function excerptHighlightRanges(
  excerpt: string,
  highlightTargets: string[],
): HighlightRange[] {
  if (!excerpt) return []
  return findFirstMatchingTarget(excerpt, highlightTargets)
}
