import ts from 'typescript'
import { describe, expect, it } from 'vitest'

import { productSources, stylesheet } from './productSources'

/** Single files that keep own heights, each with the reason. A file leaves
 * the list once its controls stand at the three heights. */
const STILL_OWN_HEIGHTS: Record<string, string> = {}

const CONTROL = /^(?:button|Button|input|Input|select|SelectTrigger|Textarea|textarea)$/
/** A height of 24, 28 or 32 px, behind any variants: what the three heights
 * of a control (26, 30, 34 px) replace. */
const OWN_HEIGHT = /^(?:[^\s:]+:)*!?(?:h|size|min-h)-[678]$/

/** The own heights on the controls of one source file, as `line: tag class`. */
function ownHeightsOfControls(source: string, file: string): string[] {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true, ts.ScriptKind.TSX)
  const found: string[] = []
  const strings = (node: ts.Node): string[] => {
    if (ts.isStringLiteralLike(node) || ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) return [node.text]
    return node.getChildren(tree).flatMap(strings)
  }
  const visit = (node: ts.Node) => {
    if ((ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) && CONTROL.test(node.tagName.getText(tree))) {
      const className = node.attributes.properties.find((one) => ts.isJsxAttribute(one) && one.name.getText(tree) === 'className')
      const tokens = className ? strings(className).flatMap((text) => text.split(/\s+/)).filter((token) => OWN_HEIGHT.test(token)) : []
      const line = tree.getLineAndCharacterOfPosition(node.getStart(tree)).line + 1
      for (const token of tokens) found.push(`${line}: ${node.tagName.getText(tree)} ${token}`)
    }
    ts.forEachChild(node, visit)
  }
  visit(tree)
  return found
}

const LONG_FORM = /\[var\(--size-control(?:-sm|-lg)?\)\]/

describe('the heights of a control', () => {
  it('are classes that name the one place of the heights', () => {
    const css = stylesheet()
    for (const step of ['-sm', '', '-lg']) {
      expect(css).toContain(`--spacing-control${step}: var(--size-control${step});`)
    }
  })

  it('are written as those classes, not as the long form', () => {
    const long = productSources()
      .filter(({ text }) => LONG_FORM.test(text))
      .map(({ file }) => file)
    expect(long).toEqual([])
  })

  it('stand on every control, not a height of 24, 28 or 32 px of its own', () => {
    const own = productSources()
      .filter(({ file }) => file.endsWith('.tsx') && !(file in STILL_OWN_HEIGHTS))
      .flatMap(({ file, text }) => ownHeightsOfControls(text, file).map((entry) => `${file}:${entry}`))
    expect(own).toEqual([])
  })

  it('leave a waiting file off the list once its controls stand at them', () => {
    const sources = new Map(productSources().map(({ file, text }) => [file, text]))
    const done = Object.keys(STILL_OWN_HEIGHTS)
      .filter((file) => ownHeightsOfControls(sources.get(file) ?? '', file).length === 0)
    expect(done).toEqual([])
  })

  it('are found on a control behind variants and in every part of its class, and nowhere else', () => {
    expect(ownHeightsOfControls(`
      const a = <Button className="size-7 text-muted-foreground" />
      const b = <button className={cn('flex md:h-8', open && 'min-h-6')}>x</button>
      const c = <input className={\`w-full h-7 \${tone}\`} />
      const d = <div className="h-7"><span className="size-6" /></div>
      const e = <Button className="size-control-sm h-control" />
    `, 'x.tsx')).toEqual(['2: Button size-7', '3: button md:h-8', '3: button min-h-6', '4: input h-7'])
  })
})
