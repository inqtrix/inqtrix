import { describe, expect, it } from 'vitest'

import type { ChatMessageRecord, ChatThreadRecord } from '@/features/project/types'
import { serverGroupPayload, serverMessagePayload, serverThreadPayload } from './chatHistorySync'

describe('chat thread model stickiness (wire)', () => {
  const record: ChatThreadRecord = {
    createdAt: '2026-08-07T10:00:00.000Z',
    id: 'ct_1',
    messages: [],
    preview: '',
    source: 'api',
    title: 'T',
    updatedAt: '2026-08-07T10:00:00.000Z',
  }

  it('rides every save as a whole-row field', () => {
    // The endpoint knows no PATCH: an omitted field is reset to '' by the
    // next unrelated title/preview save.
    const withPick = serverThreadPayload(
      { ...record, modelSelection: { model: 'gpt-5.4-nano', tier: null, effort: null } },
      null,
    )
    expect(JSON.parse(withPick.model_selection)).toEqual({
      model: 'gpt-5.4-nano',
      tier: null,
      effort: null,
    })
    expect(serverThreadPayload({ ...record }, null).model_selection).toBe('')
  })

})

// What the project import sends to the server for the chats of a project file.
describe('chat payloads of the project import', () => {
  it('sends a thread with its times in seconds, its folder and its source', () => {
    const record: ChatThreadRecord = {
      createdAt: new Date(1_700_000_000 * 1000).toISOString(),
      id: 'ct_1',
      messages: [],
      preview: 'last line',
      source: 'imported',
      title: 'A thread',
      updatedAt: new Date(1_700_000_500 * 1000).toISOString(),
    }
    const payload = serverThreadPayload(record, 'ctg_1')
    expect(payload.created_at).toBe(1_700_000_000)
    expect(payload.updated_at).toBe(1_700_000_500)
    expect(payload.group_id).toBe('ctg_1')
    expect(payload.source).toBe('imported')
  })

  it('packs attachments, chain trace, model resolution and request context into the metadata of a message', () => {
    const record: ChatMessageRecord = {
      attachments: [
        {
          attachedAt: '2026-01-01T00:00:00.000Z',
          contentMarkdown: '# Report',
          kind: 'research-report',
          runId: 'run_1',
          title: 'My report',
        },
      ],
      chainTrace: [{ label: 'step', output: 'ok', status: 'ok' }],
      contentMarkdown: 'hello',
      createdAt: '2026-06-01T12:00:00.000Z',
      id: 'cm_1',
      modelResolution: {
        effort: 'high',
        effortSource: 'override',
        model: 'claude',
        modelSource: 'default',
        requestedTier: 'deep',
        tier: 'deep',
      },
      requestContext: { knowledgeCollectionIds: ['kc_1', 'kc_2'] },
      role: 'assistant',
    }
    const payload = serverMessagePayload(record)
    expect(payload.metadata.attachments).toEqual(record.attachments)
    expect(payload.metadata.chainTrace).toEqual(record.chainTrace)
    expect(payload.metadata.modelResolution).toEqual(record.modelResolution)
    expect(payload.metadata.requestContext).toEqual(record.requestContext)
  })

  it('packs a bare message with an empty metadata object', () => {
    const record: ChatMessageRecord = {
      contentMarkdown: 'plain',
      createdAt: '2026-06-01T12:00:00.000Z',
      id: 'cm_2',
      role: 'user',
    }
    expect(serverMessagePayload(record).metadata).toEqual({})
  })

  it('sends a folder with its times in seconds and its title', () => {
    const payload = serverGroupPayload({
      createdAt: new Date(100_000).toISOString(),
      id: 'ctg_1',
      title: 'Group',
      updatedAt: new Date(200_000).toISOString(),
    })
    expect(payload.created_at).toBe(100)
    expect(payload.updated_at).toBe(200)
    expect(payload.title).toBe('Group')
  })
})
