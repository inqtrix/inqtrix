import type { ComponentPropsWithoutRef, CSSProperties } from 'react'

import { cn } from '@/lib/utils'

/** `progress`: how far a job has come, in the brand's colour. The others are
 * the bands of a share of a limit on a neutral track: room left (`ok`), from
 * three quarters (`warning`), from nine tenths (`critical`), or no limit to
 * measure against (`unknown`, the empty track). */
export type MeterTone = 'progress' | 'ok' | 'warning' | 'critical' | 'unknown'

/** How much of something is done or used: a hairline track and the share on
 * it. It only shows; the words beside it say the amount. */
export function Meter({
  className,
  share,
  style,
  tone = 'progress',
  ...props
}: Omit<ComponentPropsWithoutRef<'span'>, 'children'> & { share: number; tone?: MeterTone }) {
  return (
    <span
      aria-hidden
      className={cn('inqtrix-meter', className)}
      data-tone={tone}
      style={{ ...style, '--meter-share': String(Math.max(0, Math.min(1, share))) } as CSSProperties}
      {...props}
    />
  )
}
