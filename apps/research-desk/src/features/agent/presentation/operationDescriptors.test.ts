/**
 * The register shows every published tool and operation in both languages, from
 * the snapshot the server's tests hold equal to what `/v1/capabilities` publishes.
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { AgentToolManifestEntry } from '@/features/researchRuns/types'
import { translations } from '@/i18n/translations'

import { DEMO_OPERATION_DESCRIPTORS } from '../demoOperationDescriptors'
import { choosesSearchAnswerForm } from '../gateSummary'
import {
  ANSWER_FORM_CONTEXT,
  ICON_KEYS,
  KERNEL_ROW_NAMES,
  describeOperation,
  operationIcon,
  operationName,
  publishedDescriptors,
  registerOperationDescriptors,
  skillToolOptions,
  translationAt,
} from './operationDescriptors'

const SNAPSHOT: AgentToolManifestEntry[] = (JSON.parse(
  readFileSync(
    fileURLToPath(new URL('../../../../../../tests/fixtures/registry_manifest.json', import.meta.url)),
    'utf-8',
  ),
) as { tools: AgentToolManifestEntry[] }).tools

const KEYS = ['label_key', 'gate_title_key', 'gate_hint_key'] as const

afterEach(() => {
  registerOperationDescriptors([])
  vi.restoreAllMocks()
})

describe('operation descriptors', () => {
  it('names every published key in German and English', () => {
    const missing: string[] = []
    for (const entry of SNAPSHOT) {
      // The words of the stages a call's progress declares, too.
      const stages = (entry.progress?.stages ?? []).map((stage) => stage.label_key)
      for (const key of [...KEYS.map((field) => entry[field]), ...stages]) {
        if (!key) continue
        for (const locale of ['de', 'en'] as const) {
          if (!translationAt(translations[locale], key)) missing.push(`${locale} ${key}`)
        }
      }
    }
    expect(missing).toEqual([])
    expect(SNAPSHOT.some((entry) => (entry.progress?.stages.length ?? 0) > 0)).toBe(true)
  })

  it('draws every published glyph', () => {
    expect(SNAPSHOT.map((entry) => entry.icon_key).filter((key) => !(ICON_KEYS as readonly string[]).includes(key))).toEqual([])
  })

  it('finds one descriptor by the tool and by the operation', () => {
    registerOperationDescriptors(SNAPSHOT)
    for (const entry of SNAPSHOT) {
      const byTool = entry.tool ? describeOperation(entry.tool) : undefined
      const byId = describeOperation(entry.id)
      if (byTool && byId) expect(byTool).toBe(byId)
      expect(byTool ?? byId).toMatchObject({ labelKey: entry.label_key, iconKey: entry.icon_key })
    }
    expect(publishedDescriptors()).toHaveLength(SNAPSHOT.length)
  })

  it('says a published name in the reader words and keeps an unknown name visible', () => {
    registerOperationDescriptors(SNAPSHOT)
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const tool = SNAPSHOT.find((entry) => entry.tool && entry.icon_key === 'web')!.tool!
    expect(operationName(tool, translations.de)).toBe(translationAt(translations.de, describeOperation(tool)!.labelKey))
    expect(operationName('not_a_tool', translations.de)).toBe('not_a_tool')
    expect(warn).toHaveBeenCalledOnce()
    expect(operationIcon('not_a_tool')).toBe('generic')
  })

  it('shows a glyph outside the set as the generic one, with a warning', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    registerOperationDescriptors([{ ...SNAPSHOT[0], icon_key: 'websearch' }])
    expect(operationIcon(SNAPSHOT[0].tool ?? SNAPSHOT[0].id)).toBe('generic')
    expect(warn).toHaveBeenCalledOnce()
  })

  it('offers a skill exactly the tools the server lets a skill name', () => {
    registerOperationDescriptors(SNAPSHOT)
    expect(skillToolOptions(publishedDescriptors()).map((descriptor) => descriptor.tool).sort()).toEqual(
      SNAPSHOT.filter((entry) => entry.skill_restrictable).map((entry) => entry.tool).sort(),
    )
  })

  it('describes every kernel row and stored row in both languages', () => {
    expect(KERNEL_ROW_NAMES.length).toBeGreaterThan(0)
    for (const name of KERNEL_ROW_NAMES) {
      const descriptor = describeOperation(name)!
      if (!descriptor.hidden) expect(descriptor.labelKey, name).toBeTruthy()
      for (const locale of ['de', 'en'] as const) {
        for (const key of [descriptor.labelKey, descriptor.activeLabelKey, descriptor.failedLabelKey, descriptor.partialLabelKey, ...Object.values(descriptor.progressStages)]) {
          if (key) expect(translationAt(translations[locale], key), `${locale} ${key}`).toBeTruthy()
        }
      }
    }
    expect(describeOperation('write_todos')?.hidden).toBe(true)
  })

  it('reads only its own rows, so a tool named like a member of every object stays a plain name', () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    for (const name of ['constructor', '__proto__', 'toString', 'hasOwnProperty']) {
      expect(describeOperation(name), name).toBeUndefined()
      expect(operationName(name, translations.de)).toBe(name)
      expect(operationIcon(name)).toBe('generic')
    }
    expect(translationAt(translations.de, undefined)).toBeUndefined()
    expect(translationAt(translations.de, '')).toBeUndefined()
  })

  it('reads a gate context that is no list as none, and keeps only the names of a list', () => {
    const base = SNAPSHOT.find((entry) => entry.tool)!
    const cases: Array<[unknown, string[]]> = [
      [undefined, []],
      [null, []],
      [ANSWER_FORM_CONTEXT, []],
      [[ANSWER_FORM_CONTEXT, 3], [ANSWER_FORM_CONTEXT]],
    ]
    for (const [gateContext, expected] of cases) {
      registerOperationDescriptors([{ ...base, gate_context: gateContext } as unknown as AgentToolManifestEntry])
      expect(describeOperation(base.tool)?.gateContext, String(gateContext)).toEqual(expected)
      expect(choosesSearchAnswerForm({ tool: base.tool })).toBe(expected.length > 0)
    }
  })

  it('keeps the demo twin equal to what the server publishes', () => {
    // The twin adds only that every tool is built; toEqual passes over a field set to undefined.
    expect(DEMO_OPERATION_DESCRIPTORS.map((entry) => ({ ...entry, available: undefined }))).toEqual(SNAPSHOT)
  })
})
