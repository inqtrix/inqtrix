import katex from 'katex'
import rehypeKatex from 'rehype-katex'
import type { Pluggable } from 'unified'

/**
 * KaTeX as a rehype plugin, with `trust` set explicitly. `false` is KaTeX's
 * default, but KaTeX reads the default from the options object, so a
 * `trust` property planted on `Object.prototype` would switch on `\href`,
 * `\url` and the `\html…` commands for every formula; an own `false` cannot
 * be overridden that way. The one place that uses KaTeX: the plugin of the
 * markdown pipelines and the HTML of a math node in the editor.
 */
const KATEX_TRUST = { trust: false } as const

export const REHYPE_KATEX: Pluggable = [rehypeKatex, KATEX_TRUST]

/** The HTML of one formula as a math node of the editor shows it; an error in
 * the formula stays in the output instead of throwing. */
export function renderMathHtml(latex: string, displayMode: boolean): string {
  return katex.renderToString(latex, { ...KATEX_TRUST, displayMode, throwOnError: false })
}
