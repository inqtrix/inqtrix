/**
 * Semantic tone tokens shared by every surface that color-codes the four
 * mention kinds / prompt categories (mention menu, prompt library). A tone maps
 * to the project design tokens `brand` / `success` / `file` / `warning`, so the
 * same hue tracks the active theme preset (`slate` / `graphite` / `sage`) and
 * dark mode without per-surface palette literals.
 */
export type MentionTone = 'brand' | 'success' | 'file' | 'warning'

/**
 * Token to Tailwind class maps. Every value is a complete literal on purpose:
 * Tailwind's JIT only keeps classes it can see as whole strings, and the repo
 * has no safelist for tone tokens, so dynamic `bg-${tone}` construction would be
 * purged. Add a new shape here rather than building class names at call sites.
 */
export const toneText: Record<MentionTone, string> = {
  brand: 'text-brand',
  success: 'text-success',
  file: 'text-file',
  warning: 'text-warning',
}

/** Solid fill for dots and the active mention bar. */
export const toneBar: Record<MentionTone, string> = {
  brand: 'bg-brand',
  success: 'bg-success',
  file: 'bg-file',
  warning: 'bg-warning',
}

/** Subtle fill + matching text for inline scope chips. */
export const toneChip: Record<MentionTone, string> = {
  brand: 'bg-brand-subtle/70 text-brand',
  success: 'bg-success-subtle/70 text-success',
  file: 'bg-file-subtle/70 text-file',
  warning: 'bg-warning-subtle/70 text-warning',
}

/** Outlined subtle badge (category tag). */
export const toneBadge: Record<MentionTone, string> = {
  brand: 'border-brand/25 bg-brand-subtle text-brand',
  success: 'border-success/25 bg-success-subtle text-success',
  file: 'border-file/25 bg-file-subtle text-file',
  warning: 'border-warning/25 bg-warning-subtle text-warning',
}
