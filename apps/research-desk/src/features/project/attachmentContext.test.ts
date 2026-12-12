import { describe, expect, it } from 'vitest'
import type {
  FileAssetAttachmentRecord,
  FileGroupAttachmentRecord,
} from '@/features/project/types'
import { attachmentMentionLabel, renderAttachmentContextBlocks } from './attachmentContext'

function fileAttachment(
  label: string,
  overrides: Partial<FileAssetAttachmentRecord> = {},
): FileAssetAttachmentRecord {
  return {
    attachedAt: '2026-01-01T00:00:00.000Z',
    contentMarkdown: `${label} body`,
    fileId: `file-${label}`,
    kind: 'file-asset',
    label,
    pageCount: null,
    sizeBytes: 10,
    title: `${label} title`,
    ...overrides,
  }
}

function groupMember(
  groupId: string,
  groupLabel: string,
  label: string,
  overrides: Partial<FileGroupAttachmentRecord> = {},
): FileGroupAttachmentRecord {
  return {
    attachedAt: '2026-01-01T00:00:00.000Z',
    contentMarkdown: `${label} body`,
    fileId: `file-${label}`,
    groupId,
    groupLabel,
    kind: 'file-group',
    label,
    pageCount: null,
    sizeBytes: 10,
    title: `${label} title`,
    ...overrides,
  }
}

describe('attachmentMentionLabel', () => {
  it('renders the @mention token per kind', () => {
    expect(attachmentMentionLabel(fileAttachment('alpha'))).toBe('@files:alpha')
    expect(attachmentMentionLabel(groupMember('g1', 'dossier', 'alpha'))).toBe('@filegroups:dossier')
  })
})

describe('renderAttachmentContextBlocks', () => {
  it('numbers two standalone files sequentially', () => {
    const result = renderAttachmentContextBlocks([fileAttachment('alpha'), fileAttachment('beta')])
    expect(result).toContain('--- [1] @files:alpha ---')
    expect(result).toContain('--- [2] @files:beta ---')
    expect(result).not.toContain('[3]')
  })

  it('merges a group into one numbered block and keeps the later numbers aligned', () => {
    const result = renderAttachmentContextBlocks([
      fileAttachment('intro'),
      groupMember('g1', 'dossier', 'doc-a'),
      groupMember('g1', 'dossier', 'doc-b'),
      fileAttachment('outro'),
    ])
    // The group is ONE block at [2], not two blocks that would shift [outro].
    expect(result).toContain('--- [1] @files:intro ---')
    expect(result).toContain('--- [2] @filegroups:dossier (2 documents) ---')
    expect(result).toContain('--- [3] @files:outro ---')
    expect(result).not.toContain('[4]')
    const groupBlock = result.slice(result.indexOf('--- [2]'), result.indexOf('--- End context 2 ---'))
    expect(groupBlock).toContain('Title: doc-a title')
    expect(groupBlock).toContain('Title: doc-b title')
    expect(groupBlock).toContain('doc-a body')
    expect(groupBlock).toContain('doc-b body')
  })

  it('gives each member in full, without silent truncation', () => {
    const long = 'x'.repeat(100_000)
    const result = renderAttachmentContextBlocks([
      groupMember('g1', 'dossier', 'big', { contentMarkdown: long }),
      groupMember('g1', 'dossier', 'small', { contentMarkdown: 'short body' }),
    ])
    expect(result).not.toContain('[Context truncated.]')
    expect(result).toContain('short body')
    expect(result).toContain(long)
  })
})
