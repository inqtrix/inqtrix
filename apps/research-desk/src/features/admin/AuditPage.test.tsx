import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { AdminAuditEvent } from '@/api/inqtrixClient'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { AuditEntryDetail, AuditPanel } from './AuditPanel'
import { seedAuditLog } from './demo'
import type { useAdminAudit } from './useAdminAudit'

// The question: is the audit trail a list like every other list of the
// administration: when, what happened in words with the action's name
// below, who, on what, and how it ended as a dot and a word; does an entry
// keep its further facts under its row; and does the section say honestly
// when the trail is empty, loading or could not be loaded?

function render(node: ReactNode): string {
  return renderToStaticMarkup(<LocaleProvider initialLocale="de">{node}</LocaleProvider>)
}

type Audit = ReturnType<typeof useAdminAudit>

const trail = (state: Partial<Audit> = {}): Audit => ({
  available: true,
  demo: true,
  error: null,
  events: seedAuditLog(),
  loadMore: () => undefined,
  nextCursor: null,
  reload: () => undefined,
  status: 'ready',
  ...state,
})

const panel = (state: Partial<Audit> = {}, demo = true) => render(
  <AuditPanel
    audit={trail(state)}
    demo={demo}
    filters={{ limit: 50 }}
    onFiltersChange={() => undefined}
    traceUiConfigured={false}
  />,
)

const text = (markup: string) => markup.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()
const rows = (markup: string) => markup.split('data-list-row="true"').slice(1)

const entry = (overrides: Partial<AdminAuditEvent>): AdminAuditEvent => ({
  action: 'run.completed',
  actor_pseudonym: 'usr_0123456789abcdef',
  actor_type: 'user',
  correlation: {},
  detail: {},
  id: 1,
  occurred_at: 1_767_225_600,
  origin: {},
  outcome: 'success',
  resource_id: 'run_1',
  resource_type: 'run',
  workspace_id: null,
  ...overrides,
})

describe('the audit trail', () => {
  it('is the app\'s list: when, what, who, on what, and the outcome last', () => {
    const markup = panel()
    expect(markup).toContain('data-list="true"')
    expect(markup).not.toContain('<table')
    const columns = [...markup.matchAll(/role="columnheader"[^>]*>([^<]*)</g)].map((match) => match[1])
    expect(columns).toEqual(['Zeitpunkt', 'Aktion', 'Akteur', 'Ressource', 'Ergebnis'])
    // The moment shows where the place has room, who and on what where it is wide.
    expect(markup).toMatch(/data-from="roomy"[^>]*role="columnheader"[^>]*>Zeitpunkt/)
    expect(markup.match(/data-from="wide"[^>]*role="columnheader"/g)).toHaveLength(2)
    expect(rows(markup)).toHaveLength(12)
  })

  it('says what happened in words, with the action\'s name as the server writes it below', () => {
    const [first] = rows(panel())
    expect(first).toMatch(/data-list-title="true">Trace exportiert</)
    expect(first).toMatch(/data-list-detail="true">export\.trace</)
    expect(text(first)).toContain('run · run_demo_research_1')
  })

  it('shows an action it has no words for as the server writes it, once', () => {
    const [row] = rows(panel({ events: [entry({ action: 'hologram.projected' })] }))
    expect(row).toMatch(/data-list-title="true">hologram\.projected</)
    expect(row).not.toContain('data-list-detail')
  })

  it('says how each entry ended as a dot and a word, never as a coloured label', () => {
    const markup = panel()
    const outcomes = [...markup.matchAll(/data-state-tone="(\w+)" data-audit-outcome="(\w+)">([^<]+)</g)].map((match) => `${match[2]} ${match[1]} ${match[3]}`)
    expect(outcomes).toHaveLength(12)
    expect(new Set(outcomes)).toEqual(new Set([
      'success done Erfolgreich',
      'failure attention Fehlgeschlagen',
      'denied attention Verweigert',
    ]))
    for (const pill of ['bg-success-subtle', 'bg-warning/10', 'bg-destructive/10']) expect(markup).not.toContain(pill)
  })

  it('names who acted: the pseudonym in the font of names, or in words who it was', () => {
    const markup = panel({
      events: [
        entry({ id: 1 }),
        entry({ actor_pseudonym: null, id: 2 }),
        entry({ actor_pseudonym: null, actor_type: 'provisioning', id: 3 }),
      ],
    })
    const [known, nobody, provider] = rows(markup)
    expect(known).toMatch(/class="truncate t-mono text-muted-foreground" data-audit-actor="true">usr_0123456789abcdef</)
    expect(text(nobody)).toContain('anonym')
    expect(nobody).not.toContain('data-audit-actor')
    expect(text(provider)).toContain('Identitätsanbieter (Bereitstellung)')
    expect(text(provider)).not.toContain('anonym')
  })

  it('keeps every row closed until it is opened, and counts the entries', () => {
    const markup = panel()
    expect(markup.match(/data-list-name="true"[^>]*aria-expanded="false"/g)).toHaveLength(12)
    expect(markup).not.toContain('data-list-expansion')
    expect(markup).toMatch(/data-audit-summary="true">12 Einträge</)
    expect(panel({ events: [entry({})] })).toMatch(/data-audit-summary="true">1 Eintrag</)
  })

  it('says that no entry matches, that the trail is on its way, or that it could not be loaded', () => {
    const empty = panel({ events: [] })
    expect(text(empty)).toContain('Kein Eintrag passt zu diesen Filtern.')
    expect(empty).not.toContain('data-list="true"')

    const loading = panel({ events: [], status: 'loading' })
    expect(loading).toContain('data-admin-audit-loading')
    expect(text(loading)).not.toContain('Kein Eintrag')

    const failed = panel({ error: 'HTTP 503', events: [], status: 'error' })
    expect(failed).toMatch(/role="alert"[\s\S]*HTTP 503/)
    // A failed load is no empty trail.
    expect(text(failed)).not.toContain('Kein Eintrag')
    expect(failed).not.toContain('data-admin-audit-loading')
    expect(text(panel({ error: null, events: [], status: 'error' }))).toContain('Das Protokoll konnte nicht geladen werden.')
  })

  it('keeps the entries it has while a failed refresh says so above them', () => {
    const markup = panel({ error: 'HTTP 503', status: 'error' })
    expect(markup).toMatch(/role="alert"[\s\S]*HTTP 503/)
    expect(rows(markup)).toHaveLength(12)
  })

  it('offers older entries where the trail goes on', () => {
    expect(panel()).not.toContain('data-audit-more')
    expect(panel({ nextCursor: 'c1' })).toMatch(/<button[^>]*data-audit-more="true"[^>]*>Ältere Einträge laden</)
    expect(panel({ nextCursor: 'c1', status: 'loading' })).toMatch(/<button[^>]*data-audit-more="true"[^>]*disabled=""/)
  })

  it('offers the export at the section\'s start, and not in the demo, which has nothing to export', () => {
    expect(panel({}, true)).toMatch(/<button[^>]*data-audit-export="true"[^>]*disabled=""/)
    const real = panel({ demo: false }, false)
    expect(real).toMatch(/<button[^>]*data-audit-export="true"/)
    expect(real).not.toMatch(/<button[^>]*data-audit-export="true"[^>]*disabled=""/)
    expect(text(real)).toContain('Exportieren')
  })

  it('names its filters for those who do not see them', () => {
    const markup = panel()
    for (const name of ['Aktionen', 'Ergebnis', 'Akteur', 'Von (Datum)', 'Bis (Datum)']) {
      expect(markup).toContain(`aria-label="${name}"`)
    }
  })
})

describe('the open row of an entry', () => {
  const detail = (row: AdminAuditEvent, withRun = true) => render(
    <AuditEntryDetail onOpenRun={withRun ? () => undefined : undefined} row={row} time="01.01.26, 04:04:00" />,
  )
  const facts = (markup: string) => (
    [...markup.matchAll(/(?:data-until="(\w+)" )?data-audit-fact="([^"]+)"/g)].map((match) => `${match[2]}${match[1] ? ` until ${match[1]}` : ''}`)
  )
  const full = entry({
    correlation: { request_id: 'req-9', run_id: 'run_1' },
    detail: { mode: 'research', duration_s: 184.2 },
    origin: { auth_method: 'oidc_session', ip: '203.0.113.7' },
    workspace_id: 'ws_legal',
  })

  it('repeats the moment, who and on what only where the row has no column for them', () => {
    expect(facts(detail(full)).slice(0, 3)).toEqual(['time until roomy', 'actor until wide', 'resource until wide'])
  })

  it('says what the entry belongs to and what it holds, each as its pairs', () => {
    const markup = detail(full)
    expect(facts(markup).slice(3)).toEqual(['workspace', 'Bezug', 'Einzelheiten'])
    expect(text(markup)).toContain('Arbeitsbereich ws_legal')
    expect(text(markup)).toContain('Bezug request_id: req-9 · run_id: run_1')
    expect(text(markup)).toContain('Einzelheiten mode: research · duration_s: 184.2')
  })

  it('does not say how the actor signed in or from which address', () => {
    const markup = detail(full)
    expect(markup).not.toContain('oidc_session')
    expect(markup).not.toContain('203.0.113.7')
  })

  it('leaves out what an entry does not have', () => {
    expect(facts(detail(entry({}), false))).toEqual(['time until roomy', 'actor until wide', 'resource until wide'])
  })

  it('leads to the run behind the entry, and only where there is one', () => {
    expect(detail(full)).toMatch(/<button[^>]*data-audit-open-run="true"[^>]*>Ablauf</)
    expect(detail(full, false)).not.toContain('data-audit-open-run')
  })
})
