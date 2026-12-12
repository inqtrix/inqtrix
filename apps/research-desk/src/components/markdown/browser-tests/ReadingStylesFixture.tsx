import '@fontsource-variable/inter/index.css'
import 'katex/dist/katex.min.css'
import '@/styles/globals.css'

import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'

import { AppProviders } from '@/app/AppProviders'
import { MarkdownRenderer } from '@/components/markdown/MarkdownRenderer'
import { MarkdownEditorSurface } from '@/features/editor/core/MarkdownEditorSurface'
import { editorCopy } from '@/features/editor/editorCopy'
import demoReport from '@/features/project/demoContent/search-history/run-12d525a.md?raw'
import type { EditorDocumentRecord } from '@/features/project/types'
import { useTheme, type ThemeMode } from '@/theme/ThemeProvider'

/**
 * One text under the two reading styles of the app, shown and edited:
 * `surface=renderer-chat|renderer-report` draws it with the renderer in its
 * conversation or its document style, `surface=editor|editor-embedded` opens
 * it in the editor standing alone (document style) or embedded
 * (conversation style), and `surface=both` sets the two styles of the
 * renderer side by side; `surface=report-both` does the same with a report
 * of a research from the demo (headings, lists, two tables, source marks), so
 * that the style a report uses can be chosen by looking.
 * `surface=wide-chat|wide-report` sets a table wider
 * than its narrow column (420 px, or 600 px in the document style) and one
 * that fits, in the renderer's conversation or document style. `theme=light|dark` picks the
 * theme. `changed=3,12`
 * marks the blocks over those source lines as a review's change does, in
 * the renderer's conversation style.
 *
 * The text holds each common kind of block once, every one between two
 * paragraphs, so that the room between blocks can be told apart from the
 * blocks themselves.
 */
const parameters = new URLSearchParams(window.location.search)
const surface = parameters.get('surface') ?? 'both'
const theme: ThemeMode = parameters.get('theme') === 'dark' ? 'dark' : 'light'
/** A table whose long words need more room than a narrow column has, and
 * one that fits. */
const WIDE = [
  '| Land | Förderung und Höhe | Zentrale Bedingungen | Quelle |',
  '| --- | --- | --- | --- |',
  '| Deutschland | Klimageschwindigkeitsbonus | Selbstnutzungsvoraussetzung | Förderbankmerkblatt |',
  '| Österreich | Sanierungsoffensive | Heizungsaustauschpflicht | Bundesprogrammseite |',
  '',
  'Ein Absatz zwischen den zwei Tabellen.',
  '',
  '| A | B |',
  '| --- | --- |',
  '| eins | zwei |',
].join('\n')

/** The body of a report of a research from the demo, without its head. */
const REPORT = demoReport.replace(/^---\n[\s\S]*?\n---\n/, '').trimStart()

const changed = new Set((parameters.get('changed') ?? '').split(',').filter(Boolean).map(Number))

const SAMPLE = [
  '# Erste Überschrift der Probe',
  '',
  'Absatz eins nach der ersten Überschrift, mit **fettem Wort**, *kursivem Wort*, `code im satz` und einem [Verweis zur Probe](https://example.org/probe).',
  '',
  'Absatz zwei folgt auf Absatz eins.',
  '',
  '## Zweite Überschrift der Probe',
  '',
  'Absatz drei nach der zweiten Überschrift.',
  '',
  '- Punkt alpha der Liste',
  '- Punkt beta der Liste',
  '- Punkt gamma der Liste',
  '',
  'Absatz vier nach der Liste.',
  '',
  '1. Schritt eins der Nummernliste',
  '2. Schritt zwei der Nummernliste',
  '',
  'Absatz fünf nach der Nummernliste.',
  '',
  '> Zitat der Probe in einer Zeile.',
  '',
  'Absatz sechs nach dem Zitat.',
  '',
  '### Dritte Überschrift der Probe',
  '',
  'Absatz sieben nach der dritten Überschrift.',
  '',
  '| Spalte A | Spalte B |',
  '| --- | --- |',
  '| Zelle eins | Zelle zwei |',
  '| Zelle drei | Zelle vier |',
  '',
  'Absatz acht nach der Tabelle.',
  '',
  '```text',
  'codeblock der probe zeile eins',
  'codeblock der probe zeile zwei',
  '```',
  '',
  'Absatz neun nach dem Codeblock.',
  '',
  '#### Vierte Überschrift der Probe',
  '',
  'Absatz zehn am Ende.',
  '',
].join('\n')

const noOp = () => undefined
const noOpAsync = async () => undefined
const textImprovement = { enabled: false, workspaceId: 'browser-fixture' }

function ApplyTheme() {
  const { setContrastMode, setPreset, setTheme } = useTheme()
  useEffect(() => {
    setTheme(theme)
    setPreset('petrol')
    setContrastMode('standard')
  }, [setContrastMode, setPreset, setTheme])
  return null
}

function EditedText({ embedded }: { embedded: boolean }) {
  const [document] = useState<EditorDocumentRecord>(() => ({
    contentMarkdown: SAMPLE,
    createdAt: '2026-09-01T08:00:00.000Z',
    folderId: null,
    id: 'reading-styles-document',
    revision: 1,
    source: 'blank',
    title: 'Reading styles.md',
    updatedAt: '2026-09-01T08:00:00.000Z',
  }))
  return (
    <MarkdownEditorSurface
      comments={[]}
      copy={editorCopy.de}
      diffAnchorMarkdown={null}
      document={document}
      embedded={embedded}
      isDiffVisible={false}
      mode="live"
      onAcceptSuggestion={noOp}
      onChange={noOp}
      onCreateComment={noOp}
      onEditSuggestion={noOp}
      onEditorReady={noOp}
      onMarkSuggestionStale={noOp}
      onRefineSuggestion={noOpAsync}
      onRejectSuggestion={noOp}
      onSelectComment={noOp}
      onStopSuggestion={noOp}
      runningSuggestionIds={[]}
      selectedCommentId={null}
      suggestionErrors={{}}
      suggestions={[]}
      textImprovement={textImprovement}
    />
  )
}

/** The columns the app itself sets a text in: the conversation's and the
 * document's. Neither names a size or a line height; the styles do. */
const CONVERSATION_COLUMN = 'mx-auto max-w-4xl text-sm leading-snug text-foreground'
const DOCUMENT_COLUMN = 'mx-auto w-full min-w-0 max-w-3xl [overflow-wrap:anywhere]'

function ReadingStylesFixture() {
  if (surface === 'both' || surface === 'report-both') {
    const text = surface === 'both' ? SAMPLE : REPORT
    return (
      <main className="grid min-h-screen grid-cols-2 gap-8 bg-background p-6 text-foreground" data-reading-surface={surface}>
        <ApplyTheme />
        <section data-reading-style="conversation">
          <div className={CONVERSATION_COLUMN}><MarkdownRenderer markdown={text} variant="chat" /></div>
        </section>
        <section data-reading-style="document">
          <div className={DOCUMENT_COLUMN}><MarkdownRenderer markdown={text} variant="report" /></div>
        </section>
      </main>
    )
  }
  if (surface === 'wide-chat' || surface === 'wide-report') {
    return (
      <main className="min-h-screen bg-background p-6 text-foreground" data-reading-surface={surface}>
        <ApplyTheme />
        {/* The document style gives a table at least 560 px: its column is
            600 px wide, so that a small table fits there too. */}
        <div
          className={surface === 'wide-chat' ? CONVERSATION_COLUMN : DOCUMENT_COLUMN}
          data-reading-text=""
          style={{ width: surface === 'wide-chat' ? 420 : 600 }}
        >
          <MarkdownRenderer markdown={WIDE} variant={surface === 'wide-chat' ? 'chat' : 'report'} />
        </div>
      </main>
    )
  }
  const conversation = surface === 'renderer-chat' || surface === 'editor-embedded'
  return (
    <main className="min-h-screen bg-background p-6 text-foreground" data-reading-surface={surface}>
      <ApplyTheme />
      <div className={conversation ? CONVERSATION_COLUMN : DOCUMENT_COLUMN} data-reading-text="">
        {surface === 'renderer-chat' ? (
          <MarkdownRenderer changedLines={changed.size > 0 ? changed : undefined} markdown={SAMPLE} variant="chat" />
        ) : null}
        {surface === 'renderer-report' ? <MarkdownRenderer markdown={SAMPLE} variant="report" /> : null}
        {surface === 'editor' ? <EditedText embedded={false} /> : null}
        {surface === 'editor-embedded' ? <EditedText embedded /> : null}
      </div>
    </main>
  )
}

createRoot(document.getElementById('root')!).render(
  <AppProviders>
    <ReadingStylesFixture />
  </AppProviders>,
)
