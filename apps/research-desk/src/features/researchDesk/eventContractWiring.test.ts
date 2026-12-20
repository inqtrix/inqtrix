import { readFileSync } from 'node:fs'
import path from 'node:path'

import ts from 'typescript'
import { describe, expect, it } from 'vitest'

// Source pins: the shell is not rendered in this lane. A server that speaks
// another run event contract reloads the page only once no unsent agent draft
// would be lost; a view change never reloads it, since the draft lives on
// across view changes and a reload would end it.

const file = path.resolve(__dirname, './ResearchDesk.tsx')
const desk = ts.createSourceFile(file, readFileSync(file, 'utf-8'), ts.ScriptTarget.Latest, true)

function calls(root: ts.Node): ts.CallExpression[] {
  const found: ts.CallExpression[] = []
  function visit(node: ts.Node) {
    if (ts.isCallExpression(node)) found.push(node)
    ts.forEachChild(node, visit)
  }
  visit(root)
  return found
}

/** The effects whose dependencies name the view the desk shows. */
function viewEffects(): ts.CallExpression[] {
  return calls(desk).filter((call) => {
    const hook = call.expression.getText(desk)
    const deps = call.arguments[1]
    return (hook === 'useEffect' || hook === 'useLayoutEffect')
      && deps !== undefined
      && ts.isArrayLiteralExpression(deps)
      && deps.elements.some((element) => /activeView/i.test(element.getText(desk)))
  })
}

describe('the desk and the run event contract', () => {
  it('feeds the contract from the capabilities and the draft only', () => {
    const used = calls(desk)
      .map((call) => call.expression)
      .filter((callee): callee is ts.PropertyAccessExpression => ts.isPropertyAccessExpression(callee)
        && callee.expression.getText(desk) === 'eventContract')
      .map((callee) => callee.name.text)
    expect([...new Set(used)].sort()).toEqual(['compare', 'draftChanged'])
  })

  it('reloads nothing when the view changes', () => {
    expect(viewEffects().length).toBeGreaterThan(0)
    const reloading = viewEffects().filter((effect) => calls(effect).some((call) => {
      const callee = call.expression.getText(desk)
      return callee === 'reloadApplication' || callee.startsWith('eventContract.')
    }))
    expect(reloading.map((effect) => effect.getText(desk).split('\n')[0])).toEqual([])
  })
})
