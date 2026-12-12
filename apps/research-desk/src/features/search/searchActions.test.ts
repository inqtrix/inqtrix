import { describe, expect, it, vi } from 'vitest'

import { translations } from '@/i18n/translations'

import { actionItems, searchActions, type ActionHandles } from './searchActions'

const t = translations.de

function handles(overrides: Partial<ActionHandles> = {}): ActionHandles {
  return {
    admin: vi.fn(),
    appearance: { now: 'light', set: vi.fn() },
    createIndex: vi.fn(),
    language: { now: 'de', set: vi.fn() },
    newDocument: vi.fn(),
    newResearch: vi.fn(),
    newSession: vi.fn(),
    newTemplate: { kinds: ['instruction', 'function', 'context', 'skill'], open: vi.fn() },
    openPlace: vi.fn(),
    settings: { keys: 'Strg ,', open: vi.fn() },
    toggleSidebar: vi.fn(),
    upload: vi.fn(),
    ...overrides,
  }
}

const titles = (list: ReturnType<typeof searchActions>) => list.map((action) => action.title)

// The question each test answers: does the search offer exactly the actions
// a person can take here, each doing what it says with the app's own handle?
describe('searchActions', () => {
  it('offers the five one reaches for most before anything is typed', () => {
    expect(titles(searchActions(handles(), t).filter((action) => action.suggested)))
      .toEqual(['Neue Sitzung', 'Neue Deep Research', 'Neues Dokument', 'Dateien hochladen', 'Einstellungen öffnen'])
  })

  it('offers the other appearances and languages, not the one in use', () => {
    const list = titles(searchActions(handles(), t))
    expect(list).toContain('Darstellung: Dunkel')
    expect(list).toContain('Darstellung: System')
    expect(list).not.toContain('Darstellung: Hell')
    expect(list).toContain('Sprache: English')
    expect(list).not.toContain('Sprache: Deutsch')
  })

  it('leaves out what has no handle here: the administration, an index without knowledge, skills without any', () => {
    const list = titles(searchActions(handles({
      admin: undefined,
      createIndex: undefined,
      newTemplate: { kinds: ['instruction', 'function', 'context'], open: vi.fn() },
    }), t))
    expect(list).not.toContain('Admin öffnen')
    expect(list).not.toContain('Index erstellen')
    expect(list).not.toContain('Skill erstellen')
    expect(list).toContain('Anweisung erstellen')
  })

  it('runs each action with its handle', () => {
    const own = handles()
    const list = searchActions(own, t)
    const run = (title: string) => list.find((action) => action.title === title)!.run()
    run('Darstellung: Dunkel')
    expect(own.appearance.set).toHaveBeenCalledWith('dark')
    run('Sprache: English')
    expect(own.language.set).toHaveBeenCalledWith('en')
    run('Kontextpaket erstellen')
    expect(own.newTemplate.open).toHaveBeenCalledWith('context')
    run('Ressourcen öffnen')
    expect(own.openPlace).toHaveBeenCalledWith('database')
    run('Dateien hochladen')
    expect(own.upload).toHaveBeenCalledTimes(1)
  })

  it('runs every action with its own handle, once each', () => {
    const own = handles()
    const list = searchActions(own, t)
    const byId = (id: string) => list.find((action) => action.id === id)!.run()
    // Each of the actions one reaches for most, by its own id.
    byId('new-session')
    expect(own.newSession).toHaveBeenCalledTimes(1)
    expect(own.newResearch).not.toHaveBeenCalled()
    byId('new-research')
    expect(own.newResearch).toHaveBeenCalledTimes(1)
    byId('new-document')
    expect(own.newDocument).toHaveBeenCalledTimes(1)
    expect(own.openPlace).not.toHaveBeenCalled()
    byId('settings')
    expect(own.settings.open).toHaveBeenCalledTimes(1)
    expect(own.admin).not.toHaveBeenCalled()
    // Then all the others: every handle is called by its action alone.
    for (const action of list) {
      if (!['new-session', 'new-research', 'new-document', 'settings'].includes(action.id)) action.run()
    }
    expect(own.createIndex).toHaveBeenCalledTimes(1)
    expect(own.admin).toHaveBeenCalledTimes(1)
    expect(own.toggleSidebar).toHaveBeenCalledTimes(1)
    expect(own.upload).toHaveBeenCalledTimes(1)
    expect(vi.mocked(own.newTemplate.open).mock.calls.map(([kind]) => kind)).toEqual(['instruction', 'function', 'context', 'skill'])
    expect(vi.mocked(own.openPlace).mock.calls.map(([view]) => view))
      .toEqual(['agent', 'editor', 'database', 'deep-research', 'prompt-library'])
    expect(vi.mocked(own.appearance.set).mock.calls.map(([mode]) => mode)).toEqual(['dark', 'system'])
    expect(vi.mocked(own.language.set).mock.calls.map(([locale]) => locale)).toEqual(['en'])
    expect([own.newSession, own.newResearch, own.newDocument, own.settings.open].map((handle) => vi.mocked(handle).mock.calls.length))
      .toEqual([1, 1, 1, 1])
  })

  it('names the key of the settings and is found by words it does not show', () => {
    const settings = searchActions(handles(), t).find((action) => action.id === 'settings')
    expect(settings?.keys).toBe('Strg ,')
    expect(searchActions(handles(), t).find((action) => action.id === 'appearance-dark')?.keywords).toContain('Theme')
  })
})

describe('actionItems', () => {
  it('keeps the order of the actions among equal matches and leaves the keyboard to them', () => {
    const items = actionItems(searchActions(handles(), t))
    expect(items[0].recency).toBeGreaterThan(items[1].recency)
    expect(new Set(items.map((item) => item.focus))).toEqual(new Set(['own']))
    expect(items.find((item) => item.id === 'settings')?.keys).toBe('Strg ,')
  })
})
