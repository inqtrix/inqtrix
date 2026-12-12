import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { SelectionBar, SelectionBarAction } from './selection-bar'

// The question: does the bar say how much is checked, and does each action
// carry its word in a part of its own, so that a narrow place can show the
// sign alone and the word stays the action's name?

const bar = (open = true) => renderToStaticMarkup(
  <SelectionBar clearLabel="Auswahl aufheben" label="2 ausgewählt" onClear={() => undefined} open={open}>
    <SelectionBarAction data-move>
      <svg aria-hidden data-sign />
      Verschieben
    </SelectionBarAction>
  </SelectionBar>,
)

describe('the selection bar', () => {
  it('says how much is checked, as its name and in view, and gives the selection up at its end', () => {
    const markup = bar()
    expect(markup).toMatch(/role="toolbar"/)
    expect(markup).toContain('aria-label="2 ausgewählt"')
    expect(markup).toMatch(/data-selection-count="true">2 ausgewählt</)
    expect(markup).toMatch(/<button aria-label="Auswahl aufheben"[^>]*data-selection-clear="true"/)
    expect(markup.indexOf('data-move')).toBeLessThan(markup.indexOf('data-selection-clear'))
  })

  it('is not there while nothing is checked', () => {
    expect(bar(false)).toBe('')
  })

  it('carries the word of an action in a part of its own, beside its sign', () => {
    const action = /<button[^>]*data-move[^>]*>(.*?)<\/button>/.exec(bar())![1]
    expect(action).toBe('<svg aria-hidden="true" data-sign="true"></svg><span data-selection-word="true">Verschieben</span>')
  })

  it('leaves what is no word as it is', () => {
    const markup = renderToStaticMarkup(
      <SelectionBarAction>
        <svg aria-hidden />
        <b>Fett</b>
      </SelectionBarAction>,
    )
    expect(markup).not.toContain('data-selection-word')
    expect(markup).toContain('<b>Fett</b>')
    expect(markup).toContain('type="button"')
  })
})
