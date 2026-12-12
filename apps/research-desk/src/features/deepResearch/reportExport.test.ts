import { describe, expect, it } from 'vitest'

import type { ResearchRunRecord } from '@/features/project/types'

import { reportFileName } from './reportExport'

function run(title: string): ResearchRunRecord {
  return {
    runId: 'run_abc123',
    submittedAt: '2026-11-27T09:00:00Z',
    summary: { title },
  } as unknown as ResearchRunRecord
}

describe('reportFileName', () => {
  it('writes umlauts out in the title part of the file name', () => {
    expect(reportFileName(run('Öffentliche Ladepunkte für Straßen'), 'md')).toBe(
      '20261127_run-abc123_oeffentliche-ladepunkte-fuer-strassen.md',
    )
  })
})
