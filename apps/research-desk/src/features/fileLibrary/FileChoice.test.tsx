import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { TooltipProvider } from '@/components/ui/tooltip'
import type { FileAssetRecord, FileGroupRecord } from '@/features/project/types'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { FileChoice, type FileChoiceProps } from './FileChoice'

// The question: does the choice of files show the collections with a check
// each, say how much of a collection is chosen, show the files of a short
// choice at once and of a long one only on demand, stand the files of a
// group in under their group, and say what there is where nothing is on
// offer?

const file = (id: string, sectionId: string, groupId: string | null = null): FileAssetRecord => ({
  fileName: `${id}.pdf`,
  groupId,
  id,
  label: id,
  sectionId,
} as FileAssetRecord)

const sections = [{ id: 'law', title: 'Recht' }, { id: 'market', title: 'Markt' }]
const groups = [{ id: 'g1', sectionId: 'law', title: 'Verträge' }] as FileGroupRecord[]
const few = [file('a', 'law'), file('b', 'law', 'g1'), file('c', 'law', 'g1'), file('d', 'market')]
const many = Array.from({ length: 13 }, (_, position) => file(`f${position}`, position < 9 ? 'law' : 'market'))

function choice(over: Partial<FileChoiceProps> & { chosenIds?: string[]; takenIds?: string[] } = {}): string {
  const { chosenIds = [], takenIds = [], ...props } = over
  return renderToStaticMarkup(
    <LocaleProvider initialLocale="de">
      <TooltipProvider>
        <FileChoice
          chosen={new Set(chosenIds)}
          emptyText="Nichts da."
          files={few}
          groups={groups}
          onChange={() => undefined}
          sections={sections}
          taken={new Set(takenIds)}
          takenText={(count) => `${count} schon drin`}
          {...props}
        />
      </TooltipProvider>
    </LocaleProvider>,
  )
}

/** The rows of the list in order: what kind each is, its id, how its check
 * stands and what it says at its end. */
function rows(markup: string): string[] {
  return markup.split('data-list-row').slice(1).map((row) => {
    const kind = /data-choice-kind="([a-z]+)"/.exec(row)?.[1] ?? 'file'
    const id = /data-choice-(?:set|file)="([^"]+)"/.exec(row)?.[1]
    const check = /aria-checked="([a-z]+)"/.exec(row)?.[1]
    const count = /data-choice-count="true">([^<]*)</.exec(row)?.[1]
    return [kind, id, check, count].filter((part) => part !== undefined).join(' ')
  })
}

describe('a choice of files', () => {
  it('shows the collections with their files and groups at once where there are few', () => {
    expect(rows(choice())).toEqual([
      'collection law false 3 Dateien',
      'file a false',
      'group g1 false 2 Dateien',
      'file b false',
      'file c false',
      'collection market false 1 Datei',
      'file d false',
    ])
  })

  it('shows only the collections of a long choice, each closed until a person opens it', () => {
    const markup = choice({ files: many })
    expect(rows(markup)).toEqual(['collection law false 9 Dateien', 'collection market false 4 Dateien'])
    expect([...markup.matchAll(/aria-expanded="([a-z]+)"/g)].map((match) => match[1])).toEqual(['false', 'false'])
    // Twelve files still show at once.
    expect(rows(choice({ files: many.slice(1) }))).toHaveLength(14)
  })

  it('opens the collections of a long choice that begin with a file chosen, and no other', () => {
    const markup = choice({ chosenIds: ['f10'], files: many })
    expect(rows(markup)).toEqual([
      'collection law false 9 Dateien',
      'collection market mixed 1 von 4',
      'file f9 false',
      'file f10 true',
      'file f11 false',
      'file f12 false',
    ])
    expect([...markup.matchAll(/aria-expanded="([a-z]+)"/g)].map((match) => match[1])).toEqual(['false', 'true'])
    // A file that is in already opens nothing: it is not on offer.
    const more = [...many, file('f13', 'market')]
    expect(rows(choice({ chosenIds: ['f10'], files: more, takenIds: ['f10'] })))
      .toEqual(['collection law false 9 Dateien', 'collection market false 4 Dateien'])
  })

  it('says with the checks and the counts how much of a set is chosen', () => {
    const markup = choice({ chosenIds: ['b', 'c'] })
    expect(rows(markup)).toEqual([
      'collection law mixed 2 von 3',
      'file a false',
      'group g1 true 2 von 2',
      'file b true',
      'file c true',
      'collection market false 1 Datei',
      'file d false',
    ])
    // The check of the head covers the whole choice.
    const head = (found: string) => /aria-checked="([a-z]+)"/.exec(found.slice(found.indexOf('inqtrix-list-head')))?.[1]
    expect(head(markup)).toBe('mixed')
    expect(head(choice())).toBe('false')
    expect(head(choice({ chosenIds: ['a', 'b', 'c', 'd'] }))).toBe('true')
    // A chosen file is marked as its row.
    expect(markup.match(/aria-selected="true"/g)).toHaveLength(2)
  })

  it('stands the files of a group in under their group, further than those of the collection', () => {
    const markup = choice()
    const indent = (id: string) => {
      const row = markup.slice(markup.indexOf(`data-choice-file="${id}"`))
      return /<span aria-hidden="true" class="(w-\d) shrink-0">/.exec(row.slice(0, row.indexOf('data-list-name')))?.[1]
    }
    expect(indent('a')).toBe('w-4')
    expect(indent('b')).toBe('w-8')
  })

  it('names a file by its name, and its check by what it chooses', () => {
    const markup = choice()
    // The short name stands in the file's sheet, not in a list.
    expect(markup).not.toContain('@files:')
    expect(markup).not.toContain('data-list-detail')
    expect(markup).toContain('aria-label="a.pdf auswählen"')
    expect(markup).toContain('aria-label="Alle Dateien in „Recht“ auswählen"')
    expect(markup).toContain('aria-label="Alle Dateien der Liste auswählen"')
  })

  it('offers no file that is in already, and says what there is where none is left', () => {
    expect(rows(choice({ takenIds: ['a', 'b', 'c'] }))).toEqual(['collection market false 1 Datei', 'file d false'])
    const none = choice({ takenIds: ['a', 'b', 'c', 'd'] })
    expect(none).not.toContain('data-choice-list')
    expect(none).toContain('>Nichts da.<')
    // Without files there is nothing to search either.
    expect(none).not.toContain('Dateien suchen')
  })

  it('offers to upload a new file where the place takes one, also where nothing is on offer', () => {
    expect(choice()).not.toContain('data-choice-upload')
    expect(choice({ onUpload: () => undefined })).toContain('Neue Datei hochladen')
    expect(choice({ files: [], onUpload: () => undefined })).toContain('Neue Datei hochladen')
  })
})
