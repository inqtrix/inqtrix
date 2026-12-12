import { describe, expect, it } from 'vitest'

import { createEmptyProjectState } from './seedProject'
import { chatAttachmentChipsFromRefs, fileGroupMentionLabels, fileGroupMentionOptions } from './selectors'
import type { ProjectState } from './types'

const NOW = '2026-07-15T12:00:00.000Z'

function withGroups(titles: readonly string[]): ProjectState {
  const ids = titles.map((_title, index) => `group-${index + 1}`)
  return {
    ...createEmptyProjectState(),
    fileGroupOrder: ids,
    fileGroups: Object.fromEntries(ids.map((id, index) => [
      id,
      { createdAt: NOW, id, sectionId: 'section-1', title: titles[index] ?? '', updatedAt: NOW },
    ])),
  }
}

function resolvedInTheMenu(state: ProjectState, handle: string | undefined): string | undefined {
  return fileGroupMentionOptions(state).find((option) => option.label === handle)?.groupId
}

describe('the handle a file group shows', () => {
  it('resolves in the mention menu to the same group, a title with umlauts included', () => {
    const state = withGroups(['Verträge für Bürger'])
    const handle = fileGroupMentionLabels(state).get('group-1')

    expect(handle).toBe('vertrage-fur-burger')
    expect(resolvedInTheMenu(state, handle)).toBe('group-1')
  })

  it('stays apart for two groups of one title, in the menu and on the chip of an attachment', () => {
    const state = withGroups(['Verträge', 'Verträge'])
    const labels = fileGroupMentionLabels(state)

    expect(new Set(labels.values()).size).toBe(2)
    for (const groupId of ['group-1', 'group-2']) {
      const handle = labels.get(groupId)
      expect(resolvedInTheMenu(state, handle)).toBe(groupId)
      const [chip] = chatAttachmentChipsFromRefs(state, [{ groupId, kind: 'file-group' }])
      expect(chip?.label).toBe(`@filegroups:${handle}`)
    }
  })
})
