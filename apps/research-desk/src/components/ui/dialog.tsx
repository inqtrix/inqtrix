import type { ReactNode } from 'react'
import * as React from 'react'
import { createPortal } from 'react-dom'

import { X } from '@/components/icons'
import { useModalFocusTrap } from '@/components/ui/use-modal-focus-trap'
import { cn } from '@/lib/utils'

type DialogProps = {
  contentClassName?: string
  contentProps?: Omit<React.ComponentPropsWithoutRef<'div'>, 'children' | 'className'>
  /** What the dialog holds below its title. A question that needs no more
   * than its title, its description and its buttons has none. */
  children?: ReactNode
  className?: string
  /** Localised name of the close button. */
  closeLabel: string
  description?: ReactNode
  /** When false, overlay-click and Esc do NOT close (e.g. mid-submit). */
  dismissable?: boolean
  footer?: ReactNode
  /** What takes the focus when the dialog opens, such as its one field; by
   * default its first control. */
  initialFocusRef?: React.RefObject<HTMLElement | null>
  onClose: () => void
  open: boolean
  /** Where the focus goes when the dialog closes; by default the element
   * focused when it opened. Name one when that element may be gone by then. */
  returnFocusTarget?: HTMLElement | null
  title: ReactNode
}

/**
 * Hand-built modal dialog. It lies over the app like a window and takes the
 * window's radius and shadow (`rounded-window`, `shadow-window`); modelled on
 * the share dialog but extracted as the shared primitive.
 * Accessibility: focus moves into the panel on open and is trapped
 * with Tab/Shift+Tab, Esc closes (when dismissable), and focus returns to
 * the previously-focused element on unmount. Wrap the children in a
 * `<form>` to get Enter-to-submit. Renders nothing when `open` is false.
 */
export function Dialog({
  children,
  className,
  closeLabel,
  contentClassName,
  contentProps,
  description,
  dismissable = true,
  footer,
  initialFocusRef,
  onClose,
  open,
  returnFocusTarget,
  title,
}: DialogProps) {
  const panelRef = React.useRef<HTMLDivElement>(null)
  const titleId = React.useId()
  useModalFocusTrap({ dismissable, initialFocusRef, onClose, open, panelRef, returnFocusTarget })

  if (!open) return null
  // Without content there is no body: the buttons follow the title, under
  // the one line that closes the head.
  const hasBody = children !== undefined && children !== null && children !== false
  return createPortal((
    <div
      className="fixed inset-0 z-(--layer-overlay) flex items-start justify-center overflow-y-auto px-4 py-8 inqtrix-veil"
      onMouseDown={(event) => {
        if (dismissable && event.target === event.currentTarget) onClose()
      }}
    >
      <section
        aria-labelledby={titleId}
        aria-modal="true"
        className={cn(
          'w-full max-w-lg overflow-hidden rounded-window border border-border bg-background shadow-window',
          className,
        )}
        ref={panelRef}
        role="dialog"
        tabIndex={-1}
      >
        <div className="flex items-start justify-between gap-3 border-b border-border px-4 py-3">
          <div className="min-w-0">
            <h2 className="t-section truncate text-foreground" id={titleId}>
              {title}
            </h2>
            {description ? (
              <p className="t-meta text-muted-foreground">{description}</p>
            ) : null}
          </div>
          <button
            aria-label={closeLabel}
            className="flex size-control-sm shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-surface hover:text-foreground inqtrix-focus"
            onClick={onClose}
            type="button"
          >
            <X className="icon-sm" />
          </button>
        </div>
        {hasBody ? (
          <div {...contentProps} className={cn('px-4 py-4', contentClassName)} data-dialog-body>{children}</div>
        ) : null}
        {footer ? (
          <div
            className={cn('flex items-center justify-end gap-2 px-4 py-3', hasBody && 'border-t border-border')}
            data-dialog-foot
          >
            {footer}
          </div>
        ) : null}
      </section>
    </div>
  ), document.body)
}
