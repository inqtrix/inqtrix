import type { FileAssetRecord, FileGroupRecord, FileLibrarySectionRecord } from '@/features/project/types'
import type { Locale } from '@/i18n/translations'

/** How a check stands: on, off, or on for a part of what it covers. */
export type ChoiceCheck = boolean | 'some'

/** A file in a choice of files. */
export type ChoiceFile = { asset: FileAssetRecord; chosen: boolean }

/** A set of files that can be chosen together: a collection, or a group. */
type ChoiceSet = {
  check: ChoiceCheck
  /** How many of its files are chosen. */
  chosen: number
  id: string
  /** Its files, by their ids. */
  ids: string[]
  title: string
}

export type ChoiceGroup = ChoiceSet & { files: ChoiceFile[] }

export type ChoiceCollection = ChoiceSet & {
  /** The files that lie in no group. */
  files: ChoiceFile[]
  groups: ChoiceGroup[]
}

export type Choice = {
  collections: ChoiceCollection[]
  /** Every file the choice shows, by its id. */
  ids: string[]
  /** How many files the search names that are in already and so not shown. */
  taken: number
}

function checkOf(all: number, chosen: number): ChoiceCheck {
  if (all === 0 || chosen === 0) return false
  return chosen === all ? true : 'some'
}

/**
 * The files a person can choose from, as their collections and groups: each
 * collection with the files that lie in no group and then its groups, in the
 * order of the library. Files that are in already are not on offer; the
 * choice only counts how many of them a search names, so that it can say
 * where a file is that a person looks for in vain. A search keeps the files
 * whose name or handle holds its words, and with them only the collections
 * and groups that still show a file; the check of a set covers what it shows.
 */
export function choiceTree({
  chosen,
  files,
  groups,
  locale,
  query,
  sections,
  taken,
}: {
  chosen: ReadonlySet<string>
  files: readonly FileAssetRecord[]
  groups: readonly FileGroupRecord[]
  locale: Locale
  query: string
  sections: readonly Pick<FileLibrarySectionRecord, 'id' | 'title'>[]
  taken: ReadonlySet<string>
}): Choice {
  const wanted = query.trim().toLocaleLowerCase(locale)
  const named = files.filter((asset) => (
    wanted === '' || `${asset.fileName} ${asset.label}`.toLocaleLowerCase(locale).includes(wanted)
  ))
  const offered = named.filter((asset) => !taken.has(asset.id))
  const entry = (asset: FileAssetRecord): ChoiceFile => ({ asset, chosen: chosen.has(asset.id) })
  const sum = (entries: ChoiceFile[]) => {
    const picked = entries.filter((file) => file.chosen).length
    return { check: checkOf(entries.length, picked), chosen: picked, ids: entries.map((file) => file.asset.id) }
  }
  const collections: ChoiceCollection[] = []
  for (const section of sections) {
    const inSection = offered.filter((asset) => asset.sectionId === section.id)
    if (inSection.length === 0) continue
    const sectionGroups: ChoiceGroup[] = []
    const grouped = new Set<string>()
    for (const group of groups) {
      if (group.sectionId !== section.id) continue
      const inGroup = inSection.filter((asset) => asset.groupId === group.id).map(entry)
      if (inGroup.length === 0) continue
      inGroup.forEach((file) => grouped.add(file.asset.id))
      sectionGroups.push({ ...sum(inGroup), files: inGroup, id: group.id, title: group.title })
    }
    // A file whose group is gone lies in its collection like one without a group.
    const loose = inSection.filter((asset) => !grouped.has(asset.id)).map(entry)
    collections.push({
      ...sum([...loose, ...sectionGroups.flatMap((group) => group.files)]),
      files: loose,
      groups: sectionGroups,
      id: section.id,
      title: section.title,
    })
  }
  return {
    collections,
    ids: collections.flatMap((collection) => collection.ids),
    taken: named.length - offered.length,
  }
}

/** What is chosen after a press on the check of a set: all its files where
 * one of them was not chosen, none of them where all were. */
export function toggleSet(chosen: ReadonlySet<string>, ids: readonly string[]): Set<string> {
  const next = new Set(chosen)
  if (ids.length > 0 && ids.every((id) => next.has(id))) ids.forEach((id) => next.delete(id))
  else ids.forEach((id) => next.add(id))
  return next
}

/** What is chosen after a press on the check of one file. */
export function toggleFile(chosen: ReadonlySet<string>, id: string): Set<string> {
  const next = new Set(chosen)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  return next
}
