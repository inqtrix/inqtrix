import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { FileAssetRecord } from '@/features/project/types'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { FileState } from './FileListRow'
import type { FileKnowledge, FileWay } from './resourcesModel'

// The question: does a file say its state as a dot and its words, green only
// where the agent finds it, yellow where a person has to do something, and
// quiet while it rests or is on its way?

const asset: FileAssetRecord = {
  createdAt: '2026-07-23T08:00:00.000Z',
  extractedText: 'Canonical text',
  fileName: 'notes.pdf',
  groupId: null,
  id: 'file-1',
  label: 'notes',
  mimeType: 'application/pdf',
  origin: 'library',
  pageCount: 1,
  parseStatus: 'parsed',
  parseWarning: null,
  sectionId: 'section-1',
  sizeBytes: 128,
  textTruncated: false,
  title: 'Notes.pdf',
  updatedAt: '2026-07-23T08:00:00.000Z',
}

const REST: FileWay = { kind: 'rest' }
const NONE: FileKnowledge = { kind: 'none' }

/** Kind, tone and words of the state a file says, and what follows the words. */
function said(knowledge: FileKnowledge, way: FileWay = REST, file: FileAssetRecord = asset) {
  const markup = renderToStaticMarkup(
    <LocaleProvider initialLocale="de"><FileState asset={file} knowledge={knowledge} way={way} /></LocaleProvider>,
  )
  const state = /^<span([^>]*)>/.exec(markup)![1]
  return {
    dot: state.includes('inqtrix-state'),
    kind: /data-file-state="([\w-]+)"/.exec(state)?.[1],
    more: />(\+\d+)</.exec(markup)?.[1] ?? null,
    tone: /data-state-tone="(\w+)"/.exec(state)?.[1] ?? 'rest',
    words: /data-file-words="[^"]*">([^<]*)</.exec(markup)?.[1],
  }
}

describe('FileState', () => {
  it('names the index that holds the file, in green, and counts further ones', () => {
    expect(said({ kind: 'in', more: 0, title: 'EU-Recht' })).toEqual({ dot: true, kind: 'in', more: null, tone: 'done', words: 'EU-Recht' })
    expect(said({ kind: 'in', more: 2, title: 'EU-Recht' }).more).toBe('+2')
  })

  it('stays quiet where the file rests outside the knowledge or is on its way into it', () => {
    expect(said(NONE)).toEqual({ dot: true, kind: 'none', more: null, tone: 'rest', words: 'Nicht im Wissen' })
    expect(said({ kind: 'joining', title: 'EU-Recht' })).toMatchObject({ kind: 'joining', tone: 'rest', words: 'Wird aufgenommen' })
    expect(said({ kind: 'waiting', title: 'EU-Recht' })).toMatchObject({ kind: 'waiting', tone: 'rest', words: 'Vorgemerkt für „EU-Recht“' })
    expect(said(NONE, { kind: 'coming', step: 'reading' })).toMatchObject({ kind: 'coming', tone: 'rest', words: 'Wird gelesen' })
    expect(said(NONE, { kind: 'leaving' })).toMatchObject({ kind: 'leaving', tone: 'rest', words: 'Wird gelöscht' })
  })

  it('asks for attention where something failed or the file has no text', () => {
    expect(said(NONE, { kind: 'leave-failed' })).toMatchObject({ kind: 'leave-failed', tone: 'attention', words: 'Löschen gescheitert' })
    expect(said(NONE, { kind: 'upload-failed' })).toMatchObject({ kind: 'upload-failed', tone: 'attention', words: 'Hochladen gescheitert' })
    expect(said({ kind: 'no-text', title: 'EU-Recht' })).toMatchObject({ kind: 'no-text', tone: 'attention', words: 'Kein Text' })
    expect(said(NONE, REST, { ...asset, parseStatus: 'error' })).toMatchObject({ kind: 'no-text', tone: 'attention', words: 'Kein Text' })
  })

  it('says where a file is on its way before whether the agent finds it', () => {
    expect(said({ kind: 'in', more: 0, title: 'EU-Recht' }, { kind: 'leaving' }).kind).toBe('leaving')
  })
})
