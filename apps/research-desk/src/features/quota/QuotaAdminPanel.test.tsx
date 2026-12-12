import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { LocaleProvider } from '@/i18n/LocaleProvider'
import { GIB, seedQuotaAdminSnapshot } from './admin'
import type { QuotaDimensionKey } from './model'
import { QuotaAdminPanel, QuotaDetail, QuotaShare, StandardDetail, SubjectState } from './QuotaAdminPanel'
import type { QuotaAdminState } from './useQuotaAdmin'

// The question: are the quotas a list like every other list of the
// administration, with the limit for everyone as its first row, and does an
// open row offer exactly the fields of the limits, each named for the one it
// sets?

const NOW = Math.floor(Date.UTC(2026, 10, 1) / 1000)
const snapshot = seedQuotaAdminSnapshot(NOW)
const DIMS = snapshot.dimensions as QuotaDimensionKey[]
const LABELS = {
  embedding_tokens: 'Embedding-Tokens',
  llm_tokens: 'LLM-Tokens',
  runs: 'Recherchen',
  stored_bytes: 'Speicher',
}

function render(node: ReactNode): string {
  return renderToStaticMarkup(<LocaleProvider initialLocale="de">{node}</LocaleProvider>)
}

const admin = (state: Partial<QuotaAdminState>) => ({
  applyOverrides: async () => undefined,
  clearLimit: async () => undefined,
  reload: async () => undefined,
  resetUsage: async () => undefined,
  setLimit: async () => undefined,
  state: {
    available: true,
    demo: true,
    error: null,
    mutationError: null,
    snapshot,
    status: 'ready',
    ...state,
  },
}) as unknown as Parameters<typeof QuotaAdminPanel>[0]['admin']

const panel = (state: Partial<QuotaAdminState> = {}) => render(<QuotaAdminPanel admin={admin(state)} users={[]} />)

/** The text of an element's cells, tags taken out. */
const text = (markup: string) => markup.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()

/** The markup of the rows of the list, in order. */
function rows(markup: string): string[] {
  return markup.split('data-list-row="true"').slice(1)
}

describe('the list of quotas', () => {
  it('is the app\'s list: who, a column per value, and the state last', () => {
    const markup = panel()
    expect(markup).toContain('data-list="true"')
    expect(markup).not.toContain('<table')
    const columns = [...markup.matchAll(/role="columnheader"[^>]*>([^<]*)</g)].map((match) => match[1])
    expect(columns).toEqual(['Mitglied', 'Recherchen', 'LLM-Tokens', 'Embedding-Tokens', 'Speicher', 'Knappster Wert', 'Status'])
    // A column per value shows in a wide place only; the one value closest
    // to its limit stands for them where the place has room and no more.
    expect(markup.match(/role="columnheader" data-from="wide"|data-from="wide" role="columnheader"/g)).toHaveLength(4)
    expect(markup).toMatch(/data-until="wide"[^>]*>Knappster Wert/)
  })

  it('begins with the limit that holds for everyone, a value per column', () => {
    const [standard, ...members] = rows(panel())
    expect(standard).toContain('data-quota-standard="true"')
    expect(text(standard.split('data-quota-subject')[0])).toContain('Standard für alle')
    const values = [...standard.matchAll(/data-quota-standard-value="(\w+)">([^<]+)</g)].map((match) => `${match[1]} ${match[2]}`)
    expect(values).toEqual(['runs 200', 'llm_tokens 5M', 'embedding_tokens 2M', 'stored_bytes 2 GB'])
    expect(members).toHaveLength(3)
  })

  it('names the limit for everyone as it holds: what is set, capped by the installation\'s ceiling', () => {
    const set = { ...snapshot, tenant_default: { ...snapshot.tenant_default, llm_tokens: 3_000_000, runs: 900, stored_bytes: 0 } }
    const [standard] = rows(panel({ snapshot: set }))
    const values = [...standard.matchAll(/data-quota-standard-value="(\w+)">([^<]+)</g)].map((match) => `${match[1]} ${match[2]}`)
    // 900 runs are more than the installation lets anybody have (500), and
    // unlimited storage ends at its ceiling too.
    expect(values).toEqual(['runs 500', 'llm_tokens 3M', 'embedding_tokens 2M', 'stored_bytes 10 GB'])
  })

  it('shows one person per row with how much of each limit is used and in which state', () => {
    const markup = panel()
    const states = [...markup.matchAll(/data-quota-subject="[^"]+"[\s\S]*?data-quota-state="(\w+)"/g)].map((match) => match[1])
    // By name: Ines (own limits), Olga (the limits for all), Tomas (a limit reached).
    expect(states).toEqual(['custom', 'standard', 'exhausted'])
    const ines = rows(markup)[1]
    expect(text(ines)).toContain('Ines Adesina')
    expect(text(ines)).toContain('320 / 400')
    expect(text(ines)).toContain('1.3 GB / 3 GB')
    // Where a row has room for one value only, it names the one closest to its limit.
    expect(ines).toMatch(/data-until="wide"[\s\S]*?LLM-Tokens[\s\S]*?4\.6M/)
  })

  it('holds no field while every row is closed', () => {
    const markup = panel()
    // The one field there is filters the list.
    expect(markup.match(/<input/g)).toHaveLength(1)
    expect(markup).toMatch(/<input[^>]*role="searchbox"/)
    expect(markup).not.toContain('data-quota-value=')
    expect(markup).not.toContain('data-list-expansion')
    expect(markup.match(/data-list-name="true"[^>]*aria-expanded="false"/g)).toHaveLength(4)
  })

  it('says for which month the usage counts and when it starts again', () => {
    expect(text(panel())).toContain('3 Mitglieder · Verbrauch im November 2026, neu ab 1. Dezember')
  })

  it('keeps the limit for everyone where nobody has used anything yet', () => {
    const markup = panel({ snapshot: { ...snapshot, subjects: [] } })
    expect(rows(markup)).toHaveLength(1)
    expect(text(markup)).toContain('Noch niemand hat etwas verbraucht oder eine eigene Grenze.')
  })

  it('says that loading failed instead of showing an empty list', () => {
    const markup = panel({ error: 'boom', snapshot: null, status: 'error' })
    expect(markup).toContain('role="alert"')
    expect(text(markup)).toContain('Die Kontingente konnten nicht geladen werden.')
    expect(markup).not.toContain('data-list="true"')
    // Nothing pretends the list is still on its way.
    expect(markup).not.toContain('data-admin-quotas-loading')
    expect(text(markup)).not.toContain('Noch niemand')
    // Without the values there is nothing to set a limit for.
    expect(text(markup)).not.toContain('Eigene Grenze setzen')
  })

  it('says that a change was not saved, above the list it leaves as it was', () => {
    const markup = panel({ mutationError: 'boom' })
    expect(text(markup)).toContain('Die Änderung konnte nicht gespeichert werden.')
    expect(rows(markup)).toHaveLength(4)
  })

  it('shows a placeholder while the first load runs', () => {
    const markup = panel({ snapshot: null, status: 'loading' })
    expect(markup).toContain('data-admin-quotas-loading')
    expect(markup).not.toContain('data-list="true"')
  })

  it('tells who may not administer quotas so, and nothing else', () => {
    const markup = panel({ available: false, snapshot: null, status: 'unavailable' })
    expect(text(markup)).toBe('Nur Instanz-Administratoren können Kontingente verwalten.')
  })
})

describe('the open row of a person', () => {
  const subject = snapshot.subjects.find((entry) => entry.display_name === 'Ines Adesina')!
  const detail = ({ monthly = true, of = subject } = {}) => render(
    <QuotaDetail
      dims={DIMS}
      labels={LABELS}
      name={of.display_name ?? ''}
      onClearLimit={() => undefined}
      onResetToStandard={() => undefined}
      onResetUsage={monthly ? () => undefined : undefined}
      onSetLimit={() => undefined}
      snapshot={snapshot}
      subject={of}
    />,
  )

  it('offers a field per limit, each named for the value and the person', () => {
    const fields = [...detail().matchAll(/<input[^>]*aria-label="([^"]+)"[^>]*value="([^"]*)"/g)].map((match) => `${match[1]} = ${match[2]}`)
    expect(fields).toEqual([
      'Eigene Grenze Recherchen: Ines Adesina = 400',
      'Eigene Grenze LLM-Tokens: Ines Adesina = ',
      'Eigene Grenze Embedding-Tokens: Ines Adesina = ',
      // Storage reads in GB, and its field says so.
      'Eigene Grenze Speicher (GB): Ines Adesina = 3',
    ])
    expect(detail().match(/data-quota-unit="true"[^>]*>GB</g)).toHaveLength(1)
  })

  it('drops an own limit with the cross of its field, and has none where no limit is set', () => {
    const crosses = [...detail().matchAll(/<button[^>]*aria-label="([^"]+ entfernen)"/g)].map((match) => match[1])
    expect(crosses).toEqual([
      'Eigene Grenze Recherchen: Ines Adesina entfernen',
      'Eigene Grenze Speicher (GB): Ines Adesina entfernen',
    ])
  })

  it('says below each field what holds without it and what the installation allows at most', () => {
    const hints = [...detail().matchAll(/data-quota-hint="true">((?:<span>[^<]*<\/span>)+)/g)]
      .map((match) => [...match[1].matchAll(/<span>([^<]*)<\/span>/g)].map((part) => part[1]))
    expect(hints).toEqual([
      ['Standard 200', 'höchstens 500'],
      ['Standard 5M', 'höchstens 10M'],
      ['Standard 2M', 'höchstens 5M'],
      ['Standard 2 GB', 'höchstens 10 GB'],
    ])
  })

  it('says under the name what the fields are and at the foot how they read', () => {
    expect(detail()).toMatch(/data-quota-lead="true">Eigene Grenze</)
    expect(text(detail())).toContain('Ein leeres Feld übernimmt den Standard, 0 heißt unbegrenzt.')
  })

  it('ends with what else one does: drop the own limits, start the month\'s count again', () => {
    const actions = (markup: string) => [...(markup.split('data-quota-actions')[1] ?? '').matchAll(/<button[^>]*>(?:<svg[\s\S]*?<\/svg>)?([^<]+)</g)].map((match) => match[1])
    expect(actions(detail())).toEqual(['Auf Standard zurücksetzen', 'Verbrauch zurücksetzen'])
    // Who has no limit of their own has none to drop.
    const olga = snapshot.subjects.find((entry) => entry.display_name === 'Olga Owner')!
    expect(actions(detail({ of: olga }))).toEqual(['Verbrauch zurücksetzen'])
    // Where nothing counts per month there is nothing to start again.
    expect(actions(detail({ monthly: false, of: olga }))).toEqual([])
  })

  it('keeps the value and its share for the places whose row has no column for it', () => {
    const heads = detail().match(/data-quota-value-head="true"/g)
    expect(heads).toHaveLength(4)
    expect(detail()).toMatch(/data-quota-value-head="true"[\s\S]*?Recherchen[\s\S]*?data-quota-share="runs"/)
  })
})

describe('the open row of the limit for everyone', () => {
  const detail = (of = snapshot) => render(
    <StandardDetail dims={DIMS} labels={LABELS} onClear={() => undefined} onSet={() => undefined} snapshot={of} />,
  )

  it('offers a field per limit, empty where the installation\'s value holds', () => {
    const fields = [...detail().matchAll(/<input[^>]*aria-label="([^"]+)"[^>]*value="([^"]*)"/g)].map((match) => `${match[1]} = ${match[2]}`)
    expect(fields).toEqual([
      'Standard für alle: Recherchen = ',
      'Standard für alle: LLM-Tokens = ',
      'Standard für alle: Embedding-Tokens = ',
      'Standard für alle: Speicher (GB) = ',
    ])
    expect(detail()).not.toContain('entfernen')
    // The limit for everyone has no usage to show.
    expect(detail()).not.toContain('data-quota-share')
  })

  it('names the installation\'s value and its ceiling below each field', () => {
    expect(text(detail())).toContain('Vorgabe 200 höchstens 500')
    const open = { ...snapshot, ceilings: { ...snapshot.ceilings, runs: 0 }, env_defaults: { ...snapshot.env_defaults, runs: 0 } }
    // No value from the installation and no ceiling: the one line says so.
    expect(text(detail(open))).toContain('Recherchen Vorgabe unbegrenzt LLM-Tokens Vorgabe 5M höchstens 10M')
  })

  it('shows a set limit in its field, storage in GB and a count in its short form where that is exact', () => {
    const set = { ...snapshot, tenant_default: { embedding_tokens: 1_234_567, llm_tokens: 3_000_000, runs: 150, stored_bytes: 5 * GIB } }
    const fields = [...detail(set).matchAll(/<input[^>]*value="([^"]*)"/g)].map((match) => match[1])
    // 1,234,567 would read "1.23M" in short and come back as another number.
    expect(fields).toEqual(['150', '3M', '1234567', '5'])
  })
})

describe('how much of a limit is used', () => {
  const share = (used: number, limit: number | null) => render(
    <QuotaShare cell={{ limit, override: null, period_start: NOW, used }} dimension="runs" />,
  )

  it('says the amounts and draws the share in the band it falls in', () => {
    expect(text(share(50, 200))).toBe('50 / 200')
    expect(share(50, 200)).toContain('data-tone="ok"')
    expect(share(50, 200)).toContain('--meter-share:0.25')
    expect(share(160, 200)).toContain('data-tone="warning"')
    expect(share(190, 200)).toContain('data-tone="critical"')
  })

  it('never draws more than the whole track', () => {
    expect(share(260, 200)).toMatch(/--meter-share:1(?![.\d])/)
  })

  it('says that there is no limit and leaves the track empty', () => {
    expect(text(share(50, null))).toBe('50 · unbegrenzt')
    expect(share(50, null)).toContain('data-tone="unknown"')
  })

  it('names its value where no column does', () => {
    const named = render(<QuotaShare cell={{ limit: 200, override: null, period_start: NOW, used: 50 }} dimension="runs" label="Recherchen" />)
    expect(text(named)).toBe('Recherchen 50 / 200')
  })
})

describe('the state of a person\'s quota', () => {
  const state = (status: { custom: boolean; exhausted: boolean }) => render(<SubjectState status={status} />)

  it('is a reached limit before anything else, and asks for attention', () => {
    expect(text(state({ custom: true, exhausted: true }))).toBe('Ausgeschöpft')
    expect(state({ custom: true, exhausted: true })).toContain('data-state-tone="attention"')
  })

  it('is otherwise the own limit or the one for all, both at rest', () => {
    expect(text(state({ custom: true, exhausted: false }))).toBe('Eigene Grenze')
    expect(text(state({ custom: false, exhausted: false }))).toBe('Standard')
    expect(state({ custom: true, exhausted: false })).not.toContain('data-state-tone')
    expect(state({ custom: false, exhausted: false })).not.toContain('data-state-tone')
  })
})
