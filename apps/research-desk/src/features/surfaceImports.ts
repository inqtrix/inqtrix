import path from 'node:path'

import ts from 'typescript'

/** The count of imports into another surface's inner files, by the path of
 * every file below the app that has any. */
export type SurfaceImportsByFile = Record<string, number>

/** The surface a file belongs to: its folder below `src/features/`. A file
 * outside that folder belongs to no surface. */
export function surfaceOf(file: string): string | undefined {
  return file.match(/^src\/features\/([^/]+)\//)?.[1]
}

/** Where an import leads, as a path below the app, or nothing for a package. */
function targetOf(specifier: string, file: string): string | undefined {
  if (specifier.startsWith('@/')) return `src/${specifier.slice(2)}`
  if (specifier.startsWith('.')) return path.posix.normalize(path.posix.join(path.posix.dirname(file), specifier))
  return undefined
}

/** Every module a source file imports or exports from, in its own words. */
function specifiersOf(source: string, file: string): string[] {
  const tree = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, false, file.endsWith('.tsx') ? ts.ScriptKind.TSX : ts.ScriptKind.TS)
  const specifiers: string[] = []
  const visit = (node: ts.Node) => {
    if ((ts.isImportDeclaration(node) || ts.isExportDeclaration(node)) && node.moduleSpecifier && ts.isStringLiteral(node.moduleSpecifier)) {
      specifiers.push(node.moduleSpecifier.text)
    }
    if (ts.isCallExpression(node) && node.expression.kind === ts.SyntaxKind.ImportKeyword) {
      const [argument] = node.arguments
      if (argument && ts.isStringLiteral(argument)) specifiers.push(argument.text)
    }
    ts.forEachChild(node, visit)
  }
  visit(tree)
  return specifiers
}

/**
 * The imports of one file of a surface that reach past another surface's
 * `index.ts` into one of its inner files: `@/features/project/selectors` from
 * the editor, or `../project/selectors` written relative. An import of the
 * other surface itself (`@/features/project`, which is its `index.ts`), of the
 * own surface and of any file outside the surfaces is none. Type imports,
 * `export … from` and `import()` count like any import.
 */
export function surfaceImportsIn(source: string, file: string): string[] {
  const own = surfaceOf(file)
  if (!own) return []
  return specifiersOf(source, file).filter((specifier) => {
    const match = targetOf(specifier, file)?.match(/^src\/features\/([^/]+)(?:\/(.+))?$/)
    return Boolean(match && match[1] !== own && match[2] && match[2] !== 'index')
  })
}

/** Where the files and a baseline differ, by file. */
export function surfaceImportChanges(
  baseline: SurfaceImportsByFile,
  now: SurfaceImportsByFile,
): Array<{ before: number; file: string; now: number }> {
  return [...new Set([...Object.keys(baseline), ...Object.keys(now)])].sort()
    .map((file) => ({ before: baseline[file] ?? 0, file, now: now[file] ?? 0 }))
    .filter((change) => change.before !== change.now)
}

/**
 * A baseline that follows the files down and never up: a count that fell is
 * taken over, a count that rose and a file the baseline does not know stay as
 * they were, and a file without such imports leaves the baseline.
 */
export function loweredSurfaceImports(baseline: SurfaceImportsByFile, now: SurfaceImportsByFile): SurfaceImportsByFile {
  return Object.fromEntries(Object.keys(baseline).sort()
    .map((file) => [file, Math.min(baseline[file], now[file] ?? 0)] as const)
    .filter(([, count]) => count > 0))
}

/** The sum over all files. */
export function totalSurfaceImports(files: SurfaceImportsByFile): number {
  return Object.values(files).reduce((sum, count) => sum + count, 0)
}
