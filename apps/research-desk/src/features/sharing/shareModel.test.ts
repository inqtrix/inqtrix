import { describe, expect, it } from 'vitest'
import {
  personLabel,
  selectableSearchResults,
  sharePermissionLabel,
  sharePermissionsForResource,
  toggleSelectedUser,
} from './shareModel'
import type { UserSearchResult } from './types'

const user = (id: string): UserSearchResult => ({
  display_name: null,
  email: `${id}@example.com`,
  id,
})

describe('toggleSelectedUser', () => {
  it('adds unknown users and removes already-selected ones', () => {
    const once = toggleSelectedUser([], user('u1'))
    expect(once.map((entry) => entry.id)).toEqual(['u1'])
    expect(toggleSelectedUser(once, user('u1'))).toEqual([])
  })
})

describe('selectableSearchResults', () => {
  it('hides users who already hold a share or are picked', () => {
    const results = [user('u1'), user('u2')]
    expect(
      selectableSearchResults(results, new Set(['u1'])).map((entry) => entry.id),
    ).toEqual(['u2'])
  })
})

describe('personLabel', () => {
  it('prefers the display name, then email, then the fallback', () => {
    expect(personLabel('Alice B', 'a@example.com', 'sub')).toBe('Alice B')
    expect(personLabel('  ', 'a@example.com', 'sub')).toBe('a@example.com')
    expect(personLabel(null, null, 'sub')).toBe('sub')
  })
})

describe('resource-specific sharing policy', () => {
  it('offers suggest only for editor documents', () => {
    expect(sharePermissionsForResource('editor_document')).toEqual([
      'view',
      'suggest',
      'edit',
    ])
    for (const resourceType of [
      'run',
      'knowledge_collection',
      'prompt_template',
      'skill_template',
    ]) {
      expect(sharePermissionsForResource(resourceType)).toEqual(['view', 'edit'])
    }
  })

  it('labels suggest', () => {
    expect(sharePermissionLabel('suggest', 'en', {
      edit: 'Edit',
      view: 'View',
    })).toBe('Suggest')
  })
})
