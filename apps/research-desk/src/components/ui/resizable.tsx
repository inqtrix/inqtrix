import * as ResizablePrimitive from "react-resizable-panels"

import { cn } from "@/lib/utils"

const ResizablePanelGroup = ({
  className,
  ...props
}: React.ComponentProps<typeof ResizablePrimitive.Group>) => (
  <ResizablePrimitive.Group
    className={cn(
      "flex h-full min-h-0 w-full min-w-0 overflow-hidden data-[panel-group-direction=vertical]:flex-col",
      className
    )}
    {...props}
  />
)

const ResizablePanel = ({
  className,
  ...props
}: React.ComponentProps<typeof ResizablePrimitive.Panel>) => (
  <ResizablePrimitive.Panel
    className={cn(
      "min-h-0 min-w-0 !overflow-hidden",
      className
    )}
    {...props}
  />
)

/**
 * Minimalist split divider: a 1px hairline seam (so an adjacent panel reads as
 * attached, not as a floating window) with a wide transparent hit area for a
 * comfortable drag target. The line stays quiet at rest and only brightens on
 * hover, then turns to the brand colour while dragging (`data-separator` is the
 * state hook react-resizable-panels sets: inactive | hover | drag). No grip
 * pill — the affordance is the cursor plus the subtle highlight. `horizontal`
 * (side-by-side panels) is a vertical seam with col-resize; `vertical`
 * (stacked panels) a horizontal seam with row-resize. Shared by every split
 * and by the frame's sidebar edge, so all of them feel identical.
 */
function resizeHandleClassName(orientation: "horizontal" | "vertical") {
  return cn(
    "relative shrink-0 bg-border transition-colors duration-150",
    "hover:bg-foreground/20 data-[separator=hover]:bg-foreground/20 data-[separator=drag]:bg-brand",
    "inqtrix-focus",
    orientation === "vertical"
      ? "h-px cursor-row-resize after:absolute after:inset-x-0 after:top-1/2 after:h-4 after:-translate-y-1/2"
      : "w-px cursor-col-resize after:absolute after:inset-y-0 after:left-1/2 after:w-4 after:-translate-x-1/2",
  )
}

const ResizableHandle = ({
  className,
  orientation = "horizontal",
  ...props
}: React.ComponentProps<typeof ResizablePrimitive.Separator> & {
  /** Match the parent `ResizablePanelGroup` direction. */
  orientation?: "horizontal" | "vertical"
}) => (
  <ResizablePrimitive.Separator
    className={cn(resizeHandleClassName(orientation), className)}
    {...props}
  />
)

export { ResizablePanelGroup, ResizablePanel, ResizableHandle, resizeHandleClassName }
