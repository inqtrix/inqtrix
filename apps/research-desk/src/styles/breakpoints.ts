/**
 * The widths of the window at which the layout changes, in rem. Tailwind's
 * prefixes `sm:`, `md:`, `lg:` and `xl:` mean the same widths (declared in
 * `tokens.css`), the stylesheet's media queries name them as `(width < …)`
 * or `(width >= …)`, and the code asks for them through `fromWidth`; a test
 * holds all three to this list.
 */
export const BREAKPOINT_REM = {
  sm: 40,
  md: 48,
  /** The desktop: from here the frame has a sidebar instead of a drawer. */
  lg: 64,
  /** From here the sidebar may stand beside the view. */
  beside: 75,
  xl: 80,
} as const

export type Breakpoint = keyof typeof BREAKPOINT_REM

/** The media query that holds from this width of the window on. */
export function fromWidth(breakpoint: Breakpoint): string {
  return `(width >= ${BREAKPOINT_REM[breakpoint]}rem)`
}
