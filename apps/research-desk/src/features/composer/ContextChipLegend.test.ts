import { describe, expect, it } from 'vitest'

import { failedChipText } from './ContextChipLegend'

const LABELS = {
  attachmentFailed: 'Attachment is not usable',
  attachmentSourceMissing: 'The document source prepared on the server is empty or not available.',
}

describe('a failed attachment chip', () => {
  it('says in the language of the surface that its prepared source is missing', () => {
    expect(failedChipText({ error: null, readinessReason: 'server_preparation_missing' }, LABELS)).toBe(LABELS.attachmentSourceMissing)
    expect(failedChipText({ error: null, readinessReason: 'content_empty' }, LABELS)).toBe(LABELS.attachmentSourceMissing)
  })

  it('keeps an error of its own and falls back to the general text', () => {
    expect(failedChipText({ error: 'Parser said no', readinessReason: 'parse_failed' }, LABELS)).toBe('Parser said no')
    expect(failedChipText({ error: null, readinessReason: 'parse_failed' }, LABELS)).toBe(LABELS.attachmentFailed)
  })
})
