import { readFileSync } from 'node:fs'
import path from 'node:path'

import ts from 'typescript'
import { describe, expect, it } from 'vitest'

import {
  draftFieldSetter,
  emptyAgentComposerDraft,
  hasUnsentAgentDraft,
  type AgentComposerDraft,
} from './composerDraft'

describe('a draft a reload would lose', () => {
  // The draft lives only in the desk's state: a reload of the page ends it.
  it('is text the user typed or anything attached to the next question', () => {
    const empty = emptyAgentComposerDraft()
    expect(hasUnsentAgentDraft('Wie steht es um den Markt?', empty)).toBe(true)
    expect(hasUnsentAgentDraft('', { ...empty, reportIds: ['run_1'] })).toBe(true)
    expect(hasUnsentAgentDraft('', { ...empty, ruleIds: ['rule_1'] })).toBe(true)
    expect(hasUnsentAgentDraft('', { ...empty, skillIds: ['skill_1'] })).toBe(true)
    expect(hasUnsentAgentDraft('', {
      ...empty,
      canvasCommentQueue: [{ id: 'c1' } as unknown as AgentComposerDraft['canvasCommentQueue'][number]],
    })).toBe(true)
  })

  it('holds a pinned document or an inline attachment even without plain text', () => {
    const empty = emptyAgentComposerDraft()
    expect(hasUnsentAgentDraft('', { ...empty, pinnedCanvasArtifactId: 'doc' })).toBe(true)
    const doc = { type: 'doc', content: [{ type: 'paragraph', content: [{ type: 'commandPill' }] }] }
    expect(hasUnsentAgentDraft('', { ...empty, doc })).toBe(true)
  })

  it('is not blank text or a run setup alone', () => {
    const empty = emptyAgentComposerDraft()
    expect(hasUnsentAgentDraft('  \n', empty)).toBe(false)
    expect(hasUnsentAgentDraft('', { ...empty, responseForm: 'chat' })).toBe(false)
  })
})

describe('one field of the agent draft', () => {
  function harness() {
    let draft = emptyAgentComposerDraft()
    const setDraft = (next: AgentComposerDraft | ((current: AgentComposerDraft) => AgentComposerDraft)) => {
      draft = typeof next === 'function' ? next(draft) : next
    }
    return { read: () => draft, setDraft }
  }

  it('takes a value or an updater of the field, like useState', () => {
    const { read, setDraft } = harness()
    draftFieldSetter(setDraft, 'reportIds')(['r1'])
    draftFieldSetter(setDraft, 'reportIds')((current) => [...current, 'r2'])
    expect(read().reportIds).toEqual(['r1', 'r2'])
    expect(read().ruleIds).toEqual([])
  })

  it('keeps the draft itself when the field does not change', () => {
    const { read, setDraft } = harness()
    const before = read()
    draftFieldSetter(setDraft, 'responseForm')('auto')
    expect(read()).toBe(before)
  })
})

describe('the Agent Desk holds the whole draft outside the workspace', () => {
  // The desk unmounts the workspace on every view switch: a draft field
  // kept as the workspace's own state comes back empty. Every field of the
  // draft is therefore read through `useDraftField` — a field missing here
  // is one a view switch would lose (the canvas pin and the comment queue
  // included, which the demo cannot exercise in the browser).
  const source = (file: string) => ts.createSourceFile(
    file,
    readFileSync(path.resolve(__dirname, file), 'utf-8'),
    ts.ScriptTarget.Latest,
    true,
  )

  it('reads every field of the draft type through useDraftField', () => {
    const draftFile = source('./composerDraft.ts')
    const fields: string[] = []
    ts.forEachChild(draftFile, (node) => {
      if (ts.isTypeAliasDeclaration(node) && node.name.text === 'AgentComposerDraft'
        && ts.isTypeLiteralNode(node.type)) {
        for (const member of node.type.members) {
          if (member.name && ts.isIdentifier(member.name)) fields.push(member.name.text)
        }
      }
    })
    const read: string[] = []
    const workspace = source('./AgentWorkspace.tsx')
    function visit(node: ts.Node) {
      if (ts.isCallExpression(node) && node.expression.getText(workspace) === 'useDraftField') {
        const key = node.arguments[2]
        if (key && ts.isStringLiteral(key)) read.push(key.text)
      }
      ts.forEachChild(node, visit)
    }
    visit(workspace)
    expect(fields.length).toBeGreaterThan(8)
    expect([...read].sort()).toEqual([...fields].sort())
  })
})
