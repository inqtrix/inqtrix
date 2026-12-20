import { readFileSync } from 'node:fs'
import path from 'node:path'

import ts from 'typescript'
import { describe, expect, it } from 'vitest'

// Source pins: the workspace is not rendered in this lane.
const tree = ts.createSourceFile(
  'AgentWorkspace.tsx',
  readFileSync(path.resolve(__dirname, './AgentWorkspace.tsx'), 'utf-8'),
  ts.ScriptTarget.Latest,
  true,
)

function initializerOf(name: string): string | null {
  let found: string | null = null
  function visit(node: ts.Node) {
    if (ts.isVariableDeclaration(node) && node.name.getText(tree) === name && node.initializer) {
      found = node.initializer.getText(tree).replace(/\s+/g, ' ')
    }
    ts.forEachChild(node, visit)
  }
  visit(tree)
  return found
}

describe('where the workspace reads the requirement limits', () => {
  // The demo has no capability manifest, so without its mirror the rule cap
  // and the composed ceiling were never pre-checked there and every surface
  // said the server checks on sending. The mirror's numbers are pinned in
  // demo.test.ts; this pins that the workspace reads both limits from ONE
  // block, and that the demo falls back to the mirror.
  it('falls back to the demo mirror of the requirement block', () => {
    expect(initializerOf('publishedRequirement')).toBe(
      'agentBlock?.report_requirement ?? (demo ? DEMO_AGENT_REPORT_REQUIREMENT : null)',
    )
  })

  it('reads every limit from that block', () => {
    expect([
      initializerOf('reportRuleLimit'),
      initializerOf('reportComposedLimit'),
    ]).toEqual([
      'reportRuleIdsMax(publishedRequirement)',
      'reportComposedCharsMax(publishedRequirement)',
    ])
  })
})

describe('how the transcript reads a question the run row could not hold', () => {
  // The transcript read the whole question without the desk's key and
  // workspace, so a desk with a key or a workspace got an error where the
  // restart, which read with both, got the question.
  it('reads it through the one read of the workspace, with its key and workspace', () => {
    expect(initializerOf('readRun')).toBe(
      'useCallback( (runId: string) => fetchResearchRun(runId, clientOptions ?? {}), [clientOptions], )',
    )
    const timeline = readFileSync(path.resolve(__dirname, './timeline/AgentTimeline.tsx'), 'utf-8')
    expect(timeline).not.toContain('fetchResearchRun')
  })
})
