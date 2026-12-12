import { useContext, useEffect, useRef, useState, type KeyboardEvent } from 'react'

import { ChevronRight } from '@/components/icons'
import { ScrollArea } from '@/components/ui/scroll-area'
import { cn } from '@/lib/utils'

import type { EditorCopy } from './editorCopy'
import { EditorListBridgeContext } from './editorListBridge'
import { useEditorOutline } from './editorOutline'

const OUTLINE_COLLAPSED_KEY = 'inqtrix.researchDesk.editorOutlineCollapsed'

const WALKING_KEYS = ['ArrowDown', 'ArrowUp', 'End', 'Home']

function readOutlineCollapsed(): boolean {
  try {
    return window.localStorage.getItem(OUTLINE_COLLAPSED_KEY) === '1'
  } catch {
    return false
  }
}

function storeOutlineCollapsed(collapsed: boolean) {
  try {
    if (collapsed) window.localStorage.setItem(OUTLINE_COLLAPSED_KEY, '1')
    else window.localStorage.removeItem(OUTLINE_COLLAPSED_KEY)
  } catch {
    // Without storage the outline is open again on the next visit.
  }
}

/**
 * The outline of the open document at the foot of the file area: its
 * headings, indented by level. A click rolls the text to one, and the
 * heading a reader is at is marked. The outline folds away and the browser
 * keeps that. While no document's text is open there is no outline.
 */
export function EditorOutlineSection({
  copy,
  onJump,
}: {
  copy: EditorCopy
  /** After the text was rolled to a heading. */
  onJump?: () => void
}) {
  const channel = useContext(EditorListBridgeContext)?.outline ?? null
  const outline = useEditorOutline(channel)
  const [collapsed, setCollapsed] = useState(readOutlineCollapsed)
  const listRef = useRef<HTMLUListElement>(null)
  const readingAt = outline?.activeId ?? null
  // A long outline follows the reader: the marked heading stays in sight,
  // unless the pointer is in the outline, where the person is looking around.
  useEffect(() => {
    const list = listRef.current
    if (!list || !readingAt || list.matches(':hover')) return
    list.querySelector('[aria-current="location"]')?.scrollIntoView({ block: 'nearest' })
  }, [collapsed, readingAt])
  if (!outline) return null

  const toggle = () => {
    setCollapsed(!collapsed)
    storeOutlineCollapsed(!collapsed)
  }
  const walk = (event: KeyboardEvent<HTMLUListElement>) => {
    if (!WALKING_KEYS.includes(event.key)) return
    const rows = [...event.currentTarget.querySelectorAll<HTMLElement>('[data-editor-outline-entry]')]
    const index = rows.findIndex((row) => row === document.activeElement)
    if (index < 0) return
    event.preventDefault()
    const target = event.key === 'ArrowDown' ? rows[index + 1]
      : event.key === 'ArrowUp' ? rows[index - 1]
      : event.key === 'Home' ? rows[0]
      : rows[rows.length - 1]
    target?.focus()
  }

  return (
    <section
      aria-label={copy.outline}
      className="flex max-h-[38%] min-h-0 shrink-0 flex-col border-t border-border"
      data-editor-outline
    >
      <button
        aria-expanded={!collapsed}
        className="flex h-control-sm shrink-0 items-center gap-1 px-3 text-left t-caption text-muted-foreground hover:text-foreground inqtrix-focus-inset"
        data-editor-outline-toggle
        onClick={toggle}
        type="button"
      >
        {copy.outline}
        <ChevronRight
          aria-hidden="true"
          className={cn('icon-xs [transition:rotate_var(--motion-control)]', !collapsed && 'rotate-90')}
        />
      </button>
      {collapsed ? null : outline.entries.length === 0 ? (
        <p
          className="flex min-h-control-sm shrink-0 items-center px-3 pb-2 t-meta text-muted-foreground"
          data-editor-outline-empty
        >
          {copy.noHeadings}
        </p>
      ) : (
        <ScrollArea className="min-h-0 flex-1">
          <ul className="px-2 pb-2" onKeyDown={walk} ref={listRef}>
            {outline.entries.map((entry) => {
              const reading = entry.id === outline.activeId
              return (
                <li key={entry.id}>
                  <button
                    aria-current={reading ? 'location' : undefined}
                    className={cn(
                      'flex min-h-control-sm w-full min-w-0 items-center rounded-md pr-2 text-left hover:bg-accent hover:text-foreground inqtrix-focus',
                      reading ? 't-list text-foreground' : 't-list-regular text-muted-foreground',
                    )}
                    data-editor-outline-entry
                    onClick={() => {
                      channel?.jumpRef.current?.(entry.id)
                      onJump?.()
                    }}
                    style={{ paddingInlineStart: `${0.25 + entry.depth * 0.75}rem` }}
                    title={entry.text}
                    type="button"
                  >
                    <span className="min-w-0 truncate">{entry.text}</span>
                  </button>
                </li>
              )
            })}
          </ul>
        </ScrollArea>
      )}
    </section>
  )
}
