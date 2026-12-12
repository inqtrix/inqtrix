import { describe, expect, it } from 'vitest'

import type { FileAssetRecord, FileGroupRecord } from '@/features/project/types'
import { choiceTree, toggleFile, toggleSet } from './fileChoiceModel'

// The question: does a choice of files show the library as its collections
// and groups, offer only the files that are not in yet, and say with the
// check of a set whether all, some or none of it is chosen? Does a search
// keep only what holds its words, does the check of a set then cover only
// what it shows, and does the choice know when what a person looks for is
// in already?

const file = (id: string, sectionId: string, groupId: string | null = null, name = `${id}.pdf`): FileAssetRecord => ({
  fileName: name,
  groupId,
  id,
  label: id,
  sectionId,
} as FileAssetRecord)

const sections = [
  { id: 'law', title: 'Recht' },
  { id: 'market', title: 'Markt' },
  { id: 'empty', title: 'Leer' },
]
const groups = [
  { id: 'g1', sectionId: 'law', title: 'Verträge' },
  { id: 'g2', sectionId: 'law', title: 'Ohne Dateien' },
] as FileGroupRecord[]
const files = [
  file('a', 'law'),
  file('b', 'law', 'g1'),
  file('c', 'law', 'g1'),
  file('d', 'market', null, 'Studie-Anbieter.pdf'),
  file('e', 'law', 'gone'),
]

const choice = (over: { chosen?: string[]; query?: string; taken?: string[] } = {}) => choiceTree({
  chosen: new Set(over.chosen ?? []),
  files,
  groups,
  locale: 'de',
  query: over.query ?? '',
  sections,
  taken: new Set(over.taken ?? []),
})
const tree = (over: Parameters<typeof choice>[0] = {}) => choice(over).collections
const ids = (entries: Array<{ asset: FileAssetRecord }>) => entries.map((entry) => entry.asset.id)

describe('choiceTree', () => {
  it('shows the collections that hold files, each with its loose files and then its groups', () => {
    const found = choice()
    expect(found.collections.map((collection) => collection.title)).toEqual(['Recht', 'Markt'])
    const [law, market] = found.collections
    // A file whose group is gone lies in its collection like a loose one.
    expect(ids(law.files)).toEqual(['a', 'e'])
    expect(law.groups.map((group) => group.title)).toEqual(['Verträge'])
    expect(ids(law.groups[0].files)).toEqual(['b', 'c'])
    expect(law.ids).toEqual(['a', 'e', 'b', 'c'])
    expect(ids(market.files)).toEqual(['d'])
    expect(market.groups).toEqual([])
    // All files on offer, in the order the choice shows them.
    expect(found.ids).toEqual(['a', 'e', 'b', 'c', 'd'])
    expect(found.taken).toBe(0)
  })

  it('says with the check of a set whether all, some or none of it is chosen', () => {
    expect(tree()[0].check).toBe(false)
    const some = tree({ chosen: ['b'] })[0]
    expect(some.check).toBe('some')
    expect(some.chosen).toBe(1)
    expect(some.groups[0].check).toBe('some')
    const group = tree({ chosen: ['b', 'c'] })[0]
    expect(group.check).toBe('some')
    expect(group.groups[0].check).toBe(true)
    const all = tree({ chosen: ['a', 'b', 'c', 'e'] })[0]
    expect(all.check).toBe(true)
    expect(all.chosen).toBe(4)
    expect(tree({ chosen: ['a', 'b', 'c', 'e'] })[1].check).toBe(false)
  })

  it('offers no file that is in already, and no set that has none left', () => {
    const found = choice({ chosen: ['a', 'b'], taken: ['a', 'c', 'd'] })
    expect(found.collections.map((collection) => collection.title)).toEqual(['Recht'])
    const [law] = found.collections
    expect(ids(law.files)).toEqual(['e'])
    expect(ids(law.groups[0].files)).toEqual(['b'])
    // What was chosen and is in already does not count as chosen.
    expect(law).toMatchObject({ check: 'some', chosen: 1, ids: ['e', 'b'] })
    expect(law.groups[0]).toMatchObject({ check: true, chosen: 1, ids: ['b'] })
    expect(found.ids).toEqual(['e', 'b'])
    expect(choice({ taken: ['a', 'b', 'c', 'd', 'e'] })).toEqual({ collections: [], ids: [], taken: 5 })
  })

  it('keeps under a search what holds its words in the name or the handle, and counts only that', () => {
    const named = tree({ query: ' ANBIETER ' })
    expect(named.map((collection) => collection.title)).toEqual(['Markt'])
    expect(ids(named[0].files)).toEqual(['d'])
    const handled = tree({ chosen: ['a', 'c'], query: 'c' })
    expect(handled.map((collection) => collection.title)).toEqual(['Recht'])
    expect(handled[0].files).toEqual([])
    expect(ids(handled[0].groups[0].files)).toEqual(['c'])
    // The set counts and covers what it shows, not what the search hides.
    expect(handled[0]).toMatchObject({ check: true, chosen: 1, ids: ['c'] })
    expect(choice({ query: 'zzz' })).toEqual({ collections: [], ids: [], taken: 0 })
  })

  it('finds a file by its handle where its name says something else', () => {
    const report = { ...file('zettel', 'market'), fileName: 'Bericht.pdf' }
    const found = (query: string) => choiceTree({
      chosen: new Set(),
      files: [report],
      groups: [],
      locale: 'de',
      query,
      sections,
      taken: new Set(),
    }).ids
    expect(found('zettel')).toEqual(['zettel'])
    expect(found('bericht')).toEqual(['zettel'])
    expect(found('notiz')).toEqual([])
  })

  it('counts the files a search names that are in already', () => {
    // Nothing is left to offer, and the choice can say where the file is.
    expect(choice({ query: 'anbieter', taken: ['d'] })).toEqual({ collections: [], ids: [], taken: 1 })
    // One of two named files is in already; the other is on offer.
    const half = choice({ query: '.pdf', taken: ['a', 'd'] })
    expect(half.ids).toEqual(['e', 'b', 'c'])
    expect(half.taken).toBe(2)
  })
})

describe('toggleSet', () => {
  it('chooses all files of a set where one was not chosen, and none where all were', () => {
    expect([...toggleSet(new Set(['x']), ['a', 'b'])]).toEqual(['x', 'a', 'b'])
    expect([...toggleSet(new Set(['x', 'a']), ['a', 'b'])]).toEqual(['x', 'a', 'b'])
    expect([...toggleSet(new Set(['x', 'a', 'b']), ['a', 'b'])]).toEqual(['x'])
    // A set without files changes nothing.
    expect([...toggleSet(new Set(['x']), [])]).toEqual(['x'])
  })

  it('leaves the set it was given as it was', () => {
    const chosen = new Set(['a'])
    toggleSet(chosen, ['a'])
    toggleFile(chosen, 'b')
    expect([...chosen]).toEqual(['a'])
  })
})

describe('toggleFile', () => {
  it('chooses a file that was not chosen and lets go of one that was', () => {
    expect([...toggleFile(new Set(['a']), 'b')]).toEqual(['a', 'b'])
    expect([...toggleFile(new Set(['a', 'b']), 'a')]).toEqual(['b'])
  })
})
