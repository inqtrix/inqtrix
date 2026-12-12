import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import path from 'node:path'

import { describe, expect, it } from 'vitest'

import { productSources } from '@/styles/productSources'

import {
  loweredSurfaceImports,
  surfaceImportChanges,
  surfaceImportsIn,
  totalSurfaceImports,
  type SurfaceImportsByFile,
} from './surfaceImports'

// The question: does a surface reach past another surface's `index.ts` into
// one of its inner files? The count of such imports per file may only fall.
// `surfaceImports.baseline.json` holds the count of every file that has any.
// Tests and test pages are not counted: they may reach into what they test.
//
//   INQTRIX_SURFACE_IMPORTS=lower   npx vitest run src/features/surfaceImports.test.ts
//     lowers the baseline to what the files hold now; a count that rose stays red.
//   INQTRIX_SURFACE_IMPORTS=accept  npx vitest run src/features/surfaceImports.test.ts
//     takes over the counts as they are, risen ones included: only for code
//     that came in from another branch, and the diff of the baseline says where.

type Baseline = { total: number; files: SurfaceImportsByFile }

const baselineFile = path.resolve(import.meta.dirname, 'surfaceImports.baseline.json')

function measure(): SurfaceImportsByFile {
  return Object.fromEntries(productSources()
    .map(({ file, text }) => [file, surfaceImportsIn(text, file).length] as const)
    .filter(([, count]) => count > 0))
}

function readBaseline(): Baseline {
  return existsSync(baselineFile) ? JSON.parse(readFileSync(baselineFile, 'utf8')) as Baseline : { files: {}, total: 0 }
}

function writeBaseline(files: SurfaceImportsByFile) {
  const sorted = Object.fromEntries(Object.keys(files).sort().map((file) => [file, files[file]]))
  writeFileSync(baselineFile, `${JSON.stringify({ total: totalSurfaceImports(sorted), files: sorted }, null, 2)}\n`)
}

const current = measure()
if (process.env.INQTRIX_SURFACE_IMPORTS === 'accept') writeBaseline(current)
if (process.env.INQTRIX_SURFACE_IMPORTS === 'lower') writeBaseline(loweredSurfaceImports(readBaseline().files, current))
const baseline = readBaseline()
const changes = surfaceImportChanges(baseline.files, current)

const editorFile = 'src/features/editor/inspector/Panel.tsx'

describe('an import into another surface', () => {
  it('is one that names an inner file of the other surface', () => {
    expect(surfaceImportsIn(`
      import { selectProject } from '@/features/project/selectors'
      import type { Project } from '@/features/project/types'
      export { useRuns } from '@/features/researchRuns/hooks/useRuns'
      const later = () => import('@/features/agent/AgentWorkspace')
    `, editorFile)).toEqual([
      '@/features/project/selectors',
      '@/features/project/types',
      '@/features/researchRuns/hooks/useRuns',
      '@/features/agent/AgentWorkspace',
    ])
  })

  it('is one written relative that leads there', () => {
    expect(surfaceImportsIn(`import { selectProject } from '../../project/selectors'`, editorFile))
      .toEqual(['../../project/selectors'])
  })
})

describe('what is no import into another surface', () => {
  it('is an import of the other surface itself, of the own surface or of a file outside the surfaces', () => {
    expect(surfaceImportsIn(`
      import { improve } from '@/features/textImprove'
      import { improve as again } from '@/features/textImprove/index'
      import { Toolbar } from '@/features/editor/toolbar/Toolbar'
      import { Row } from '../Row'
      import { cn } from '@/lib/utils'
      import { Button } from '@/components/ui/button'
      import { useState } from 'react'
    `, editorFile)).toEqual([])
  })

  it('is any import of a file that belongs to no surface', () => {
    expect(surfaceImportsIn(`import { selectProject } from '@/features/project/selectors'`, 'src/app/App.tsx')).toEqual([])
  })

  it('is a path that only stands in a comment or in a string', () => {
    expect(surfaceImportsIn(`
      // import { selectProject } from '@/features/project/selectors'
      const hint = "@/features/project/selectors"
    `, editorFile)).toEqual([])
  })
})

describe('the baseline', () => {
  const before: SurfaceImportsByFile = { 'a.tsx': 3, 'gone.tsx': 2, 'same.tsx': 1 }
  const now: SurfaceImportsByFile = { 'a.tsx': 4, 'new.tsx': 1, 'same.tsx': 1 }

  it('names every count that differs from the files', () => {
    expect(surfaceImportChanges(before, now)).toEqual([
      { before: 3, file: 'a.tsx', now: 4 },
      { before: 2, file: 'gone.tsx', now: 0 },
      { before: 0, file: 'new.tsx', now: 1 },
    ])
  })

  it('follows the files down and never up when it is lowered', () => {
    expect(loweredSurfaceImports({ ...before, 'a.tsx': 5 }, now)).toEqual({ 'a.tsx': 4, 'same.tsx': 1 })
    expect(loweredSurfaceImports(before, now)).toEqual({ 'a.tsx': 3, 'same.tsx': 1 })
  })

  it('adds up over all files', () => {
    expect(totalSurfaceImports(now)).toBe(6)
  })
})

describe('the surfaces of the app', () => {
  it('gain no import into another surface', () => {
    const risen = changes
      .filter((change) => change.now > change.before)
      .map((change) => `${change.file}: ${change.before} -> ${change.now}. Import what another surface offers from its index.ts (@/features/<name>), and give it one where it has none.`)
    expect(Object.keys(current).length).toBeGreaterThan(0)
    expect(risen).toEqual([])
  })

  it('have their baseline lowered with them', () => {
    // A baseline above the files would let a count rise again unnoticed.
    const fallen = changes
      .filter((change) => change.now < change.before)
      .map((change) => `${change.file}: ${change.before} -> ${change.now}`)
    expect(fallen, 'run with INQTRIX_SURFACE_IMPORTS=lower').toEqual([])
  })

  it('add up to the total the baseline states', () => {
    expect(baseline.total).toBe(totalSurfaceImports(baseline.files))
  })
})
