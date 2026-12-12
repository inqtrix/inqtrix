import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react'
import { BadgeCheck, ChevronDown, ChevronUp, ExternalLink, FileText } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { ScrollArea } from '@/components/ui/scroll-area'
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip'
import { useLocale } from '@/i18n/LocaleProvider'
import { cn } from '@/lib/utils'
import type { KnowledgeDocumentText } from '@/features/researchRuns/types'
import { OriginalFileTab } from '@/features/files/OriginalFileTab'
import { useActiveMatchScroll } from '@/features/scroll/useActiveMatchScroll'
import { viewerErrorText } from './viewerErrorText'
import {
  findFirstMatchingTarget,
  splitByRanges,
  type HighlightRange,
} from './highlight'
import { excerptHighlightRanges, HighlightedExcerpt } from './CitationExcerpt'
import type { DocumentViewerTarget, KnowledgeDataSource } from './types'
import { useFileAccessProbe } from './useFileAccessProbe'
import { fill } from '@/i18n/fill'

/** "Beleg" = the cited excerpt (the retrieved chunk, highlighted); "document" =
 * the full extracted text with span highlight; "source" = the original PDF
 * opened at the cited page with a soft page highlight. */
type ReaderTab = 'excerpt' | 'document' | 'source'

type DocumentState =
  | { kind: 'idle' }
  | { kind: 'loading' }
  | { kind: 'error'; message: string }
  | { kind: 'ready'; document: KnowledgeDocumentText }

/**
 * The citation reader. Default "Beleg" tab shows the EXACT retrieved chunk with
 * the cited span highlighted (passage-in-context) plus provenance metadata — the
 * verify-the-source view. "Dokument" opens the full extracted text with the span
 * highlighted + match navigation, loaded on demand. The PDF original is not here
 * (it lives in the file-library preview); the panel shell owns the close chrome.
 *
 * Shared with the AGENT evidence canvas: a K citation there
 * opens the same reader, so "verify the source" looks and behaves
 * identically in both desks. It is chrome-free on purpose — the caller
 * supplies the container and any close affordance.
 */
export function DocumentReader({
  collectionLabel,
  dataSource,
  target,
}: {
  collectionLabel?: string
  dataSource: KnowledgeDataSource
  target: DocumentViewerTarget
}) {
  const { t } = useLocale()
  const excerpt = target.excerpt?.trim() ? target.excerpt : ''
  const hasExcerpt = excerpt.length > 0
  const [tab, setTab] = useState<ReaderTab>(hasExcerpt ? 'excerpt' : 'document')
  const [documentState, setDocumentState] = useState<DocumentState>({ kind: 'idle' })
  // Load trigger for the full document, kept SEPARATE from documentState.kind:
  // the load effect must not depend on a value it mutates, or setting 'loading'
  // re-invalidates the effect mid-flight and the load never resolves (the
  // "Lade Dokument…"-forever bug).
  const [docRequested, setDocRequested] = useState(
    !hasExcerpt || Boolean(dataSource.canLoadFileContent),
  )
  const [activeMatch, setActiveMatch] = useState(0)
  const activeMatchRef = useRef<HTMLElement | null>(null)

  // New document → drop the previously loaded one and re-arm the loader.
  // Keyed on the document alone (a changed excerpt is a new citation, handled
  // below): another citation of the SAME document keeps the loaded text.
  // Resetting it left the Dokument tab empty, because the loader's own keys
  // did not change and it never ran again.
  useEffect(() => {
    setDocumentState({ kind: 'idle' })
    setDocRequested(!hasExcerpt || Boolean(dataSource.canLoadFileContent))
  }, [dataSource.canLoadFileContent, target.documentId])

  // New citation → back to the Beleg view and re-focus the reader on its match
  // (keyed on document AND chunk, so another occurrence of the same document
  // scrolls to its own match); a no-excerpt citation's only view is the
  // document, so it asks for it.
  useEffect(() => {
    setTab(hasExcerpt ? 'excerpt' : 'document')
    setActiveMatch(0)
    if (!hasExcerpt) setDocRequested(true)
  }, [target.documentId, target.chunkIndex, hasExcerpt])

  // Load the FULL document once requested (Dokument tab opened, or no excerpt).
  // The Beleg view needs only the in-citation excerpt, so a small citation never
  // pulls a large document. Deps deliberately EXCLUDE documentState.kind.
  useEffect(() => {
    if (!docRequested) return
    let ignore = false
    setDocumentState({ kind: 'loading' })
    dataSource
      .loadDocumentText(target.documentId)
      .then((document) => {
        if (!ignore) setDocumentState({ document, kind: 'ready' })
      })
      .catch((error: unknown) => {
        if (!ignore) {
          setDocumentState({
            kind: 'error',
            message: viewerErrorText(error, t),
          })
        }
      })
    return () => {
      ignore = true
    }
  }, [docRequested, target.documentId, dataSource, t])

  const openDocument = () => {
    setTab('document')
    setDocRequested(true)
  }

  const excerptMatches = useMemo<HighlightRange[]>(
    () => (hasExcerpt ? excerptHighlightRanges(excerpt, target.highlightTargets) : []),
    [excerpt, hasExcerpt, target.highlightTargets],
  )
  const documentText = documentState.kind === 'ready' ? documentState.document.text : ''
  const matches = useMemo<HighlightRange[]>(
    () => (documentText ? findFirstMatchingTarget(documentText, target.highlightTargets) : []),
    [documentText, target.highlightTargets],
  )
  const segments = useMemo(() => splitByRanges(documentText, matches), [documentText, matches])
  useEffect(() => {
    setActiveMatch(0)
  }, [matches.length])
  useActiveMatchScroll({
    activeIndex: activeMatch,
    contentKey: `${target.documentId}:${target.chunkIndex ?? 'none'}`,
    enabled: tab === 'document' && documentState.kind === 'ready',
    targetRef: activeMatchRef,
  })

  const title = documentState.kind === 'ready' ? documentState.document.title : target.title ?? ''
  const sectionLabel = typeof target.chunkIndex === 'number'
    ? fill(t.knowledge.viewerSection, { n: String(target.chunkIndex + 1) })
    : null
  const subtitle = [collectionLabel, sectionLabel].filter(Boolean).join(' · ')

  // The original PDF (server file id lives in the loaded document's metadata).
  // The "Quelle" tab shows when the deployment serves file content; once the
  // document loads, a missing file id reads as "no original".
  const fileId = documentState.kind === 'ready'
    ? stringOrNull(documentState.document.metadata.file_id)
    : null
  const fileAccess = useFileAccessProbe(dataSource, fileId)
  const canShowSource = fileAccess === 'allowed'
  useEffect(() => {
    if (tab === 'source' && !canShowSource) {
      setTab(hasExcerpt ? 'excerpt' : 'document')
    }
  }, [canShowSource, hasExcerpt, tab])
  const loadFile = useCallback((): Promise<{ blob: Blob; contentType: string }> => {
    if (!fileId || !dataSource.loadFileContent) {
      return Promise.reject(new Error(t.knowledge.viewerError))
    }
    return dataSource.loadFileContent(fileId)
  }, [dataSource, fileId, t])
  // Opening the source PDF needs the document's metadata (for its file id), so
  // it arms the same lazy document loader the Dokument tab uses.
  const openSource = () => {
    setTab('source')
    setDocRequested(true)
  }
  // Tabs are independent of the excerpt: a citation WITHOUT an excerpt (older
  // payload, or grounding off) still reaches Dokument + Quelle. Excerpt shows
  // only when there is one; Quelle only when the deployment serves files.
  const readerTabs: ReaderTab[] = [
    ...(hasExcerpt ? (['excerpt'] as ReaderTab[]) : []),
    'document' as ReaderTab,
    ...(canShowSource ? (['source'] as ReaderTab[]) : []),
  ]

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="shrink-0 border-b border-border px-3 py-2">
        <div className="flex min-w-0 items-start gap-2">
          <FileText className="mt-0.5 icon-sm shrink-0 text-foreground/80" />
          <div className="min-w-0 flex-1">
            <div className="flex min-w-0 items-center gap-1.5">
              <h3 className="min-w-0 truncate t-list text-foreground">{title || target.title}</h3>
              {target.verified && (
                <Tooltip>
                  <TooltipTrigger asChild>
                    <span className="inline-flex shrink-0 items-center gap-0.5 rounded bg-success-subtle px-1 py-0.5 t-hint font-medium text-success">
                      <BadgeCheck className="icon-xs" />
                      {t.knowledge.viewerVerified}
                    </span>
                  </TooltipTrigger>
                  <TooltipContent side="top">{t.knowledge.viewerVerifiedTooltip}</TooltipContent>
                </Tooltip>
              )}
            </div>
            {subtitle && <p className="truncate t-meta-sm text-muted-foreground">{subtitle}</p>}
          </div>
        </div>
        {readerTabs.length > 1 && (
          <div
            className={cn(
              'mt-2 grid h-control-sm min-w-36 rounded-md bg-accent p-0.5',
              readerTabs.length === 3 ? 'grid-cols-3' : 'grid-cols-2',
            )}
          >
            {readerTabs.map((tabKey) => (
              <button
                aria-pressed={tab === tabKey}
                className={cn(
                  'inline-flex items-center justify-center rounded-sm px-2 text-xs font-medium transition-colors inqtrix-focus',
                  tab === tabKey
                    ? 'bg-card text-foreground shadow-thumb'
                    : 'text-muted-foreground hover:text-foreground',
                )}
                key={tabKey}
                onClick={() => {
                  if (tabKey === 'document') openDocument()
                  else if (tabKey === 'source') openSource()
                  else setTab('excerpt')
                }}
                type="button"
              >
                {tabKey === 'excerpt'
                  ? t.knowledge.viewerExcerpt
                  : tabKey === 'document'
                    ? t.knowledge.viewerDocument
                    : t.knowledge.viewerSource}
              </button>
            ))}
          </div>
        )}
        {tab === 'document' && matches.length > 0 && (
          <div className="mt-2 flex w-fit items-center gap-0.5 rounded-md border border-border bg-surface px-1 py-0.5">
            <span className="px-1 t-hint tabular-nums text-muted-foreground">
              {t.knowledge.viewerMatches} {activeMatch + 1}/{matches.length}
            </span>
            <Button
              aria-label={t.knowledge.viewerPrevMatch}
              onClick={() => setActiveMatch((current) => (current - 1 + matches.length) % matches.length)}
              size="icon"
              type="button"
              variant="ghost"
            >
              <ChevronUp className="size-3.5" />
            </Button>
            <Button
              aria-label={t.knowledge.viewerNextMatch}
              onClick={() => setActiveMatch((current) => (current + 1) % matches.length)}
              size="icon"
              type="button"
              variant="ghost"
            >
              <ChevronDown className="size-3.5" />
            </Button>
          </div>
        )}
      </div>

      {tab === 'excerpt' ? (
        <ScrollArea className="min-h-0 flex-1">
          <div className="w-full px-5 py-5">
            <p className="mb-2 t-hint font-semibold uppercase tracking-wide text-muted-foreground">
              {t.knowledge.viewerExcerptLabel}
            </p>
            <blockquote className="border-l-2 border-brand/40 pl-3 t-meta leading-6 text-foreground/90">
              <HighlightedExcerpt ranges={excerptMatches} text={excerpt} />
            </blockquote>
            {target.highlightTargets.length > 0 && excerptMatches.length === 0 && (
              <p className="mt-3 t-hint text-muted-foreground">{t.knowledge.viewerExcerptNoSpan}</p>
            )}
            <button
              className="mt-4 inline-flex items-center gap-1.5 rounded-md border border-border bg-surface px-2.5 py-1 t-meta-sm text-foreground transition-colors hover:bg-accent/60"
              onClick={openDocument}
              type="button"
            >
              <ExternalLink className="icon-xs" />
              {t.knowledge.viewerOpenInDocument}
            </button>
          </div>
        </ScrollArea>
      ) : tab === 'source' ? (
        <div className="flex min-h-0 flex-1 flex-col">
          {documentState.kind === 'loading' && (
            <p className="px-5 py-5 t-hint text-muted-foreground">{t.knowledge.viewerLoading}</p>
          )}
          {documentState.kind === 'error' && (
            <p className="px-5 py-5 t-meta text-destructive">{documentState.message}</p>
          )}
          {documentState.kind === 'ready'
            ? fileId && canShowSource
              ? (
                <OriginalFileTab
                  fileName={title}
                  highlightPage={target.pageNumber ?? null}
                  highlightTargets={target.highlightTargets}
                  load={loadFile}
                />
              )
              : (
                <p className="px-5 py-5 t-meta text-muted-foreground">{t.knowledge.viewerSourceNone}</p>
              )
            : null}
        </div>
      ) : (
        <ScrollArea className="min-h-0 flex-1">
          <div className="w-full px-5 py-5">
            {documentState.kind === 'loading' && (
              <p className="t-hint text-muted-foreground">{t.knowledge.viewerLoading}</p>
            )}
            {documentState.kind === 'error' && (
              <p className="t-meta text-destructive">{documentState.message}</p>
            )}
            {documentState.kind === 'ready' && (
              <>
                {target.highlightTargets.length > 0 && matches.length === 0 && (
                  <p className="mb-3 t-hint text-muted-foreground">{t.knowledge.viewerNoMatches}</p>
                )}
                <div className="whitespace-pre-wrap t-body text-foreground">
                  {segments.map((segment, index) => (
                    segment.rangeIndex === null ? (
                      <span key={index}>{segment.text}</span>
                    ) : (
                      <mark
                        className={cn(
                          'rounded-sm bg-brand/20 px-0.5 text-foreground',
                          segment.rangeIndex === activeMatch && 'ring-1 ring-brand/50',
                        )}
                        key={index}
                        ref={segment.rangeIndex === activeMatch
                          ? (node) => {
                            activeMatchRef.current = node
                          }
                          : undefined}
                      >
                        {segment.text}
                      </mark>
                    )
                  ))}
                </div>
              </>
            )}
          </div>
        </ScrollArea>
      )}
    </div>
  )
}

/** Non-empty trimmed string, else null — for optional document metadata. */
function stringOrNull(value: unknown): string | null {
  return typeof value === 'string' && value.trim() !== '' ? value : null
}
