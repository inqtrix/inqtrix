import type { ComponentPropsWithoutRef } from 'react'

import { cn } from '@/lib/utils'

export type StateTone = 'attention' | 'done' | 'running'

/**
 * The state a thing is in: a dot and a word (`state.css`). Green where it
 * works, yellow where it needs attention, the brand's colour and a slow pulse
 * while something runs; without a tone it rests, grey and quiet. The word
 * takes the colour of the text where the state says something. In a line of
 * facts, such as the head of a sheet, it takes their smaller size (`meta`).
 */
export function State({
  children,
  className,
  size = 'list',
  tone,
  ...props
}: ComponentPropsWithoutRef<'span'> & { size?: 'list' | 'meta'; tone?: StateTone }) {
  return (
    <span
      className={cn(
        'inqtrix-state',
        size === 'meta' ? 't-meta' : 't-list-regular',
        tone ? 'text-foreground' : 'text-muted-foreground',
        className,
      )}
      data-state-tone={tone}
      {...props}
    >
      {children}
    </span>
  )
}
