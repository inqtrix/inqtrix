import { describe, expect, it, vi } from 'vitest'

import { Binoculars, Database, FileText, Library, Waypoints } from '@/components/icons'
import { searchActions, type ActionHandles } from '@/features/search/searchActions'
import { translations } from '@/i18n/translations'
import { FRAME_VIEWS } from '../types'
import { LIBRARY_PLACES, PLACE_BY_VIEW, PLACES, SURFACES, placeOfShare } from './places'

const t = translations.de

function handles(): ActionHandles {
  return {
    appearance: { now: 'light', set: vi.fn() },
    language: { now: 'de', set: vi.fn() },
    newDocument: vi.fn(),
    newResearch: vi.fn(),
    newSession: vi.fn(),
    newTemplate: { kinds: [], open: vi.fn() },
    openPlace: vi.fn(),
    settings: { keys: 'Strg ,', open: vi.fn() },
    toggleSidebar: vi.fn(),
    upload: vi.fn(),
  }
}

// The question: does every list the frame, the search and the shares read
// say what it said while each stood in a file of its own? All of them come
// from the one list of places now.
describe('the one list of places', () => {
  it('gives the frame its views, the switch its surfaces and the library its places', () => {
    expect([...FRAME_VIEWS]).toEqual(['agent', 'editor', 'database', 'deep-research', 'prompt-library'])
    expect(SURFACES).toEqual(['agent', 'editor'])
    expect([PLACE_BY_VIEW.agent.icon, PLACE_BY_VIEW.editor.icon]).toEqual([Waypoints, FileText])
    expect(LIBRARY_PLACES.map((place) => [place.view, place.icon, place.label(t)])).toEqual([
      ['database', Database, t.navigation.database],
      ['deep-research', Binoculars, t.navigation.deepResearch],
      ['prompt-library', Library, t.navigation.promptLibrary],
    ])
    expect(PLACES.filter((place) => place.takesRequests).map((place) => place.view)).toEqual(['database', 'prompt-library'])
  })

  it('gives the search a line for every place under the id it remembers', () => {
    const lines = searchActions(handles(), t).filter((action) => action.id.startsWith('place-'))
    expect(lines.map((line) => [line.id, line.icon, line.title])).toEqual([
      ['place-agent', Waypoints, 'Agent Desk öffnen'],
      ['place-editor', FileText, 'Editor öffnen'],
      ['place-database', Database, 'Ressourcen öffnen'],
      ['place-research', Binoculars, 'Deep Research öffnen'],
      ['place-templates', Library, 'Vorlagen öffnen'],
    ])
  })

  it('opens an accepted share at the place that keeps its kind', () => {
    expect(placeOfShare('editor_document')).toBe('editor')
    expect(placeOfShare('prompt_template')).toBe('prompt-library')
    expect(placeOfShare('skill_template')).toBe('prompt-library')
    // These two went to views the app no longer has, and so to the Agent Desk.
    expect(placeOfShare('knowledge_collection')).toBe('database')
    expect(placeOfShare('run')).toBe('deep-research')
    expect(placeOfShare('agent_session')).toBe('agent')
  })
})
