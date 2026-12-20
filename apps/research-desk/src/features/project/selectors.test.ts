import { describe, expect, it } from 'vitest'
import { createEmptyProjectState } from './seedProject'
import {
  attachmentContextReadiness,
  chatRuleOptions,
  chatAttachmentChipsFromRefs,
  chatAttachmentsFromRefs,
  chatContextRefKey,
  completedReportOptions,
  mentionableReportOptions,
  dedupeChatContextRefs,
  isResearchDeskRun,
  projectAgentTargetEditorDocuments,
  projectChatRules,
  referenceDocsFromRefs,
  researchRunToJob,
} from './selectors'
import type {
  ChatRuleRecord,
  EditorDocumentRecord,
  FileAssetRecord,
  FileGroupRecord,
  ProjectState,
  ResearchRunRecord,
} from './types'

describe('projectAgentTargetEditorDocuments', () => {
  it('keeps local recovery copies visible in project state but out of agent targeting', () => {
    const base = createEmptyProjectState()
    const persisted = {
      contentMarkdown: '# Persisted',
      createdAt: '2026-07-29T10:00:00.000Z',
      folderId: null,
      id: 'persisted-document',
      metadataRevision: 1,
      revision: 1,
      serverSynced: true,
      source: 'blank',
      title: 'Persisted.md',
      updatedAt: '2026-07-29T10:00:00.000Z',
    } satisfies EditorDocumentRecord
    const recovery = {
      ...persisted,
      id: 'editor-recovery-local',
      metadataRevision: undefined,
      recovery: {
        capturedAt: '2026-07-29T10:01:00.000Z',
        originalDocumentId: persisted.id,
        reason: 'remote_deleted',
      },
      revision: 0,
      serverSynced: undefined,
      title: 'Recovered.md',
    } satisfies EditorDocumentRecord
    const state: ProjectState = {
      ...base,
      editorDocumentOrder: [persisted.id, recovery.id],
      editorDocuments: {
        [persisted.id]: persisted,
        [recovery.id]: recovery,
      },
    }

    expect(projectAgentTargetEditorDocuments(state).map((document) => document.id))
      .toEqual([persisted.id])
    expect(state.editorDocuments[recovery.id]).toBe(recovery)
  })
})

function makeReportRun(
  runId: string,
  mode: ResearchRunRecord['mode'],
): ResearchRunRecord {
  // Only the fields completedReportOptions reads matter here; the cast keeps
  // the test focused on the mode filter, not on a full run-record fixture.
  return {
    mode,
    result: { markdown: `# ${runId}` },
    runId,
    status: 'completed',
    summary: { title: runId },
  } as unknown as ResearchRunRecord
}

function makeAsset(id: string, label: string, overrides: Partial<FileAssetRecord> = {}): FileAssetRecord {
  return {
    createdAt: '2026-01-01T00:00:00.000Z',
    extractedText: `${label} content`,
    fileName: `${label}.txt`,
    groupId: null,
    id,
    label,
    mimeType: 'text/plain',
    origin: 'library',
    pageCount: null,
    parseStatus: 'parsed',
    parseWarning: null,
    sectionId: 'file-section-temp',
    sizeBytes: 12,
    textTruncated: false,
    title: `${label}.txt`,
    updatedAt: '2026-01-01T00:00:00.000Z',
    ...overrides,
  }
}

function makeRule(id: string, label: string, overrides: Partial<ChatRuleRecord> = {}): ChatRuleRecord {
  return {
    contentMarkdown: `${label} prompt`,
    createdAt: '2026-01-01T00:00:00.000Z',
    id,
    label,
    title: `${label} prompt`,
    updatedAt: '2026-01-01T00:00:00.000Z',
    ...overrides,
  }
}

function stateWith(assets: FileAssetRecord[], groups: FileGroupRecord[] = []): ProjectState {
  const base = createEmptyProjectState()
  return {
    ...base,
    fileAssetOrder: assets.map((asset) => asset.id),
    fileAssets: Object.fromEntries(assets.map((asset) => [asset.id, asset])),
    fileGroupOrder: groups.map((group) => group.id),
    fileGroups: Object.fromEntries(groups.map((group) => [group.id, group])),
  }
}

function stateWithRules(rules: ChatRuleRecord[]): ProjectState {
  const base = createEmptyProjectState()
  return {
    ...base,
    chatRuleOrder: rules.map((rule) => rule.id),
    chatRules: Object.fromEntries(rules.map((rule) => [rule.id, rule])),
  }
}

describe('chatContextRefKey', () => {
  it('produces a stable key per reference kind', () => {
    expect(chatContextRefKey({ fileId: 'f1', kind: 'file-asset' })).toBe('file-asset:f1')
    expect(chatContextRefKey({ groupId: 'g1', kind: 'file-group' })).toBe('file-group:g1')
  })
})

describe('dedupeChatContextRefs', () => {
  it('keeps the first occurrence of each reference', () => {
    const refs = dedupeChatContextRefs([
      { fileId: 'f1', kind: 'file-asset' },
      { fileId: 'f1', kind: 'file-asset' },
      { groupId: 'g1', kind: 'file-group' },
    ])
    expect(refs).toEqual([
      { fileId: 'f1', kind: 'file-asset' },
      { groupId: 'g1', kind: 'file-group' },
    ])
  })
})

describe('chatAttachmentsFromRefs', () => {
  it('resolves a file-asset reference to one attachment', () => {
    const state = stateWith([makeAsset('f1', 'alpha')])
    const attachments = chatAttachmentsFromRefs(state, [{ fileId: 'f1', kind: 'file-asset' }])
    expect(attachments).toHaveLength(1)
    expect(attachments[0]).toMatchObject({ contentMarkdown: 'alpha content', kind: 'file-asset', label: 'alpha' })
  })

  it('expands a file-group reference to one attachment per member', () => {
    const group: FileGroupRecord = {
      createdAt: '2026-01-01T00:00:00.000Z',
      id: 'g1',
      sectionId: 'file-section-temp',
      title: 'Dossier',
      updatedAt: '2026-01-01T00:00:00.000Z',
    }
    const state = stateWith(
      [makeAsset('f1', 'alpha', { groupId: 'g1' }), makeAsset('f2', 'beta', { groupId: 'g1' })],
      [group],
    )
    const attachments = chatAttachmentsFromRefs(state, [{ groupId: 'g1', kind: 'file-group' }])
    expect(attachments.map((attachment) => attachment.label)).toEqual(['alpha', 'beta'])
    expect(attachments.every((attachment) => attachment.kind === 'file-group')).toBe(true)
  })

  it('renders context-pack rules with linked database files as a stored snapshot', () => {
    const state = {
      ...stateWith([makeAsset('f1', 'alpha')]),
      chatRuleOrder: ['r1'],
      chatRules: {
        r1: makeRule('r1', 'cv', {
          category: 'context',
          contentMarkdown: 'Use this profile context:\n{{context}}\nThen answer.',
          linkedContextRefs: [{ fileId: 'f1', kind: 'file-asset' }],
        }),
      },
    }

    const attachments = chatAttachmentsFromRefs(state, [{ kind: 'chat-rule', ruleId: 'r1' }])

    expect(attachments).toHaveLength(1)
    expect(attachments[0]).toMatchObject({ kind: 'chat-rule', label: 'cv' })
    expect(attachments[0].contentMarkdown).toContain('Use this profile context:')
    expect(attachments[0].contentMarkdown).toContain('--- [1] @files:alpha ---')
    expect(attachments[0].contentMarkdown).toContain('alpha content')
    expect(attachments[0].contentMarkdown).toContain('Then answer.')
    expect(attachments[0].contentMarkdown).not.toContain('{{context}}')
  })

  it('hands document text with $ patterns to the rule as written', () => {
    // A context pack carries the user's document. Display math lost a dollar
    // sign ($$) and $& put the placeholder back into the text.
    const text = 'Formel $$x^2$$ und Budget $& Plan'
    const state = {
      ...stateWith([{ ...makeAsset('f1', 'alpha'), extractedText: text }]),
      chatRuleOrder: ['r1'],
      chatRules: {
        r1: makeRule('r1', 'cv', {
          category: 'context',
          contentMarkdown: 'Kontext:\n{{context}}',
          linkedContextRefs: [{ fileId: 'f1', kind: 'file-asset' }],
        }),
      },
    }

    const attachments = chatAttachmentsFromRefs(state, [{ kind: 'chat-rule', ruleId: 'r1' }])

    expect(attachments[0].contentMarkdown).toContain(text)
  })
})

describe('attachmentContextReadiness', () => {
  it('blocks normal attachments until the durable upload is ready and exposes retryable failures', () => {
    const pending = stateWith([
      makeAsset('f1', 'alpha', {
        serverFileId: null,
        uploadPending: true,
        uploadStatus: 'uploading',
      }),
    ])
    expect(attachmentContextReadiness(
      pending,
      [{ fileId: 'f1', kind: 'file-asset' }],
    )).toMatchObject({ reason: 'upload_pending', status: 'pending' })

    const failed = stateWith([
      makeAsset('f1', 'alpha', {
        serverFileId: null,
        uploadError: 'storage unavailable',
        uploadStatus: 'failed',
      }),
    ])
    expect(attachmentContextReadiness(
      failed,
      [{ fileId: 'f1', kind: 'file-asset' }],
    )).toEqual({
      error: 'storage unavailable',
      reason: 'upload_failed',
      retryAssetIds: ['f1'],
      status: 'failed',
    })
  })

  it('keeps a metadata-only server attachment pending until its body load settles', () => {
    const state = stateWith([
      makeAsset('f1', 'alpha', {
        extractedText: '',
        preparedAt: '2026-01-01T00:00:00.000Z',
        preparedContentHash: 'sha256:prepared',
        preparedParserId: 'markitdown',
        preparedText: '',
        serverFileId: 'fl_1',
        uploadStatus: 'ready',
      }),
    ])
    const ref = [{ fileId: 'f1', kind: 'file-asset' }] as const

    expect(attachmentContextReadiness(state, ref)).toMatchObject({
      reason: 'upload_pending',
      status: 'pending',
    })
    expect(attachmentContextReadiness(state, ref, {
      bodyLoadStates: {
        f1: { error: 'body unavailable', status: 'failed' },
      },
    })).toMatchObject({
      error: 'body unavailable',
      reason: 'content_empty',
      status: 'failed',
    })
    expect(attachmentContextReadiness(state, ref, {
      assetBodyOverride: new Map([['f1', 'server body']]),
      requireContent: true,
    })).toMatchObject({ reason: null, status: 'ready' })
    expect(attachmentContextReadiness(state, ref, {
      assetBodyOverride: new Map([['f1', '']]),
      requireContent: true,
    })).toMatchObject({ reason: 'content_empty', status: 'failed' })
  })

  it('treats groups atomically and never drops a failed child silently', () => {
    const group: FileGroupRecord = {
      createdAt: '2026-01-01T00:00:00.000Z',
      id: 'g1',
      sectionId: 'file-section-temp',
      title: 'Dossier',
      updatedAt: '2026-01-01T00:00:00.000Z',
    }
    const state = stateWith([
      makeAsset('f1', 'alpha', {
        preparedAt: '2026-01-01T00:00:00.000Z',
        preparedContentHash: 'sha256:prepared',
        preparedParserId: 'markitdown',
        preparedText: 'alpha content',
        serverFileId: 'fl_1',
        uploadStatus: 'ready',
      }),
      makeAsset('f2', 'beta', {
        groupId: 'g1',
        uploadError: 'retry me',
        uploadStatus: 'failed',
      }),
    ], [group])
    state.fileAssets.f1.groupId = 'g1'

    const ref = [{ groupId: 'g1', kind: 'file-group' }] as const
    expect(attachmentContextReadiness(state, ref)).toEqual({
      error: 'retry me',
      reason: 'upload_failed',
      retryAssetIds: ['f2'],
      status: 'failed',
    })
    expect(chatAttachmentChipsFromRefs(state, ref)[0]).toMatchObject({
      readiness: 'failed',
      retryAssetIds: ['f2'],
    })

    expect(attachmentContextReadiness(stateWith([], [group]), ref)).toMatchObject({
      reason: 'group_empty',
      status: 'failed',
    })

    expect(attachmentContextReadiness(
      stateWith([], [{ ...group, lifecycleStatus: 'deleting' }]),
      ref,
    )).toMatchObject({
      reason: 'source_deleting',
      status: 'failed',
    })
  })

  it('never admits a bound client body without explicit server preparation', () => {
    const state = stateWith([
      makeAsset('f1', 'client-only', {
        extractedText: 'browser extracted body',
        parserId: 'markitdown',
        serverFileId: 'fl_1',
        uploadStatus: 'ready',
      }),
    ])
    const ref = [{ fileId: 'f1', kind: 'file-asset' }] as const

    expect(attachmentContextReadiness(state, ref)).toMatchObject({
      error: null,
      reason: 'server_preparation_missing',
      status: 'failed',
    })
    expect(attachmentContextReadiness(state, ref, {
      assetBodyOverride: new Map([['f1', 'browser extracted body']]),
      requireContent: true,
    })).toMatchObject({
      reason: 'server_preparation_missing',
      status: 'failed',
    })
  })

  it('never admits a local attachment body without a bound upload', () => {
    const state = stateWith([makeAsset('f1', 'alpha')])
    const ref = [{ fileId: 'f1', kind: 'file-asset' }] as const

    expect(attachmentContextReadiness(state, ref)).toMatchObject({
      reason: 'upload_not_bound',
      status: 'failed',
    })
    expect(attachmentContextReadiness(state, ref, {
      assetBodyOverride: new Map([['f1', 'alpha content']]),
      requireContent: true,
    })).toMatchObject({ reason: 'upload_not_bound', status: 'failed' })
  })
})

describe('projectChatRules', () => {
  it('normalizes legacy rules without new prompt-library fields', () => {
    const state = stateWithRules([makeRule('r1', 'legacy')])

    expect(projectChatRules(state)[0]).toMatchObject({
      category: 'instruction',
      includeInAutocomplete: true,
      linkedContextRefs: [],
      visibility: { agent: false, chat: true, editor: true },
    })
  })
})

describe('chatRuleOptions', () => {
  it('filters autocomplete options by surface visibility and autocomplete status', () => {
    const state = stateWithRules([
      makeRule('r1', 'chat-only', {
        category: 'instruction',
        visibility: { agent: false, chat: true, editor: false },
      }),
      makeRule('r2', 'editor-only', {
        category: 'function',
        visibility: { agent: false, chat: false, editor: true },
      }),
      makeRule('r3', 'hidden-autocomplete', {
        category: 'context',
        includeInAutocomplete: false,
        visibility: { agent: false, chat: true, editor: true },
      }),
    ])

    expect(chatRuleOptions(state, 'chat').map((rule) => rule.label)).toEqual(['chat-only'])
    expect(chatRuleOptions(state, 'editor').map((rule) => rule.label)).toEqual(['editor-only'])
    expect(chatRuleOptions(state).map((rule) => rule.category)).toEqual(['instruction', 'function', 'context'])
  })

  it('offers the Agent Desk what was switched on for it and what was made for the chat', () => {
    // The Agent Desk took the chat's place: a rule made for the chat counts
    // there, a rule for the Editor alone or one taken out of the suggestions
    // does not.
    const state = stateWithRules([
      makeRule('r1', 'for-the-agent', { visibility: { agent: true, chat: false, editor: false } }),
      makeRule('r2', 'for-the-chat', { visibility: { agent: false, chat: true, editor: false } }),
      makeRule('r3', 'for-the-editor', { visibility: { agent: false, chat: false, editor: true } }),
      makeRule('r4', 'unlisted', {
        includeInAutocomplete: false,
        visibility: { agent: true, chat: true, editor: true },
      }),
      makeRule('r5', 'as-it-comes'),
    ])
    expect(chatRuleOptions(state, 'agent').map((rule) => rule.label)).toEqual([
      'for-the-agent', 'for-the-chat', 'as-it-comes',
    ])
  })

  it('carries the server identity next to the local id', () => {
    // The chat keys attachments by the local id; the Agent Desk sends the
    // server template id. Both must be readable from one option.
    const state = stateWithRules([
      makeRule('rule-local', 'briefing', {
        serverComposedChars: 1_250,
        serverRevision: 3,
        serverTemplateId: 'pt_brief',
        visibility: { agent: true, chat: true, editor: true },
      }),
      makeRule('rule-unsynced', 'local'),
    ])
    expect(chatRuleOptions(state).map((rule) => [
      rule.ruleId, rule.serverTemplateId, rule.serverRevision, rule.composedChars,
    ])).toEqual([
      ['rule-local', 'pt_brief', 3, 1_250],
      ['rule-unsynced', undefined, undefined, undefined],
    ])
  })
})

describe('referenceDocsFromRefs', () => {
  it('maps file and research-report refs to ReferenceDoc DTOs and skips chat rules', () => {
    const base = stateWith([makeAsset('f1', 'alpha', { pageCount: 3 })])
    const report = {
      result: { markdown: 'report body' },
      runId: 'r1',
      status: 'completed',
      summary: { title: 'My Report' },
    } as unknown as ProjectState['researchRuns'][string]
    const state: ProjectState = {
      ...base,
      researchRunOrder: ['r1'],
      researchRuns: { r1: report },
    }
    const docs = referenceDocsFromRefs(state, [
      { fileId: 'f1', kind: 'file-asset' },
      { kind: 'research-report', runId: 'r1' },
      { kind: 'chat-rule', ruleId: 'does-not-exist' },
    ])
    expect(docs).toEqual([
      { content: 'alpha content', label: 'alpha', pageCount: 3, sizeBytes: 12 },
      { content: 'report body', label: 'my-report', pageCount: null, sizeBytes: undefined },
    ])
  })
})

describe('isResearchDeskRun', () => {
  it('excludes only knowledge-mode runs; research/direct_llm/legacy count as desk runs', () => {
    expect(isResearchDeskRun({ mode: 'knowledge' } as ResearchRunRecord)).toBe(false)
    expect(isResearchDeskRun({ mode: 'research' } as ResearchRunRecord)).toBe(true)
    expect(isResearchDeskRun({ mode: 'direct_llm' } as ResearchRunRecord)).toBe(true)
    // A run with no mode is a legacy record and stays visible as a report.
    expect(isResearchDeskRun({} as ResearchRunRecord)).toBe(true)
  })
})

describe('completedReportOptions', () => {
  it('offers research/direct_llm/legacy reports but never knowledge-mode runs', () => {
    const state = createEmptyProjectState()
    state.researchRuns = {
      r1: makeReportRun('r1', 'research'),
      r2: makeReportRun('r2', 'direct_llm'),
      r3: makeReportRun('r3', 'knowledge'),
      r4: makeReportRun('r4', undefined),
    }
    state.researchRunOrder = ['r1', 'r2', 'r3', 'r4']

    const runIds = completedReportOptions(state).map((option) => option.runId)

    // The editor "import report" + chat @research lists must match the desk:
    // knowledge runs (the "Wissen" thread) never leak in as importable reports.
    expect(runIds).toEqual(['r1', 'r2', 'r4'])
  })
})

describe('mentionableReportOptions', () => {
  it('hides an opted-out report from the @-source but keeps it resolvable as an attached chip', () => {
    const state = createEmptyProjectState()
    state.researchRuns = {
      r1: makeReportRun('r1', 'research'),
      r2: { ...makeReportRun('r2', 'research'), includeInAutocomplete: false },
    }
    state.researchRunOrder = ['r1', 'r2']

    // The @-mention source drops the opted-out report...
    expect(mentionableReportOptions(state).map((option) => option.runId)).toEqual(['r1'])
    // ...but the shared selector still resolves it, so a chat that already
    // attached r2 keeps rendering its chip (gate the source, not the resolver).
    expect(completedReportOptions(state).map((option) => option.runId)).toEqual(['r1', 'r2'])
  })
})

describe('researchRunToJob live-status events', () => {
  it('carries the record id through so the live rows key on a stable identity', () => {
    // Rows keyed on `${formattedTime}-${index}` break, because the formatter
    // has MINUTE resolution. Two consequences, both visible: within one minute
    // the keys stay identical as the 4-row window slides, so React reuses a row
    // for a different event; across a minute boundary every key changes at once
    // and the whole block remounts and re-animates. The stable identity is the
    // record's id, so it has to reach the view.
    const run = {
      events: [
        { createdAt: '2026-08-22T11:48:04.000Z', id: 'run-1-41', severity: 'info', title: 'Plane Suchanfragen' },
        { createdAt: '2026-08-22T11:48:57.000Z', id: 'run-1-42', severity: 'info', title: 'Durchsuche 6 Suchanfragen' },
      ],
      metrics: { claims: 0, queries: 0, rounds: '1/4', sources: 0 },
      phaseState: { activePhase: 'search', completedPhases: [] },
      runId: 'run-1',
      status: 'running',
      submittedAt: '2026-08-22T11:47:00.000Z',
      summary: { title: 'Frage' },
    } as unknown as Parameters<typeof researchRunToJob>[0]

    const job = researchRunToJob(run, 'de')

    expect(job.events.map((event) => event.id)).toEqual(['run-1-41', 'run-1-42'])
    // Same minute, so `time` alone could not have told the two rows apart.
    expect(new Set(job.events.map((event) => event.time)).size).toBe(1)
  })
})

describe('researchRunToJob report profile', () => {
  const runWith = (agentOverrides: Record<string, unknown>) => ({
    agentOverrides,
    events: [],
    metrics: { claims: 0, queries: 0, rounds: '0 / 2', sources: 0 },
    phaseState: { activePhase: 'analysis', completedPhases: [] },
    runId: 'run-profile',
    status: 'completed',
    submittedAt: '2026-08-22T11:47:00.000Z',
    summary: { title: 'Frage' },
  }) as unknown as Parameters<typeof researchRunToJob>[0]

  it.each([
    // The server stores the request as it admitted it.
    [{ report_profile: 'compact' }, 'compact'],
    // A run the demo starts in the browser keeps the request the composer
    // built, in the client's own spelling.
    [{ reportProfile: 'schnell' }, 'schnell'],
    [{ report_profile: 'deep', reportProfile: 'schnell' }, 'deep'],
  ])('reads the profile a run was asked for from %o', (agentOverrides, profile) => {
    expect(researchRunToJob(runWith(agentOverrides), 'de').reportProfile).toBe(profile)
  })

  it.each([
    // A run started without a profile (an API run) is not given one by guess.
    [{}],
    [{ report_profile: 'tief' }],
    [{ reportProfile: 7 }],
  ])('names no profile for %o', (agentOverrides) => {
    expect(researchRunToJob(runWith(agentOverrides), 'de').reportProfile).toBeUndefined()
  })
})
