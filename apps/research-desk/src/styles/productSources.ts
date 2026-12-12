import { readFileSync, readdirSync } from 'node:fs'
import path from 'node:path'

/** A source file of the app, with its path below `src/` in forward slashes. */
export type ProductSource = { file: string; text: string }

const srcRoot = path.resolve(import.meta.dirname, '..')

/**
 * The files the app is built from: every `.ts` and `.tsx` below `src/` that
 * is no test, no test fixture entry and no type declaration. The design
 * guards read class names and values from these.
 */
export function productSources(): ProductSource[] {
  return (readdirSync(srcRoot, { recursive: true }) as string[])
    .map((entry) => entry.split(path.sep).join('/'))
    .filter((file) => /\.tsx?$/.test(file))
    .filter((file) => !/\.test\.tsx?$/.test(file) && !file.endsWith('.d.ts'))
    .filter((file) => !file.split('/').includes('browser-tests'))
    .sort()
    .map((file) => ({ file: `src/${file}`, text: readFileSync(path.join(srcRoot, file), 'utf8') }))
}

/** The stylesheets the app is built from: every `.css` below `src/` outside
 * the test fixtures, one by one. */
export function productStylesheets(): ProductSource[] {
  return (readdirSync(srcRoot, { recursive: true }) as string[])
    .map((entry) => entry.split(path.sep).join('/'))
    .filter((file) => file.endsWith('.css'))
    .filter((file) => !file.split('/').includes('browser-tests'))
    .sort()
    .map((file) => ({ file: `src/${file}`, text: readFileSync(path.join(srcRoot, file), 'utf8') }))
}

/** The app's stylesheet as one text: `globals.css` with each file it imports
 * in its place, as the build joins them. The design guards read the named
 * values and rules from it. */
export function stylesheet(): string {
  const read = (file: string): string => readFileSync(file, 'utf8').replace(
    /^@import "(\.[^"]+)";$/gm,
    (_line, relative: string) => read(path.resolve(path.dirname(file), relative)),
  )
  return read(path.join(srcRoot, 'styles/globals.css'))
}
