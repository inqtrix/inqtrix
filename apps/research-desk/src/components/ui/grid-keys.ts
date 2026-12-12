import type { KeyboardEvent } from 'react'

/** Two boxes stand in one row when their tops are this close, in px. */
const SAME_ROW_PX = 4

/**
 * The arrow keys for a gallery: left and right move to the neighbouring
 * card, up and down to the card above or below, whichever stands nearest in
 * that row; Home and End reach the first and the last. One card is the
 * gallery's stop for Tab (`tabIndex` 0), the others are reached with the
 * arrows. Put the handler on the element around the cards and say how to
 * find them.
 */
export function gridKeyHandler(selector: string) {
  return (event: KeyboardEvent<HTMLElement>) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
    const from = event.target instanceof HTMLElement ? event.target.closest<HTMLElement>(selector) : null
    if (!from) return
    const cards = [...event.currentTarget.querySelectorAll<HTMLElement>(selector)]
    const at = cards.indexOf(from)
    const next = event.key === 'ArrowRight'
      ? cards[at + 1]
      : event.key === 'ArrowLeft'
        ? cards[at - 1]
        : event.key === 'Home'
          ? cards[0]
          : event.key === 'End'
            ? cards[cards.length - 1]
            : event.key === 'ArrowDown' || event.key === 'ArrowUp'
              ? inTheNextRow(cards, from, event.key === 'ArrowDown' ? 1 : -1)
              : undefined
    if (next === undefined) return
    event.preventDefault()
    if (next !== from) next.focus()
  }
}

/** The card of the next row (down) or the row before (up) whose middle is
 * nearest to this card's; the card itself when there is no such row. */
function inTheNextRow(cards: HTMLElement[], from: HTMLElement, direction: 1 | -1): HTMLElement {
  const here = from.getBoundingClientRect()
  const middle = here.left + here.width / 2
  const beyond = cards
    .map((card) => ({ box: card.getBoundingClientRect(), card }))
    .filter(({ box }) => (direction === 1 ? box.top - here.top > SAME_ROW_PX : here.top - box.top > SAME_ROW_PX))
  if (beyond.length === 0) return from
  const rowTop = direction === 1
    ? Math.min(...beyond.map(({ box }) => box.top))
    : Math.max(...beyond.map(({ box }) => box.top))
  const row = beyond.filter(({ box }) => Math.abs(box.top - rowTop) <= SAME_ROW_PX)
  return row.reduce((best, candidate) => (
    Math.abs(candidate.box.left + candidate.box.width / 2 - middle) < Math.abs(best.box.left + best.box.width / 2 - middle)
      ? candidate
      : best
  )).card
}
