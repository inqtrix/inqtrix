/**
 * Texts of the file views: the preview and the PDF viewer.
 * `i18n/translations.ts` spreads them into both locales; a component reads them as `t.<group>`.
 */

const de = {
  filePreview: {
    open: 'Datei ansehen',
    tabMarkdown: 'Markdown',
    tabOriginal: 'Original',
    markdownLoading: 'Lade Inhalt…',
    markdownError: 'Inhalt konnte nicht geladen werden.',
    markdownEmpty: 'Aus dieser Datei konnte kein Text extrahiert werden.',
    originalUnavailable: 'Original auf diesem Server nicht verfügbar.',
  },
  pdfViewer: {
    loading: 'Lade PDF…',
    error: 'PDF konnte nicht geladen werden.',
    originalLoading: 'Lade Original…',
    noPreview: 'Keine Vorschau für diesen Dateityp.',
    download: 'Datei herunterladen',
    zoomIn: 'Vergrößern',
    zoomOut: 'Verkleinern',
    zoomReset: 'Zoom zurücksetzen',
    page: 'Seite {page} von {pages}',
    pagesRegion: 'Seiten des Dokuments',
    pagesRail: 'Alle Seiten',
    goToPage: 'Seite {page}',
  },
} as const

const en = {
  filePreview: {
    open: 'View file',
    tabMarkdown: 'Markdown',
    tabOriginal: 'Original',
    markdownLoading: 'Loading content…',
    markdownError: 'The content could not be loaded.',
    markdownEmpty: 'No text could be extracted from this file.',
    originalUnavailable: 'Original not available on this server.',
  },
  pdfViewer: {
    loading: 'Loading PDF…',
    error: 'The PDF could not be loaded.',
    originalLoading: 'Loading original…',
    noPreview: 'No preview for this file type.',
    download: 'Download file',
    zoomIn: 'Zoom in',
    zoomOut: 'Zoom out',
    zoomReset: 'Reset zoom',
    page: 'Page {page} of {pages}',
    pagesRegion: 'Pages of the document',
    pagesRail: 'All pages',
    goToPage: 'Page {page}',
  },
} as const

export const filesTexts = { de, en }
