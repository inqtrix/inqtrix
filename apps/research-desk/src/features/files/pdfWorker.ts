/**
 * Single source of the pdfjs worker, shared by the in-browser text extraction
 * (`parsing.ts`) and the react-pdf viewer (`PdfViewer.tsx`). Both resolve the
 * SAME pinned `pdfjs-dist`, so one worker is correct for both and the API and
 * worker versions cannot drift apart ("API version does not match Worker
 * version").
 *
 * Loaded via Vite's `?worker` import — the bundler's first-class worker support,
 * correct in dev AND prod — and attached as `GlobalWorkerOptions.workerPort` (a
 * real `Worker` instance). This deliberately avoids the `workerSrc` URL path:
 * pdfjs-dist ships a default `workerSrc` of `"pdf.worker.mjs"` (a bare specifier
 * the browser cannot resolve), and neither the `?url` nor the
 * `new URL(..., import.meta.url)` form makes the Vite-optimized pdfjs pick up a
 * real worker here — it falls back to a fake worker ("Failed to resolve module
 * specifier 'pdf.worker.mjs'"). A real `workerPort` is unambiguous; pdfjs
 * multiplexes all documents over the one shared worker by docId.
 */

import type { PDFWorker } from 'pdfjs-dist'
import PdfjsWorker from 'pdfjs-dist/build/pdf.worker.min.mjs?worker'

type Pdfjs = {
  GlobalWorkerOptions: { workerPort: Worker | null }
  PDFWorker: { create: (params: { port: Worker }) => PDFWorker }
}

let shared: PDFWorker | null = null

/**
 * The port of the shared worker, attached to a pdfjs instance. Idempotent:
 * the first caller creates the single worker, later calls reuse it (both the
 * extractor and the viewer share one `GlobalWorkerOptions` singleton).
 *
 * Args:
 *   pdfjs: The pdfjs module (or react-pdf's re-exported `pdfjs`), narrowed to
 *     the only field this needs so callers do not depend on the full type.
 */
function workerPort(pdfjs: Pick<Pdfjs, 'GlobalWorkerOptions'>): Worker {
  pdfjs.GlobalWorkerOptions.workerPort ??= new PdfjsWorker()
  return pdfjs.GlobalWorkerOptions.workerPort
}

/**
 * The worker every document is opened with: pass it as `worker` to each
 * `getDocument` call (react-pdf: the `options` of a `Document`).
 *
 * A document that is opened without it owns the worker of the shared port
 * for as long as it lives and, while it is put away, blocks that worker for
 * every other document: one that starts in that moment throws
 * "PDFWorker.create - the worker is being destroyed". That is what happens
 * when one document follows another at once, such as a person going from
 * file to file. A document that was handed its worker does not own it and
 * blocks nothing. Should a caller forget and take the worker down with its
 * document, the next call here makes a new one.
 */
export function sharedPdfWorker(pdfjs: Pdfjs): PDFWorker {
  const port = workerPort(pdfjs)
  if (!shared || shared.destroyed) shared = pdfjs.PDFWorker.create({ port })
  return shared
}
