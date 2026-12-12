import { withFrontmatter } from '@/features/project/markdown'
import type { ResearchRunRecord } from '@/features/project/types'
import { aiDisclosureFrontmatter, withAiDisclosure } from '@/lib/aiDisclosure'
import { foldToAscii } from '@/lib/asciiFold'

/**
 * A report of a research leaves the app as a file: Markdown or Word. The file
 * says what made it twice, as front matter for machines and as a closing
 * note for whoever opens it.
 */

/** The file's name: the day it was asked, the run and the title, plainly. */
export function reportFileName(run: ResearchRunRecord, extension: 'docx' | 'md'): string {
  const plain = (value: string) => foldToAscii(value)
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 60)
  const date = run.submittedAt.slice(0, 10).replace(/-/g, '')
  return `${date}_${plain(run.runId)}_${plain(run.summary.title) || 'bericht'}.${extension}`
}

/** The report as the Markdown file holds it. */
export function reportMarkdownFile(markdown: string, notice: string): string {
  return withFrontmatter(aiDisclosureFrontmatter(notice), withAiDisclosure(markdown, notice))
}

function download(blob: Blob, fileName: string) {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = fileName
  link.style.display = 'none'
  document.body.appendChild(link)
  link.click()
  document.body.removeChild(link)
  window.setTimeout(() => URL.revokeObjectURL(url), 0)
}

export function exportReportMarkdown(run: ResearchRunRecord, notice: string): void {
  const markdown = run.result?.markdown
  if (!markdown) return
  download(new Blob([reportMarkdownFile(markdown, notice)], { type: 'text/markdown;charset=utf-8' }), reportFileName(run, 'md'))
}

/** Word through the Editor's export, loaded when it is first asked for. */
export async function exportReportWord(run: ResearchRunRecord, locale: string, notice: string): Promise<void> {
  const markdown = run.result?.markdown
  if (!markdown) return
  const { exportMarkdownToDocx } = await import('@/features/editor/export/docxExport')
  await exportMarkdownToDocx(markdown.trimEnd(), run.summary.title, locale as 'de' | 'en', { notice })
}
