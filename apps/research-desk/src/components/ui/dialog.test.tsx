import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { Dialog } from './dialog'

// The portal target does not exist in this DOM-less lane; the panel renders in place.
vi.mock('react-dom', async (original) => ({
  ...await original<typeof import('react-dom')>(),
  createPortal: (node: unknown) => node,
}))

afterEach(() => {
  vi.unstubAllGlobals()
})

function closeButtonName(props: { closeLabel?: string }): string | null {
  vi.stubGlobal('document', { body: {} })
  const html = renderToStaticMarkup(
    <Dialog {...props as { closeLabel: string }} onClose={() => undefined} open title="Titel">Inhalt</Dialog>,
  )
  return html.match(/<button aria-label="([^"]*)"/)?.[1] ?? null
}

describe('Dialog body', () => {
  const render = (children?: ReactNode) => {
    vi.stubGlobal('document', { body: {} })
    return renderToStaticMarkup(
      <Dialog
        closeLabel="Schließen"
        description="Was verschwindet."
        footer={<button type="button">Löschen</button>}
        onClose={() => undefined}
        open
        title="Löschen?"
      >
        {children}
      </Dialog>,
    )
  }
  const footClass = (html: string) => html.match(/<div class="([^"]*)" data-dialog-foot/)?.[1] ?? null

  it('has none where a question holds no more than its title and its buttons', () => {
    for (const nothing of [undefined, null, false]) {
      const html = render(nothing)
      expect(html).not.toContain('data-dialog-body')
      // One line closes the head; the buttons need no second one above them.
      expect(footClass(html)).not.toBeNull()
      expect(footClass(html)).not.toContain('border-t')
    }
  })

  it('holds what the dialog is given, with a line above the buttons', () => {
    const html = render(<p>Inhalt</p>)
    expect(html).toContain('data-dialog-body')
    expect(html).toContain('<p>Inhalt</p>')
    expect(footClass(html)).toContain('border-t')
  })
})

describe('Dialog close button', () => {
  it('carries the name the caller gives it', () => {
    expect(closeButtonName({ closeLabel: 'Schließen' })).toBe('Schließen')
  })

  it('has no name of its own in one language', () => {
    // A default read "Close" to screen readers in a German session.
    expect(closeButtonName({})).toBeNull()
  })
})
