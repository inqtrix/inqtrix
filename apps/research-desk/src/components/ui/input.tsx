import * as React from 'react'

import { cn } from '@/lib/utils'

/**
 * Single-line text input: the height of a control in the content (30 px),
 * operating text (13 px), flat on the card's ground. Focus shows as the
 * ring's colour on the border and a soft halo. A toolbar row passes
 * `className="h-control-sm"`.
 */
const Input = React.forwardRef<HTMLInputElement, React.ComponentProps<'input'>>(
  ({ className, type, ...props }, ref) => (
    <input
      className={cn(
        'flex h-control w-full rounded-md border border-input bg-card px-2.5 t-list-regular transition-[border-color,box-shadow] placeholder:text-muted-foreground focus-visible:border-ring focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/25 disabled:cursor-not-allowed disabled:opacity-50 aria-[invalid=true]:border-destructive/50 aria-[invalid=true]:focus-visible:ring-destructive/35',
        className,
      )}
      ref={ref}
      type={type}
      {...props}
    />
  ),
)
Input.displayName = 'Input'

export { Input }
