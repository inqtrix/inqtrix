/**
 * Texts of the Markdown renderer.
 * `i18n/translations.ts` spreads them into both locales; a component reads them as `t.<group>`.
 */

const de = {
  markdown: {
    actionFailed: 'Aktion fehlgeschlagen.',
    actionWorking: 'Wird ausgeführt …',
    csvSaved: 'CSV gespeichert.',
    externalImageBlocked: 'Externes Bild von {host}',
    externalImageError: 'Bild konnte nicht geladen werden.',
    externalImageLoad: 'Externes Bild laden',
    imageFallbackAlt: 'Bild',
    mermaidCopied: 'Mermaid-Code kopiert.',
    mermaidCopy: 'Mermaid-Code kopieren',
    equation: 'Formel',
    mermaidDialogTitle: 'Diagramm',
    mermaidDiagramLabel: 'Diagramm ({type})',
    mermaidDirectivesIgnored: 'Darstellungsanweisungen im Diagrammcode wurden ignoriert; das Erscheinungsbild folgt dem Thema der Anwendung.',
    mermaidExpand: 'Diagramm vergrößern',
    mermaidPending: 'Diagramm wird erstellt …',
    mermaidError: 'Diagramm konnte nicht gerendert werden: {message}',
    mermaidSavePng: 'Diagramm als PNG speichern',
    pngSaved: 'PNG gespeichert.',
    scrollableCode: 'Horizontal scrollbarer Codeblock: {language}',
    scrollableTable: 'Horizontal scrollbare Tabelle',
    tableCopiedMarkdown: 'Tabellen-Markdown kopiert.',
    tableCopyMarkdown: 'Tabellen-Markdown kopieren',
    tableSaveCsv: 'Tabelle als CSV speichern',
    tableSavePng: 'Tabelle als PNG speichern',
    tableSourceUnavailable: 'Markdown-Quelle nicht verfügbar',
  },
  markdownError: {
    title: 'Inhalt konnte nicht angezeigt werden.',
  },
} as const

const en = {
  markdown: {
    actionFailed: 'Action failed.',
    actionWorking: 'Working …',
    csvSaved: 'CSV saved.',
    externalImageBlocked: 'External image from {host}',
    externalImageError: 'The image could not be loaded.',
    externalImageLoad: 'Load external image',
    imageFallbackAlt: 'Image',
    mermaidCopied: 'Mermaid code copied.',
    mermaidCopy: 'Copy Mermaid code',
    equation: 'Equation',
    mermaidDialogTitle: 'Diagram',
    mermaidDiagramLabel: 'Diagram ({type})',
    mermaidDirectivesIgnored: 'Styling directives in the diagram source were ignored; the appearance follows the application theme.',
    mermaidExpand: 'Enlarge diagram',
    mermaidPending: 'Rendering diagram …',
    mermaidError: 'Diagram could not be rendered: {message}',
    mermaidSavePng: 'Save diagram as PNG',
    pngSaved: 'PNG saved.',
    scrollableCode: 'Horizontally scrollable code block: {language}',
    scrollableTable: 'Horizontally scrollable table',
    tableCopiedMarkdown: 'Table Markdown copied.',
    tableCopyMarkdown: 'Copy table Markdown',
    tableSaveCsv: 'Save table as CSV',
    tableSavePng: 'Save table as PNG',
    tableSourceUnavailable: 'Markdown source unavailable',
  },
  markdownError: {
    title: 'Content could not be displayed.',
  },
} as const

export const markdownTexts = { de, en }
