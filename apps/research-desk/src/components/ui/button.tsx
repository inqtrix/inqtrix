import * as React from "react"
import { Slot } from "@radix-ui/react-slot"
import { cva, type VariantProps } from "class-variance-authority"

import { cn } from "@/lib/utils"

/**
 * The button of the app. Its look has one home here: three heights of the
 * compact density (`sm` 26 px, default 30 px, `lg` 34 px, `icon` a 26 px
 * square), flat at rest, a label in the weight of a control (500).
 *
 * - `default` is the one main action of a view, in the brand colour.
 * - `outline` is a second action: a hairline on the card's ground.
 * - `ghost` is a quiet action or an icon button: muted until the pointer or
 *   the keyboard reaches it.
 * - `destructive` deletes; `link` reads as a link in running text.
 *
 * A button with nothing to do right now that must keep the focus (the save of
 * what is saved) says so with `aria-disabled`: it looks like a disabled one
 * and stays a stop for the keyboard; whoever sets it ignores the click.
 */
const buttonVariants = cva(
  "inline-flex items-center justify-center gap-1.5 whitespace-nowrap rounded-md transition-colors inqtrix-focus disabled:pointer-events-none disabled:opacity-50 aria-disabled:pointer-events-none aria-disabled:opacity-50 [&_svg]:pointer-events-none [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        default: "bg-brand text-brand-foreground hover:bg-brand/90",
        destructive:
          "bg-destructive text-destructive-foreground hover:bg-destructive/90",
        outline: "border border-border bg-card text-foreground hover:bg-accent",
        secondary:
          "bg-secondary text-secondary-foreground hover:bg-secondary/80",
        ghost: "text-muted-foreground hover:bg-accent hover:text-foreground",
        link: "text-brand underline-offset-4 hover:underline",
      },
      size: {
        default: "h-control px-3 t-list",
        sm: "h-control-sm px-2 t-label",
        lg: "h-control-lg px-4 t-list",
        icon: "h-control-sm w-control-sm px-0",
      },
    },
    defaultVariants: {
      variant: "default",
      size: "default",
    },
  }
)

export interface ButtonProps
  extends React.ButtonHTMLAttributes<HTMLButtonElement>,
    VariantProps<typeof buttonVariants> {
  asChild?: boolean
}

const Button = React.forwardRef<HTMLButtonElement, ButtonProps>(
  ({ className, variant, size, asChild = false, ...props }, ref) => {
    const Comp = asChild ? Slot : "button"
    return (
      <Comp
        className={cn(buttonVariants({ variant, size, className }))}
        ref={ref}
        {...props}
      />
    )
  }
)
Button.displayName = "Button"

export { Button, buttonVariants }
