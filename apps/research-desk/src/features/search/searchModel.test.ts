import { describe, expect, it } from 'vitest'

import { FileText, MessageSquareText } from '@/components/icons'

import { choosableRows, GROUP_ROWS, recentItems, restingView, searchView, type SearchGroup, type SearchItem } from './searchModel'

const item = (id: string, title: string, recency = 0, details: string[] = []): SearchItem => ({
  details,
  icon: FileText,
  id,
  recency,
  run: () => undefined,
  title,
})

const kinds = (view: ReturnType<typeof searchView>) => view.rows.map((row) => (row.kind === 'item' ? row.item.id : `${row.kind}:${row.group}`))

// The question each test answers: does the window list the matches a person
// expects, in groups, without a group drowning the others?
describe('searchView', () => {
  const sessions: SearchGroup = {
    id: 'sessions',
    items: Array.from({ length: 7 }, (_, index) => item(`s${index}`, `Bericht ${index}`, index)),
    label: 'Sitzungen',
  }
  const documents: SearchGroup = { id: 'documents', items: [item('d1', 'Bericht'), item('d2', 'Notizen')], label: 'Dokumente' }

  it('shows five rows of a group and the way to the rest while another group has matches too', () => {
    const view = searchView([sessions, documents], 'bericht', new Set())
    expect(kinds(view)).toEqual([
      'heading:documents', 'd1',
      'heading:sessions', 's6', 's5', 's4', 's3', 's2', 'more:sessions',
    ])
    expect(view.rows.filter((row) => row.kind === 'item' && row.group === 'sessions')).toHaveLength(GROUP_ROWS)
    expect(view.count).toBe(8)
  })

  it('orders the groups by their best match and keeps their order where the best matches are equal', () => {
    // "Bericht" as a whole name beats "Bericht 6", so the documents come first.
    expect(kinds(searchView([sessions, documents], 'bericht', new Set()))[0]).toBe('heading:documents')
    const twins: SearchGroup = { id: 'templates', items: [item('t1', 'Bericht')], label: 'Zwillinge' }
    expect(kinds(searchView([twins, documents], 'bericht', new Set())).filter((key) => key.startsWith('heading'))).toEqual(['heading:templates', 'heading:documents'])
  })

  it('shows all of a group the person opened, and all of a group that alone has matches', () => {
    expect(kinds(searchView([sessions, documents], 'bericht', new Set(['sessions'])))).not.toContain('more:sessions')
    expect(kinds(searchView([sessions, documents], 'bericht 1', new Set()))).toEqual(['heading:sessions', 's1'])
    const alone = searchView([sessions], 'bericht', new Set())
    expect(alone.rows.filter((row) => row.kind === 'item')).toHaveLength(7)
  })

  it('drops the groups without a match and finds nothing for nothing typed', () => {
    expect(kinds(searchView([sessions, documents], 'notizen', new Set()))).toEqual(['heading:documents', 'd2'])
    expect(searchView([sessions, documents], '  ', new Set())).toEqual({ count: 0, rows: [] })
  })

  it('lets the keyboard choose every row but the headings', () => {
    const view = searchView([sessions, documents], 'bericht', new Set())
    expect(choosableRows(view).map((row) => row.kind)).not.toContain('heading')
    expect(choosableRows(view)).toHaveLength(7)
  })
})

describe('restingView and recentItems', () => {
  it('shows the things worked on last, newest first, across the groups', () => {
    const groups: SearchGroup[] = [
      { id: 'sessions', items: [{ ...item('old', 'Alt', 1), icon: MessageSquareText }, item('new', 'Neu', 9)], label: 'Sitzungen' },
      { id: 'documents', items: [item('middle', 'Mitte', 5)], label: 'Dokumente' },
    ]
    expect(recentItems(groups, 2).map((recent) => recent.id)).toEqual(['new', 'middle'])
    const view = restingView([{ id: 'recent', items: recentItems(groups, 5), label: 'Zuletzt' }])
    expect(view.rows.map((row) => (row.kind === 'item' ? row.item.id : row.kind))).toEqual(['heading', 'new', 'middle', 'old'])
  })

  it('leaves out a group with nothing in it', () => {
    expect(restingView([{ id: 'recent', items: [], label: 'Zuletzt' }]).rows).toEqual([])
  })
})
