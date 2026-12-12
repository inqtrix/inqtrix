/**
 * A sample PDF for a file of the demo project. The demo has no server and so
 * no original of its files; with this sample it still shows a file itself and
 * not only the text read from it. The pages say that they are a sample.
 */

const PAGE_WIDTH = 595
const PAGE_HEIGHT = 842
const MARGIN = 72
const LINE_CHARS = 78

/** Characters outside Latin-1 that the standard fonts of a PDF know. */
const WIN_ANSI: Record<string, number> = {
  '€': 0x80, '‚': 0x82, '„': 0x84, '…': 0x85, '‘': 0x91, '’': 0x92,
  '“': 0x93, '”': 0x94, '•': 0x95, '–': 0x96, '—': 0x97,
}

const PARAGRAPHS = [
  'Diese Seite gehört zu einem Beispieldokument der Vorführung. Sie steht für eine Datei, die im Betrieb vom Server kommt, und hat keinen fachlichen Inhalt.',
  'Beim Hochladen liest Inqtrix den Text einer Datei und legt ihn neben das Original. Der gelesene Text ist das, was eine Sitzung über das Kürzel der Datei bekommt.',
  'Ins Wissen aufgenommen, wird der Text in Abschnitte geteilt. Der Agent findet dann die Stellen, die zu einer Frage passen, und nennt die Seite, von der sie stammen.',
  'Das Original bleibt, wie es hochgeladen wurde. Wer einer Angabe nachgehen will, sieht hier die Seite so, wie sie im Dokument steht.',
  'Sammlungen und Gruppen ordnen die Dateien. Eine Datei liegt an genau einem Ort und lässt sich jederzeit an einen anderen verschieben.',
]

function hex(text: string): string {
  let out = ''
  for (const char of text) {
    const code = char.charCodeAt(0)
    const byte = WIN_ANSI[char] ?? (code >= 0x20 && code <= 0xff ? code : 0x3f)
    out += byte.toString(16).padStart(2, '0')
  }
  return `<${out}>`
}

function wrap(text: string): string[] {
  const lines: string[] = []
  let line = ''
  for (const word of text.split(' ')) {
    if (line && line.length + word.length + 1 > LINE_CHARS) {
      lines.push(line)
      line = word
    } else {
      line = line ? `${line} ${word}` : word
    }
  }
  if (line) lines.push(line)
  return lines
}

function pageContent(title: string, page: number, pages: number): string {
  const top = PAGE_HEIGHT - MARGIN
  const parts: string[] = []
  if (page === 1) {
    parts.push(`BT /F2 20 Tf ${MARGIN} ${top - 8} Td ${hex(title)} Tj ET`)
    parts.push(`BT /F1 11 Tf ${MARGIN} ${top - 32} Td ${hex('Beispieldokument der Vorführung')} Tj ET`)
  } else {
    parts.push(`BT /F2 14 Tf ${MARGIN} ${top - 4} Td ${hex(`Abschnitt ${page - 1}`)} Tj ET`)
  }
  const body: string[] = []
  // Every page starts at another paragraph, so that no two look alike.
  for (let nth = 0; nth < 4; nth += 1) {
    body.push(...wrap(PARAGRAPHS[(page + nth) % PARAGRAPHS.length]), '')
  }
  const start = page === 1 ? top - 80 : top - 40
  parts.push(`BT /F1 11 Tf 16 TL ${MARGIN} ${start} Td ${body.map((line) => `${hex(line)} Tj T*`).join(' ')} ET`)
  parts.push(`0.75 G 0.5 w ${MARGIN} 58 m ${PAGE_WIDTH - MARGIN} 58 l S`)
  parts.push(`BT /F1 9 Tf ${MARGIN} 40 Td ${hex(`${title} · Seite ${page} von ${pages}`)} Tj ET`)
  return parts.join('\n')
}

/** The sample as a PDF with as many pages as the file says it has. */
export function demoOriginalPdf({ pages, title }: { pages: number; title: string }): Blob {
  const count = Math.max(1, Math.min(pages, 60))
  const objects: string[] = []
  const pageIds = Array.from({ length: count }, (_, index) => 5 + index * 2)
  objects[1] = '<< /Type /Catalog /Pages 2 0 R >>'
  objects[2] = `<< /Type /Pages /Kids [${pageIds.map((id) => `${id} 0 R`).join(' ')}] /Count ${count} >>`
  objects[3] = '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>'
  objects[4] = '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold /Encoding /WinAnsiEncoding >>'
  pageIds.forEach((id, index) => {
    const content = pageContent(title, index + 1, count)
    objects[id] = `<< /Type /Page /Parent 2 0 R /MediaBox [0 0 ${PAGE_WIDTH} ${PAGE_HEIGHT}] `
      + `/Resources << /Font << /F1 3 0 R /F2 4 0 R >> >> /Contents ${id + 1} 0 R >>`
    objects[id + 1] = `<< /Length ${content.length} >>\nstream\n${content}\nendstream`
  })

  // Every character written is one byte, so a string's length is its offset.
  let file = '%PDF-1.4\n'
  const offsets: number[] = []
  for (let id = 1; id < objects.length; id += 1) {
    offsets[id] = file.length
    file += `${id} 0 obj\n${objects[id]}\nendobj\n`
  }
  const xref = file.length
  file += `xref\n0 ${objects.length}\n0000000000 65535 f \n`
  for (let id = 1; id < objects.length; id += 1) {
    file += `${String(offsets[id]).padStart(10, '0')} 00000 n \n`
  }
  file += `trailer\n<< /Size ${objects.length} /Root 1 0 R >>\nstartxref\n${xref}\n%%EOF\n`
  return new Blob([file], { type: 'application/pdf' })
}
