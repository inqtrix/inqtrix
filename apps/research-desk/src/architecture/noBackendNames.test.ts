/**
 * The interface knows no backend names: no tool's name and no operation's id of
 * the published catalog stands in its code, as a string or as a name. It reads
 * how to show them from the descriptors the server publishes
 * (`features/agent/presentation/operationDescriptors.ts`), never from a switch on
 * a name.
 *
 * The names come from the snapshot the server's tests hold equal to what
 * `/v1/capabilities` publishes (`tests/fixtures/registry_manifest.json`). Tests,
 * their fixtures, demo twins, browser-test fixtures, the translations and
 * comments may name them. The code is read through the TypeScript parser, so a
 * comment is never read and a `/*` inside a string hides nothing.
 */
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join, relative, sep } from 'node:path'
import { fileURLToPath } from 'node:url'
import ts from 'typescript'
import { describe, expect, it } from 'vitest'

const SRC = fileURLToPath(new URL('..', import.meta.url))
const SNAPSHOT = fileURLToPath(
  new URL('../../../../tests/fixtures/registry_manifest.json', import.meta.url),
)

type PublishedEntry = { id: string | null; tool: string | null }

const NAMES = new Set(
  (JSON.parse(readFileSync(SNAPSHOT, 'utf-8')) as { tools: PublishedEntry[] }).tools
    .flatMap((entry) => [entry.id, entry.tool])
    .filter((name): name is string => Boolean(name)),
)

function allowsNames(path: string): boolean {
  const name = path.split('/').pop() ?? ''
  return /\.(test|fixture)\.tsx?$/.test(name)
    || /^demo/i.test(name)
    || path.split('/').includes('browser-tests')
    || path === 'i18n/translations.ts'
}

function sourceFiles(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) return sourceFiles(path)
    return /\.tsx?$/.test(name) ? [path] : []
  })
}

const escaped = (name: string) => name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
const IN_TEXT = new RegExp(`(?<![\\w.])(${[...NAMES].map(escaped).join('|')})(?![\\w])`, 'g')

/** The backend names a source names: a name equal to one, or one standing as
 * a word in a string, a template's text or JSX text. */
export function backendNamesIn(source: string, file: string): string[] {
  const tree = ts.createSourceFile(
    file,
    source,
    ts.ScriptTarget.Latest,
    false,
    file.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  )
  const found: string[] = []
  const visit = (node: ts.Node) => {
    if (ts.isIdentifier(node)) {
      if (NAMES.has(node.text)) found.push(node.text)
    } else if (
      ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)
      || ts.isTemplateHead(node) || ts.isTemplateMiddle(node) || ts.isTemplateTail(node) || ts.isJsxText(node)
    ) {
      for (const match of node.text.matchAll(IN_TEXT)) found.push(match[1])
    }
    ts.forEachChild(node, visit)
  }
  visit(tree)
  return found
}

describe('the interface knows no backend names', () => {
  it('reads every tool and operation of the published catalog', () => {
    // 19 operations and the 18 tools of the model.
    expect(NAMES.size).toBe(37)
    expect([...NAMES]).toEqual(expect.arrayContaining(['web_instant', 'web.search.instant', 'load_skill', 'skills.load']))
  })

  it('finds a name as a string, an object key or a word in a template, never in a comment', () => {
    expect(backendNamesIn("const a = 'web_instant'", 'a.ts')).toEqual(['web_instant'])
    expect(backendNamesIn("const rows = { web_instant: 'web_search' }", 'a.ts')).toEqual(['web_instant'])
    expect(backendNamesIn('const key = `tool:${id}:load_skill`', 'a.ts')).toEqual(['load_skill'])
    expect(backendNamesIn("key.startsWith('web_instant:')", 'a.ts')).toEqual(['web_instant'])
    expect(backendNamesIn('const tag = `skills.load row`', 'a.ts')).toEqual(['skills.load'])
    expect(backendNamesIn("const glob = './docs/*.md'\nconst tool = 'web.search.instant'", 'a.ts'))
      .toEqual(['web.search.instant'])
    expect(backendNamesIn("// web_instant\n/** `load_skill` */\nconst a = 1", 'a.ts')).toEqual([])
  })

  it('finds none of them outside tests, demos and translations', () => {
    const hits: string[] = []
    for (const file of sourceFiles(SRC)) {
      const path = relative(SRC, file).split(sep).join('/')
      if (allowsNames(path)) continue
      for (const name of backendNamesIn(readFileSync(file, 'utf-8'), path)) hits.push(`${path}: ${name}`)
    }
    expect(hits).toEqual([])
  })
})
