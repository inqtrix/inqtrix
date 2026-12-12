import { afterEach, describe, expect, it, vi } from 'vitest'

import type { AgentRunRecord, AgentSessionRecord } from '@/features/agent/model'
import type { ResearchEntry } from '@/features/deepResearch/researchLibrary'
import type { EditorDocumentRecord, EditorFolderRecord } from '@/features/project/types'

import { Database, Layers, Settings } from '@/components/icons'
import { typeMeta } from '@/features/fileLibrary/helpers'
import type { FileAssetRecord, FileLibrarySectionRecord, VectorIndexRecord } from '@/features/project/types'
import type { TemplateItem } from '@/features/promptLibrary/templates'
import type { KnowledgeCollectionInfo } from '@/features/researchRuns/types'
import { sectionAvailability, sectionsOf, tokensAvailable } from '@/features/settings/settingsSections'
import { translations } from '@/i18n/translations'

import { searchEntries } from './searchCore'
import { asksForSearch, asksForSettings, isApplePlatform, searchShortcut, settingsShortcut } from './searchShortcut'
import {
  collectionItems,
  documentItems,
  fileItems,
  indexItems,
  researchItems,
  sessionItems,
  settingsItems,
  templateSearchItems,
} from './searchSources'

const now = new Date(2026, 10, 25, 21, 30).getTime()
const at = (day: number, hour = 12) => new Date(2026, 10, day, hour, 0).toISOString()

const session = (id: string, fields: Partial<AgentSessionRecord> = {}): AgentSessionRecord => ({
  createdAt: at(20),
  groupId: null,
  id,
  metadataHydrated: true,
  runIds: [],
  title: `Sitzung ${id}`,
  updatedAt: at(20),
  ...fields,
}) as AgentSessionRecord
const run = (runId: string, question: string, createdAt: string): AgentRunRecord => ({ createdAt, question, runId }) as AgentRunRecord

// The question each test answers: does each group offer what its place in
// the app shows, found by what the app holds without opening it?
describe('sessionItems', () => {
  const sessions = {
    a: session('a', { runIds: ['r1', 'r2'], title: 'Batteriespeicher' }),
    deleting: session('deleting', { deletion: { status: 'deleting' } as AgentSessionRecord['deletion'] }),
    research: session('research', { kind: 'deep-research' }),
  }
  const runs = { r1: run('r1', 'Welche Speicher lohnen sich?', at(24)), r2: run('r2', '  Und im Winter?  ', at(25, 9)) }
  const opened: string[] = []
  const items = sessionItems({ locale: 'de', now, onOpen: (id) => opened.push(id), order: ['research', 'deleting', 'a'], runs, sessions })

  it('offers the conversations only: no research and none being deleted', () => {
    expect(items.map((item) => item.id)).toEqual(['a'])
  })

  it('finds a conversation by the questions of its turns and says when it was last spoken in', () => {
    expect(items[0].details).toEqual(['Welche Speicher lohnen sich?', 'Und im Winter?'])
    expect(items[0].hint).toBe('09:00')
    expect(items[0].recency).toBe(Date.parse(at(25, 9)))
  })

  it('opens the conversation it stands for', () => {
    items[0].run()
    expect(opened).toEqual(['a'])
  })
})

describe('researchItems', () => {
  const entry = (id: string, fields: Partial<ResearchEntry>): ResearchEntry => ({
    createdAt: at(18),
    end: 'done',
    figures: { minutes: null } as ResearchEntry['figures'],
    id,
    question: 'Was gilt?',
    title: `Recherche ${id}`,
    ...fields,
  }) as ResearchEntry
  const items = (entries: ResearchEntry[]) => researchItems({
    entries,
    locale: 'de',
    now,
    onOpen: () => undefined,
    running: 'läuft',
    t: translations.de,
  })

  it('says that a research runs, but only once its runs are known', () => {
    expect(items([entry('running', { end: 'running' }), entry('pending', { end: 'running', pending: true }), entry('done', {})])
      .map((item) => item.hint)).toEqual(['läuft', '18. Nov.', '18. Nov.'])
  })

  it('tells two researches of one question apart by how long and how deep they went, as the card does', () => {
    const minutes = (value: number) => ({ minutes: value }) as ResearchEntry['figures']
    expect(items([
      entry('deep', { depth: 'tief', figures: minutes(3) }),
      entry('quick', { figures: minutes(1) }),
      entry('thorough', { depth: 'gruendlich', figures: minutes(8) }),
    ]).map((item) => item.hint)).toEqual(['18. Nov. · 3 Min · Tief', '18. Nov. · 1 Min', '18. Nov. · 8 Min · Gründlich'])
    // That hint stands whole; the hints of other groups give way first.
    expect(items([entry('one', {})]).map((item) => item.hintWhole)).toEqual([true])
  })

  it('finds a research by its question, unless the question is its title', () => {
    expect(items([entry('own', { question: 'Welche Förderung?' }), entry('same', { question: 'Recherche same' })])
      .map((item) => item.details)).toEqual([['Welche Förderung?'], []])
  })
})

describe('documentItems', () => {
  it('names the folder a document is in', () => {
    const folders = { f: { createdAt: at(1), id: 'f', title: 'Verträge', updatedAt: at(1) } satisfies EditorFolderRecord }
    const documents = [
      { folderId: 'f', id: 'd1', title: 'Rahmenvertrag', updatedAt: at(24) },
      { folderId: null, id: 'd2', title: 'Notizen', updatedAt: at(23) },
    ] as EditorDocumentRecord[]
    const items = documentItems({ documents, folders, onOpen: () => undefined })
    expect(items.map((item) => [item.title, item.hint])).toEqual([['Rahmenvertrag', 'Verträge'], ['Notizen', undefined]])
  })
})

describe('fileItems, indexItems and collectionItems', () => {
  it('names the collection a file is in, shows the icon of its kind and leaves out a file on its way out', () => {
    const sections = { s: { title: 'Rechtliche Grundlagen' } as FileLibrarySectionRecord }
    const assets = [
      { fileName: 'Notizen.txt', id: 'f1', sectionId: 's', updatedAt: at(24) },
      { fileName: 'Alt.pdf', id: 'f2', lifecycleStatus: 'deleting', sectionId: 's', updatedAt: at(23) },
      { fileName: 'Ohne.pdf', id: 'f3', sectionId: 'gone', updatedAt: at(22) },
    ] as FileAssetRecord[]
    const items = fileItems({ assets, onOpen: () => undefined, sections })
    expect(items.map((item) => [item.title, item.hint])).toEqual([['Notizen.txt', 'Rechtliche Grundlagen'], ['Ohne.pdf', undefined]])
    expect(items.map((item) => item.icon)).toEqual([typeMeta(assets[0]).Icon, typeMeta(assets[2]).Icon])
  })

  it('says how many files an index holds', () => {
    const indexes = [{ id: 'i', members: [{}, {}, {}], title: 'EU-Recht', updatedAt: at(20) }] as unknown as VectorIndexRecord[]
    const [item] = indexItems({ files: (count) => `${count} Dateien`, indexes, onOpen: () => undefined })
    expect([item.title, item.hint, item.icon]).toEqual(['EU-Recht', '3 Dateien', Layers])
  })

  it('offers the collections of the server the knowledge shows beside the indexes, by their name with their documents, and not the storage of an index a second time', () => {
    const collection = (id: string, name: string, documents: number): KnowledgeCollectionInfo => ({
      access: { mode: 'owner' },
      created_at: 1_795_100_000,
      document_count: documents,
      embedding_dim: 1_536,
      embedding_model: 'text-embedding-3-small',
      id,
      name,
    })
    const opened: string[] = []
    const items = collectionItems({
      collections: [collection('c-rules', 'Richtlinien der Abteilung', 10), collection('c-stored', 'EU-Recht', 3)],
      documents: (count) => `${count} Dokumente`,
      indexes: [{ serverCollectionId: 'c-stored' }],
      onOpen: (id) => opened.push(id),
    })
    expect(items.map((item) => [item.title, item.hint, item.icon])).toEqual([['Richtlinien der Abteilung', '10 Dokumente', Database]])
    // The server counts in seconds, the search in milliseconds.
    expect(items[0].recency).toBe(1_795_100_000_000)
    items[0].run()
    expect(opened).toEqual(['c-rules'])
  })
})

describe('templateSearchItems and settingsItems', () => {
  it('finds a template by the name one calls it by and by what its card says, and shows that name', () => {
    const items = [{ callName: '@rules:briefing', key: 'rule:1', kind: 'instruction', text: 'Kurz und klar.', title: 'Executive Briefing', updatedAt: 7 }] as TemplateItem[]
    const [item] = templateSearchItems({ items, onOpen: () => undefined })
    expect([item.hint, item.keywords, item.details, item.recency]).toEqual(['@rules:briefing', ['@rules:briefing'], ['Kurz und klar.'], 7])
  })

  it('names the window a section stands in and leaves the keyboard to that window', () => {
    const opened: string[] = []
    const [item] = settingsItems({ sections: [{ icon: Settings, id: 'settings:general', label: 'Allgemein', open: () => opened.push('general'), window: 'Einstellungen' }] })
    expect([item.title, item.hint, item.focus]).toEqual(['Allgemein', 'Einstellungen', 'own'])
    item.run()
    expect(opened).toEqual(['general'])
  })

  it('finds a section by the name of the group its window lists it under, not only by its own', () => {
    const items = settingsItems({
      sections: [
        { group: 'Konto', icon: Settings, id: 'settings:security', label: 'Sicherheit', open: () => undefined, window: 'Einstellungen' },
        { group: 'App', icon: Settings, id: 'settings:appearance', label: 'Darstellung', open: () => undefined, window: 'Einstellungen' },
      ],
    })
    expect(items.map((item) => item.keywords)).toEqual([['Konto'], ['App']])
    expect(searchEntries(items, 'konto').map((match) => match.entry.title)).toEqual(['Sicherheit'])
  })

  it('offers the sections the windows list: the administration only to whoever administers, tokens only where there are any', () => {
    const none = { instanceAdmin: false, quotaAdmin: false, sharing: null, tokens: false }
    expect(sectionsOf('admin', none)).toEqual([])
    expect(sectionsOf('settings', none).map((section) => section.id)).not.toContain('access-tokens')
    expect(sectionsOf('settings', { ...none, tokens: true }).map((section) => section.id)).toContain('access-tokens')
    expect(sectionsOf('admin', { ...none, instanceAdmin: true }).map((section) => section.id)).toContain('admin-users')
    expect(tokensAvailable({ authenticated: false, isDemoMode: true, patAvailable: false })).toBe(true)
    expect(tokensAvailable({ authenticated: true, isDemoMode: false, patAvailable: undefined })).toBe(true)
    expect(tokensAvailable({ authenticated: true, isDemoMode: false, patAvailable: false })).toBe(false)
    expect(tokensAvailable({ authenticated: false, isDemoMode: false, patAvailable: true })).toBe(false)
  })

  it('reads which sections a person has from one answer, for the windows and the search alike', () => {
    const answer = (overrides: Partial<Parameters<typeof sectionAvailability>[0]> = {}) => sectionAvailability({
      authenticated: false,
      instanceAdmin: false,
      isDemoMode: false,
      patAvailable: undefined,
      quota: { demo: false, enabled: false },
      sharing: null,
      ...overrides,
    })
    expect(answer()).toEqual({ instanceAdmin: false, quotaAdmin: false, sharing: null, tokens: false })
    expect(answer({ authenticated: true, instanceAdmin: true, quota: { demo: false, enabled: true } }))
      .toEqual({ instanceAdmin: true, quotaAdmin: true, sharing: null, tokens: true })
    expect(answer({ isDemoMode: true, quota: { demo: true, enabled: true } }))
      .toEqual({ instanceAdmin: false, quotaAdmin: true, sharing: null, tokens: true })
    // Where the server meters, only whoever administers has the quotas.
    expect(answer({ authenticated: true, quota: { demo: false, enabled: true } }).quotaAdmin).toBe(false)
  })
})

describe('the key of the settings', () => {
  const press = (fields: Partial<KeyboardEvent>) => ({ altKey: false, ctrlKey: false, isComposing: false, key: ',', metaKey: false, shiftKey: false, ...fields })

  it('is ⌘ , on an Apple keyboard and Control , on any other', () => {
    expect(asksForSettings(press({ metaKey: true }), true)).toBe(true)
    expect(asksForSettings(press({ ctrlKey: true }), false)).toBe(true)
    expect(asksForSettings(press({ ctrlKey: true }), true)).toBe(false)
    expect(asksForSettings(press({ ctrlKey: true, key: 'k' }), false)).toBe(false)
    expect(settingsShortcut('Strg', false)).toBe('Strg ,')
    expect(settingsShortcut('Strg', true)).toBe('⌘ ,')
  })
})

describe('the key of the search', () => {
  const press = (fields: Partial<KeyboardEvent>) => ({ altKey: false, ctrlKey: false, isComposing: false, key: 'k', metaKey: false, shiftKey: false, ...fields })

  it('is ⌘ K on an Apple keyboard and Control K on any other, without further keys', () => {
    expect(asksForSearch(press({ metaKey: true }), true)).toBe(true)
    expect(asksForSearch(press({ ctrlKey: true }), true)).toBe(false)
    expect(asksForSearch(press({ ctrlKey: true }), false)).toBe(true)
    expect(asksForSearch(press({ ctrlKey: true, key: 'K' }), false)).toBe(true)
    expect(asksForSearch(press({ metaKey: true }), false)).toBe(false)
    expect(asksForSearch(press({ ctrlKey: true, shiftKey: true }), false)).toBe(false)
    expect(asksForSearch(press({ ctrlKey: true, isComposing: true }), false)).toBe(false)
    expect(asksForSearch(press({ ctrlKey: true, key: 'j' }), false)).toBe(false)
  })

  it('names itself as a key hint and for assistive technology', () => {
    expect(searchShortcut('Strg', false)).toEqual({ keys: 'Control+K', label: 'Strg K' })
    expect(searchShortcut('Strg', true)).toEqual({ keys: 'Meta+K', label: '⌘ K' })
  })

  it('takes a key event without a key for no key of the app', () => {
    // A browser sends such an event when a suggestion of its own is taken.
    const keyless = { ...press({ ctrlKey: true }), key: undefined as unknown as string }
    expect(() => asksForSearch(keyless, false)).not.toThrow()
    expect(asksForSearch(keyless, false)).toBe(false)
    expect(asksForSettings(keyless, false)).toBe(false)
  })
})

describe('isApplePlatform', () => {
  afterEach(() => {
    vi.unstubAllGlobals()
  })

  it('knows the keyboards of Apple by the platform the browser names', () => {
    for (const [platform, apple] of [['MacIntel', true], ['iPhone', true], ['iPad', true], ['Win32', false], ['Linux x86_64', false]] as const) {
      vi.stubGlobal('navigator', { platform, userAgent: '' })
      expect(isApplePlatform(), platform).toBe(apple)
    }
  })

  it('reads the browser name where no platform is named', () => {
    vi.stubGlobal('navigator', { platform: '', userAgent: 'Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0)' })
    expect(isApplePlatform()).toBe(true)
    vi.stubGlobal('navigator', { platform: '', userAgent: 'Mozilla/5.0 (X11; Linux x86_64)' })
    expect(isApplePlatform()).toBe(false)
  })
})
