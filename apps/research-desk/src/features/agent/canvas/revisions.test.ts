import { describe, expect, it } from 'vitest'

import { translations } from '@/i18n/translations'
import { revisionLabelKey, selectableRevisions } from './revisions'

const entry = (revision: number, status: string) => ({ revision, status })

describe('selectableRevisions', () => {
  it('lists finished writes and user edits, never the streaming flushes', () => {
    // Otherwise a fresh memo lists "Revision 22" with fragments at 1 and
    // 3 — every section flush becomes a version to pick.
    const history = [
      entry(22, 'ready'),
      entry(21, 'ready'),
      ...Array.from({ length: 19 }, (_, index) => entry(20 - index, 'writing')),
      entry(1, 'writing'),
    ]
    expect(selectableRevisions(history, 22).map((e) => e.revision)).toEqual([22, 21])
  })

  it('always keeps the current revision, even while it is still being written', () => {
    const history = [entry(3, 'writing'), entry(2, 'writing'), entry(1, 'ready')]
    expect(selectableRevisions(history, 3).map((e) => e.revision)).toEqual([3, 1])
  })

  it('offers nothing to pick when only one version remains', () => {
    expect(selectableRevisions([entry(5, 'ready'), entry(4, 'writing')], 5)).toEqual([])
    expect(selectableRevisions(undefined, 1)).toEqual([])
  })

  it('lists the draft a review started from and the text a stop left, each under its own name', () => {
    // The published answer of a reviewed run: draft, the publication's empty
    // start, the reviewed text; a stopped one keeps its cut text.
    const reviewed = [entry(3, 'ready'), entry(2, 'writing'), entry(1, 'draft')]
    expect(selectableRevisions(reviewed, 3).map((e) => [e.revision, revisionLabelKey(e.status)])).toEqual([
      [3, 'revision'],
      [1, 'revisionDraft'],
    ])
    expect(revisionLabelKey('interrupted')).toBe('revisionInterrupted')
    const words = translations.de.agent.canvas
    expect([words.revisionDraft, words.revisionInterrupted, translations.en.agent.canvas.revisionDraft]).toEqual([
      'Revision {revision} · Entwurf',
      'Revision {revision} · abgebrochen',
      'Revision {revision} · draft',
    ])
  })
})
