import { cn } from '@/lib/utils'

export type StatusTone =
  | 'brand'
  | 'neutral'
  | 'success'
  | 'warning'
  | 'destructive'

/** A short label on a pale ground: for what marks a thing, such as the kind
 * of data a window shows. A state is a `State` (`state.tsx`), not a label. */
export function StatusBadge({
  className,
  density = 'default',
  label,
  tone,
}: {
  className?: string
  density?: 'default' | 'table'
  label: string
  tone: StatusTone
}) {
  return (
    <span
      className={cn(
        'inline-flex shrink-0 items-center rounded-md border',
        density === 'default' && 'h-7 px-2 text-xs font-semibold',
        density === 'table' && 'h-5 px-1.5 t-hint font-medium',
        tone === 'brand' && 'border-brand/25 bg-brand-subtle text-brand',
        tone === 'neutral' && 'border-border bg-background text-muted-foreground',
        tone === 'success' && 'border-success/20 bg-success-subtle text-success',
        tone === 'warning' && 'border-warning/25 bg-warning/10 text-warning',
        tone === 'destructive' &&
          'border-destructive/25 bg-destructive/10 text-destructive',
        className,
      )}
    >
      {label}
    </span>
  )
}
