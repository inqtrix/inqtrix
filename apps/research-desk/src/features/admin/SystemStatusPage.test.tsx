import type { ReactNode } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { AdminSystemRuntime } from '@/api/inqtrixClient'
import type { InqtrixCapabilities } from '@/features/researchRuns/types'
import { LocaleProvider } from '@/i18n/LocaleProvider'
import { seedAdminSystemRuntime, seedDemoStack, seedSystemCapabilities, seedSystemHealth } from './demo'
import { SystemStatusPanel } from './SystemStatusPanel'

// The question: is the system a page of the administration like the others:
// groups of facts with a name at the start of the line and what the server
// says at the end, a state as a dot and a word in the tone it deserves, and
// the functions as a list whose rows open, with nothing behind a tooltip?

function render(node: ReactNode): string {
  return renderToStaticMarkup(<LocaleProvider initialLocale="de">{node}</LocaleProvider>)
}

function page({
  capabilities = seedSystemCapabilities(),
  runtime = seedAdminSystemRuntime(),
  runtimeError = null,
  runtimeStatus = 'ready',
}: {
  capabilities?: InqtrixCapabilities | null
  runtime?: AdminSystemRuntime | null
  runtimeError?: string | null
  runtimeStatus?: 'error' | 'idle' | 'loading' | 'ready'
} = {}): string {
  return render(
    <SystemStatusPanel
      capabilities={capabilities}
      health={seedSystemHealth()}
      modelCount={seedDemoStack().models?.models_catalog?.length ?? 0}
      runtime={runtime}
      runtimeError={runtimeError}
      runtimeStatus={runtimeStatus}
    />,
  )
}

const text = (markup: string) => markup.replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ').trim()

/** What the fact of one name says: its value's markup. */
function fact(markup: string, label: string): string {
  // A fact holds spans only, so its markup ends where its own element ends.
  const found = markup
    .split('data-settings-fact="true">')
    .slice(1)
    .map((part) => part.split('</div>')[0])
    .find((part) => text(part).startsWith(label))
  if (!found) throw new Error(`no fact named ${label}`)
  return found
}

/** The states a piece of markup shows, each as its tone and its word. */
function states(markup: string): string[] {
  return [...markup.matchAll(/data-system-state="(\w+)"[^>]*>([^<]+)</g)].map((match) => `${match[1]}: ${match[2]}`)
}

describe('the page of the system', () => {
  it('begins with what it is for and groups its facts under quiet headings', () => {
    const markup = page()
    expect(markup).toContain('data-section-intro')
    const headings = [...markup.matchAll(/<h3[^>]*>([^<]+)<\/h3>/g)].map((match) => match[1].replace(/&amp;/g, '&'))
    expect(headings).toEqual(['Identität & Provider', 'Persistenz & Ausführung', 'Dateien & Wissen', 'Beobachtbarkeit', 'Funktionen'])
    // Every heading has the role of a caption; none is a title of its own weight.
    expect(markup.match(/<h3 class="t-caption text-muted-foreground/g)).toHaveLength(5)
  })

  it('says a fact as a name and what the server reports, names of the server in the font of names', () => {
    const markup = page()
    expect(text(fact(markup, 'LLM-Provider'))).toBe('LLM-Provider anthropic')
    expect(fact(markup, 'LLM-Provider')).toMatch(/class="t-mono text-foreground" data-system-code="true">anthropic</)
    // A number is a number, a count is words.
    expect(fact(markup, 'Chat-Limit je API-Prozess')).toMatch(/data-system-count="true">100</)
    expect(text(fact(markup, 'Modell-Auswahl'))).toBe('Modell-Auswahl 3 Modelle')
    expect(fact(markup, 'Modell-Auswahl')).not.toContain('data-system-code')
  })

  it('shows no state as a coloured label', () => {
    const markup = page()
    for (const pill of ['bg-success-subtle', 'bg-brand-subtle', 'bg-warning/10', 'bg-destructive/10']) {
      expect(markup).not.toContain(pill)
    }
  })

  it('says what works in green and what needs attention in yellow', () => {
    const markup = page()
    expect(states(fact(markup, 'Persistenz'))).toEqual(['done: Dauerhaft'])
    expect(states(fact(markup, 'Queue'))).toEqual(['done: Erreichbar'])
    expect(states(fact(markup, 'Tracing'))).toEqual(['done: Aktiv'])
    expect(states(fact(markup, 'Trace-Aufbewahrung'))).toEqual(['attention: Ohne Worker nicht durchgesetzt'])

    const troubled = seedAdminSystemRuntime()
    troubled.storage = { backend: 'memory', durable: false }
    troubled.files = { ...troubled.files, object_store_available: false }
    troubled.knowledge = { ...troubled.knowledge, vector_store_available: false }
    troubled.observability = { ...troubled.observability, content_capture: true, tracing_active: false }
    const worse = page({ runtime: troubled })
    expect(states(fact(worse, 'Persistenz'))).toEqual(['attention: Flüchtig'])
    expect(states(fact(worse, 'Dateispeicher'))).toEqual(['attention: Nicht erreichbar'])
    expect(states(fact(worse, 'Vector Store'))).toEqual(['attention: Nicht erreichbar'])
    expect(states(fact(worse, 'Tracing'))).toEqual(['attention: Inaktiv (Extra fehlt?)'])
    expect(states(fact(worse, 'Trace-Inhalte'))).toEqual(['attention: Erfasst (redigiert)'])
  })

  it('says what merely is so as a word, without a dot', () => {
    const markup = page()
    expect(states(fact(markup, 'Trace-Inhalte'))).toEqual([])
    expect(text(fact(markup, 'Trace-Inhalte'))).toBe('Trace-Inhalte Nur Metadaten')
    // How the queue is run is a word beside its state, not a second state.
    expect(text(fact(markup, 'Queue'))).toBe('Queue Memory Erreichbar In-process')
  })

  it('says that the facts of the runtime are on their way, or why they are missing', () => {
    const loading = page({ runtime: null, runtimeStatus: 'loading' })
    expect(loading.match(/data-system-unavailable="true">Runtime-Status wird geladen\.</g)).toHaveLength(3)
    const failed = page({ runtime: null, runtimeError: 'HTTP 503', runtimeStatus: 'error' })
    expect(failed.match(/data-system-unavailable="true">HTTP 503</g)).toHaveLength(3)
    // What does not come from the runtime still stands.
    expect(text(fact(failed, 'LLM-Provider'))).toBe('LLM-Provider anthropic')
  })
})

describe('the functions of the installation', () => {
  const rows = (markup: string) => (
    [...markup.matchAll(/data-system-feature="(\w+)"[\s\S]*?data-list-title="true">([^<]+)<[\s\S]*?data-system-state="(\w+)"[^>]*>([^<]+)</g)]
      .map((match) => `${match[1]} | ${match[2]} | ${match[3]}: ${match[4]}`)
  )

  it('are a list: what each is and whether it is on', () => {
    const markup = page()
    const columns = [...markup.matchAll(/role="columnheader"[^>]*>([^<]*)</g)].map((match) => match[1])
    expect(columns).toEqual(['Funktion', 'Status'])
    expect(rows(markup).slice(0, 3)).toEqual([
      'openapi | API-Dokumentation | done: An',
      'contextual_retrieval | Kontext-Anreicherung | rest: Aus',
      'document_parser | Dokumenten-Parser | done: An',
    ])
    expect(rows(markup)).toContain('knowledge | Wissen | done: An')
  })

  it('keep what they are about under their rows, not behind a hint', () => {
    const markup = page()
    // Every row can be opened; closed, none shows its text.
    expect(markup.match(/data-list-name="true"[^>]*aria-expanded="false"/g)).toHaveLength(rows(markup).length)
    expect(markup).not.toContain('data-list-expansion')
    expect(markup).not.toContain('Info zu')
    expect(markup).not.toContain('role="tooltip"')
  })

  it('say in yellow that a function is disturbed', () => {
    const capabilities: InqtrixCapabilities = {
      ...seedSystemCapabilities(),
      feature_status: { sharing: { available: false, configured: true, reason_code: 'service_unreachable', state: 'degraded' } },
    }
    expect(rows(page({ capabilities }))).toContain('sharing | Direkte Freigaben | attention: Gestört')
  })

  it('say that the server names no functions, and still what the runtime knows', () => {
    const markup = page({ capabilities: null, runtime: null, runtimeStatus: 'error' })
    expect(markup).toContain('data-system-features-unavailable')
    expect(rows(markup)).toEqual(['openapi | API-Dokumentation | rest: Aus'])
  })
})
