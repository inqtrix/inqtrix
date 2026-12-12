import * as React from "react"

import { cn } from "@/lib/utils"

/** What a field holds sets its height and its type: plain words, or the
 * text of a template in the type of what a person sends to a model, with
 * room for a paragraph and taller on demand (textarea.css). */
const TEXTAREA_KINDS = {
  plain: "min-h-[60px] text-base md:text-sm",
  prompt: "inqtrix-textarea-prompt",
} as const

const Textarea = React.forwardRef<
  HTMLTextAreaElement,
  React.ComponentProps<"textarea"> & { kind?: keyof typeof TEXTAREA_KINDS }
>(({ className, kind = "plain", ...props }, ref) => {
  return (
    <textarea
      className={cn(
        "flex w-full rounded-md border border-input bg-card px-2.5 py-2 transition-[border-color,box-shadow] placeholder:text-muted-foreground focus-visible:border-ring focus-visible:outline-none focus-visible:ring-[3px] focus-visible:ring-ring/25 disabled:cursor-not-allowed disabled:opacity-50",
        TEXTAREA_KINDS[kind],
        className
      )}
      ref={ref}
      {...props}
    />
  )
})
Textarea.displayName = "Textarea"

export { Textarea }
