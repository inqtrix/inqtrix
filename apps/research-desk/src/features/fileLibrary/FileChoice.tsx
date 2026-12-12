import { Fragment, useState } from 'react'

import { Folder, FolderOpen, Upload } from '@/components/icons'
import { Button } from '@/components/ui/button'
import {
  DataList,
  DataListBody,
  DataListCell,
  DataListCheck,
  DataListChevron,
  DataListColumn,
  DataListHead,
  DataListName,
  DataListRow,
} from '@/components/ui/data-list'
import { IconTile } from '@/components/ui/icon-tile'
import { SearchField } from '@/components/ui/search-field'
import type { FileAssetRecord, FileGroupRecord, FileLibrarySectionRecord } from '@/features/project/types'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { choiceTree, toggleFile, toggleSet, type ChoiceCheck, type ChoiceFile } from './fileChoiceModel'
import { typeMeta } from './helpers'
import { fill } from '@/i18n/fill'

export type FileChoiceProps = {
  chosen: ReadonlySet<string>
  /** What the choice says where it has no file to offer and nobody searches. */
  emptyText: string
  files: readonly FileAssetRecord[]
  groups: readonly FileGroupRecord[]
  onChange: (chosen: Set<string>) => void
  /** Uploads new files; absent where the place takes none. */
  onUpload?: () => void
  sections: readonly Pick<FileLibrarySectionRecord, 'id' | 'title'>[]
  /** The files that are in already; the choice does not offer them. */
  taken: ReadonlySet<string>
  /** Says that so many files a search names are in already. */
  takenText: (count: number) => string
}

/** A choice that offers no more files than this shows them at once; a
 * longer one shows its collections, and a person opens the one they want. */
const OPEN_UP_TO = 12

const COLUMNS = {
  narrow: 'minmax(0, 1fr) fit-content(9rem)',
  roomy: 'minmax(0, 1fr) fit-content(9rem)',
  wide: 'minmax(0, 1fr) fit-content(9rem)',
}

/** How far a row stands in: a file of a collection one step, a file of a
 * group two. */
function Indent({ deep = false }: { deep?: boolean }) {
  return <span aria-hidden className={deep ? 'w-8 shrink-0' : 'w-4 shrink-0'} />
}

/**
 * A choice of files: the library as its collections, each with a check that
 * takes all its files and a row that opens in place with its files and its
 * groups, each with a check of its own. A search above it looks through all
 * files and shows what it finds at once. What is chosen belongs to the place
 * that asks; the choice only says which files, and never offers a file that
 * is in already.
 */
export function FileChoice({
  chosen,
  emptyText,
  files,
  groups,
  onChange,
  onUpload,
  sections,
  taken,
  takenText,
}: FileChoiceProps) {
  const { locale, t } = useLocale()
  const r = t.resources
  const c = r.fileChoice
  const [query, setQuery] = useState('')
  // The collections a person opened or closed against how the choice began.
  // A choice that begins with files chosen shows them: their collections
  // are open from the start.
  const [flipped, setFlipped] = useState<ReadonlySet<string>>(() => {
    const begun = choiceTree({ chosen, files, groups, locale, query: '', sections, taken })
    if (begun.ids.length <= OPEN_UP_TO) return new Set()
    return new Set(begun.collections.filter((collection) => collection.chosen > 0).map((collection) => collection.id))
  })
  const searching = query.trim() !== ''
  const choice = choiceTree({ chosen, files, groups, locale, query, sections, taken })
  const offered = searching ? choiceTree({ chosen, files, groups, locale, query: '', sections, taken }).ids.length : choice.ids.length
  const startsOpen = offered <= OPEN_UP_TO
  const all: ChoiceCheck = choice.ids.length === 0
    ? false
    : choice.ids.every((id) => chosen.has(id)) ? true : choice.ids.some((id) => chosen.has(id)) ? 'some' : false

  const count = (set: { chosen: number; ids: string[] }) => (
    set.chosen > 0
      ? fill(c.chosenOf, { chosen: String(set.chosen), all: String(set.ids.length) })
      : countLabel(set.ids.length, r.filesOne, r.files)
  )
  const fileRow = ({ asset, chosen: picked }: ChoiceFile, deep: boolean) => (
    <DataListRow data-choice-file={asset.id} key={asset.id} selected={picked}>
      <DataListCheck
        checked={picked}
        label={fill(t.fileLibrary.selectFile, { label: asset.fileName })}
        onChange={() => onChange(toggleFile(chosen, asset.id))}
      />
      <DataListName
        leading={(
          <>
            <Indent deep={deep} />
            <IconTile icon={typeMeta(asset).Icon} size="sm" tone="quiet" />
          </>
        )}
        onClick={() => onChange(toggleFile(chosen, asset.id))}
        title={asset.fileName}
        wide
      />
    </DataListRow>
  )

  if (!searching && choice.collections.length === 0) {
    return (
      <div className="flex min-w-0 flex-col items-start gap-2" data-file-choice>
        <p className="t-list-regular text-foreground" data-choice-empty>{emptyText}</p>
        {onUpload ? (
          <Button data-choice-upload onClick={onUpload} size="sm" type="button" variant="outline">
            <Upload />
            {c.upload}
          </Button>
        ) : null}
      </div>
    )
  }

  return (
    <div className="flex min-w-0 flex-col gap-2" data-file-choice>
      <SearchField
        bordered
        clearLabel={t.common.clearSearch}
        label={c.search}
        onChange={setQuery}
        placeholder={c.search}
        value={query}
      />
      {choice.collections.length === 0 ? (
        <p className="t-meta text-muted-foreground" data-choice-none>
          {choice.taken > 0 ? takenText(choice.taken) : c.none}
        </p>
      ) : (
        <DataList columns={COLUMNS} data-choice-list label={c.list} selectable selecting>
          <DataListHead>
            <DataListCheck checked={all} label={r.selectAll} onChange={() => onChange(toggleSet(chosen, choice.ids))} />
            <DataListColumn>{r.columnName}</DataListColumn>
            <DataListColumn />
          </DataListHead>
          <DataListBody>
            {choice.collections.map((collection) => {
              // A search shows what it finds; otherwise a collection is open
              // as the choice began, unless a person turned it.
              const open = searching || startsOpen !== flipped.has(collection.id)
              return (
                <Fragment key={collection.id}>
                  <DataListRow data-choice-kind="collection" data-choice-set={collection.id} open={open}>
                    <DataListCheck
                      checked={collection.check}
                      label={fill(c.selectSet, { name: collection.title })}
                      onChange={() => onChange(toggleSet(chosen, collection.ids))}
                    />
                    <DataListName
                      aria-expanded={open}
                      leading={<IconTile icon={Folder} size="sm" tone="quiet" />}
                      onClick={() => {
                        if (searching) return
                        const next = new Set(flipped)
                        if (next.has(collection.id)) next.delete(collection.id)
                        else next.add(collection.id)
                        setFlipped(next)
                      }}
                      title={collection.title}
                    />
                    <DataListCell className="justify-end">
                      <span className="whitespace-nowrap t-meta tabular-nums text-muted-foreground" data-choice-count>
                        {count(collection)}
                      </span>
                      <DataListChevron />
                    </DataListCell>
                  </DataListRow>
                  {open ? (
                    <>
                      {collection.files.map((file) => fileRow(file, false))}
                      {collection.groups.map((group) => (
                        <Fragment key={group.id}>
                          <DataListRow data-choice-kind="group" data-choice-set={group.id}>
                            <DataListCheck
                              checked={group.check}
                              label={fill(c.selectSet, { name: group.title })}
                              onChange={() => onChange(toggleSet(chosen, group.ids))}
                            />
                            <DataListName
                              leading={(
                                <>
                                  <Indent />
                                  <IconTile icon={FolderOpen} size="sm" tone="quiet" />
                                </>
                              )}
                              onClick={() => onChange(toggleSet(chosen, group.ids))}
                              title={group.title}
                            />
                            <DataListCell className="justify-end">
                              <span className="whitespace-nowrap t-meta tabular-nums text-muted-foreground" data-choice-count>
                                {count(group)}
                              </span>
                            </DataListCell>
                          </DataListRow>
                          {group.files.map((file) => fileRow(file, true))}
                        </Fragment>
                      ))}
                    </>
                  ) : null}
                </Fragment>
              )
            })}
          </DataListBody>
        </DataList>
      )}
      {searching && choice.collections.length > 0 && choice.taken > 0 ? (
        <p className="t-meta text-muted-foreground" data-choice-taken>{takenText(choice.taken)}</p>
      ) : null}
      {onUpload ? (
        <Button className="self-start" data-choice-upload onClick={onUpload} size="sm" type="button" variant="ghost">
          <Upload />
          {c.upload}
        </Button>
      ) : null}
    </div>
  )
}
