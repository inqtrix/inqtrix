import * as React from 'react'

import { resizeHandleClassName } from '@/components/ui/resizable'
import { cn } from '@/lib/utils'

/** One arrow key moves an edge by one rem. */
const STEP_REM = 1

/** The size of one rem in pixels, so a width follows the type size. */
export function rootFontSize(): number {
  return Number.parseFloat(window.getComputedStyle(document.documentElement).fontSize) || 16
}

/** A width within its limits, on whole pixels of the default type size. */
export function clampPanelWidth(rem: number, min: number, max: number): number {
  return Math.min(max, Math.max(min, Math.round(rem * 16) / 16))
}

/** The width a person last gave a panel, in rem, or null for its default. */
export function readPanelWidth(key: string, min: number, max: number): number | null {
  try {
    const stored = window.localStorage.getItem(key)
    const rem = stored === null ? Number.NaN : Number(stored)
    return Number.isFinite(rem) && rem > 0 ? clampPanelWidth(rem, min, max) : null
  } catch {
    return null
  }
}

/** Keeps a panel's width for the next visit; null returns it to its default. */
export function storePanelWidth(key: string, rem: number | null) {
  try {
    if (rem === null) window.localStorage.removeItem(key)
    else window.localStorage.setItem(key, String(rem))
  } catch {
    // Without storage the panel returns to its default width on the next visit.
  }
}

type PanelEdgeProps = Omit<React.ComponentPropsWithoutRef<'div'>, 'onChange'> & {
  /** The id of the panel whose width the edge sets. */
  controls: string
  label: string
  /** The widest and the narrowest the panel may be pulled, in rem. */
  max: number
  min: number
  onChange: (rem: number) => void
  /** A double click: back to the panel's default width. */
  onReset: () => void
  onResizing: (resizing: boolean) => void
  panelRef: React.RefObject<HTMLElement | null>
  resizing: boolean
  /** Where the panel lies. A panel at the `start` grows as its edge moves to
   * the right, a panel at the `end` as its edge moves to the left. */
  side: 'end' | 'start'
  /** The panel's width now, in rem. */
  width: number
}

/**
 * The edge of a panel that a person sets the width of, drawn like the app's
 * split handles: drag it, or move it with the arrow keys (Home and End for
 * the narrowest and the widest); a double click returns to the default
 * width. Whoever uses it keeps the width and says where it is stored.
 */
export function PanelEdge({
  className,
  controls,
  label,
  max,
  min,
  onChange,
  onReset,
  onResizing,
  panelRef,
  resizing,
  side,
  width,
  ...props
}: PanelEdgeProps) {
  const dragRef = React.useRef<{ pointerId: number; remPx: number; startRem: number; startX: number } | null>(null)
  const towardsWider = side === 'start' ? 1 : -1
  const end = (event: React.PointerEvent<HTMLDivElement>) => {
    if (dragRef.current?.pointerId !== event.pointerId) return
    dragRef.current = null
    onResizing(false)
  }
  return (
    <div
      aria-controls={controls}
      aria-label={label}
      aria-orientation="vertical"
      aria-valuemax={max}
      aria-valuemin={min}
      aria-valuenow={width > 0 ? width : undefined}
      className={cn(resizeHandleClassName('horizontal'), className)}
      data-separator={resizing ? 'drag' : undefined}
      onDoubleClick={onReset}
      onKeyDown={(event) => {
        const next = event.key === 'ArrowLeft'
          ? width - towardsWider * STEP_REM
          : event.key === 'ArrowRight'
            ? width + towardsWider * STEP_REM
            : event.key === 'Home'
              ? min
              : event.key === 'End' ? max : null
        if (next === null) return
        event.preventDefault()
        onChange(clampPanelWidth(next, min, max))
      }}
      onLostPointerCapture={end}
      onPointerCancel={end}
      onPointerDown={(event) => {
        const panel = panelRef.current
        if (event.button !== 0 || !panel) return
        // No text selection and no focus ring from a drag.
        event.preventDefault()
        const remPx = rootFontSize()
        dragRef.current = {
          pointerId: event.pointerId,
          remPx,
          startRem: panel.getBoundingClientRect().width / remPx,
          startX: event.clientX,
        }
        event.currentTarget.setPointerCapture(event.pointerId)
        onResizing(true)
      }}
      onPointerMove={(event) => {
        const drag = dragRef.current
        if (!drag || drag.pointerId !== event.pointerId) return
        const pulled = towardsWider * (event.clientX - drag.startX) / drag.remPx
        onChange(clampPanelWidth(drag.startRem + pulled, min, max))
      }}
      onPointerUp={end}
      role="separator"
      tabIndex={0}
      {...props}
    />
  )
}
