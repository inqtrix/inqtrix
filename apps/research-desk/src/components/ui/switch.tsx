import * as React from "react"
import * as SwitchPrimitives from "@radix-ui/react-switch"

import { cn } from "@/lib/utils"

type SwitchDensity = 'default' | 'table'

/** On is the brand colour, off the colour of a field's border, which stays
 * visible against the page (3:1) in every theme. Flat: the thumb carries
 * the only shadow. */
const switchRootDensityClasses: Record<SwitchDensity, string> = {
  default:
    'h-4.5 w-7.5 border-2 data-[state=checked]:bg-brand data-[state=unchecked]:bg-input',
  table:
    'h-4 w-7 border data-[state=checked]:bg-brand data-[state=unchecked]:bg-input',
}

const switchThumbDensityClasses: Record<SwitchDensity, string> = {
  default: 'h-3.5 w-3.5 shadow-sm data-[state=checked]:translate-x-3',
  table: 'h-3 w-3 shadow-sm data-[state=checked]:translate-x-3',
}

type SwitchProps = React.ComponentPropsWithoutRef<
  typeof SwitchPrimitives.Root
> & {
  density?: SwitchDensity
}

const Switch = React.forwardRef<
  React.ElementRef<typeof SwitchPrimitives.Root>,
  SwitchProps
>(({ className, density = 'default', ...props }, ref) => (
  <SwitchPrimitives.Root
    className={cn(
      "peer inline-flex shrink-0 cursor-pointer items-center rounded-full border-transparent transition-colors inqtrix-focus disabled:cursor-not-allowed disabled:opacity-50",
      switchRootDensityClasses[density],
      className
    )}
    {...props}
    ref={ref}
  >
    <SwitchPrimitives.Thumb
      className={cn(
        "pointer-events-none block rounded-full bg-background ring-0 transition-transform data-[state=unchecked]:translate-x-0",
        switchThumbDensityClasses[density],
      )}
    />
  </SwitchPrimitives.Root>
))
Switch.displayName = SwitchPrimitives.Root.displayName

export { Switch }
