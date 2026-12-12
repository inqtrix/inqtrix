import { readFileSync } from 'node:fs'
import path from 'node:path'

import ts from 'typescript'
import { describe, expect, it } from 'vitest'

import { agentRunRequest } from './agentRunRequest'

/** The `locale` the Agent Desk hands agentRunRequest, as source text: the
 * desk renders in the browser only, so its one call is pinned in source. */
function localeHandedOver(): string[] {
  const file = path.resolve(import.meta.dirname, './AgentWorkspace.tsx')
  const tree = ts.createSourceFile(file, readFileSync(file, 'utf8'), ts.ScriptTarget.Latest, true)
  const found: string[] = []
  function visit(node: ts.Node) {
    if (ts.isCallExpression(node) && node.expression.getText(tree) === 'agentRunRequest') {
      const literal = node.arguments[0]
      if (literal && ts.isObjectLiteralExpression(literal)) {
        for (const entry of literal.properties) {
          if (entry.name?.getText(tree) !== 'locale') continue
          found.push(ts.isShorthandPropertyAssignment(entry) ? 'locale' : ts.isPropertyAssignment(entry) ? entry.initializer.getText(tree) : '?')
        }
      }
    }
    ts.forEachChild(node, visit)
  }
  visit(tree)
  return found
}

function request(changes: Partial<Parameters<typeof agentRunRequest>[0]> = {}) {
  return agentRunRequest({
    agentOverrides: undefined,
    autonomy: 'balanced',
    canvasContext: undefined,
    collectionIds: [],
    documentId: undefined,
    knowledgeScope: 'off',
    locale: 'de',
    question: 'Fasse Kapitel 3 zusammen.',
    reportIds: [],
    responseForm: 'auto',
    ruleIds: [],
    sessionId: 'session-1',
    skillIds: [],
    sourcePolicy: undefined,
    ...changes,
  })
}

describe('what the Agent Desk sends to start a run', () => {
  it('carries the language of the desk, for a question that leaves its own open', () => {
    // The server answers and words its checks in it; before, only the
    // session title knew the language.
    expect(request({ locale: 'de' }).uiLanguage).toBe('de')
    expect(request({ locale: 'en' }).uiLanguage).toBe('en')
  })

  it('carries the time zone of the browser, which dates the run', () => {
    // The server dated every prompt by its own clock (UTC): between midnight
    // and one in Berlin the model read yesterday's date.
    expect(request().timeZone).toBe(Intl.DateTimeFormat().resolvedOptions().timeZone)
    expect(request().timeZone).toBeTruthy()
  })

  it('runs on the provider the user chose, where the server has several', () => {
    expect(request({ stack: 'anthropic' }).stack).toBe('anthropic')
    expect(request().stack).toBeUndefined()
  })

  it('is handed the language the desk shows, in its one call', () => {
    expect(localeHandedOver()).toEqual(['locale'])
  })

  it('starts the run on the kernel', () => {
    expect(request().mode).toBe('agent_kernel')
  })

  it('scopes the knowledge by the chips, by the session switch, or not at all', () => {
    expect(request({ collectionIds: ['eu'], knowledgeScope: 'pinned' }).knowledgeFilters).toEqual({ collectionIds: ['eu'] })
    expect(request({ knowledgeScope: 'all' }).knowledgeFilters).toEqual({ collectionIds: [], scope: 'all' })
    expect(request({ knowledgeScope: 'off' }).knowledgeFilters).toBeUndefined()
  })

  it('leaves empty lists out of the request', () => {
    const empty = request()
    expect(empty.skillIds).toBeUndefined()
    expect(empty.reportIds).toBeUndefined()
    expect(empty.reportRuleIds).toBeUndefined()
    const full = request({ reportIds: ['r1'], ruleIds: ['rule-1'], skillIds: ['s1'] })
    expect([full.skillIds, full.reportIds, full.reportRuleIds]).toEqual([['s1'], ['r1'], ['rule-1']])
  })
})
