import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('pdfjs-dist/build/pdf.worker.min.mjs?worker', () => ({ default: class FakeWorker {} }))

// The question: does every document get the one worker, and is a worker
// that a document took down with it replaced?

function fakePdfjs() {
  const made: Array<{ destroyed: boolean; port: Worker }> = []
  return {
    made,
    pdfjs: {
      GlobalWorkerOptions: { workerPort: null as Worker | null },
      PDFWorker: {
        create: ({ port }: { port: Worker }) => {
          const worker = { destroyed: false, port }
          made.push(worker)
          return worker as never
        },
      },
    },
  }
}

describe('the worker all documents share', () => {
  beforeEach(() => {
    vi.resetModules()
  })

  it('is made once and handed to every caller', async () => {
    const { sharedPdfWorker } = await import('./pdfWorker')
    const { made, pdfjs } = fakePdfjs()
    const first = sharedPdfWorker(pdfjs)
    const port = pdfjs.GlobalWorkerOptions.workerPort
    expect(port).not.toBeNull()
    expect(sharedPdfWorker(pdfjs)).toBe(first)
    expect(made).toHaveLength(1)
    expect(made[0].port).toBe(port)
    // The port stays the one it was.
    expect(pdfjs.GlobalWorkerOptions.workerPort).toBe(port)
  })

  it('is made anew, on the same port, once a document has taken it down', async () => {
    const { sharedPdfWorker } = await import('./pdfWorker')
    const { made, pdfjs } = fakePdfjs()
    const first = sharedPdfWorker(pdfjs)
    made[0].destroyed = true
    const second = sharedPdfWorker(pdfjs)
    expect(second).not.toBe(first)
    expect(made).toHaveLength(2)
    expect(made[1].port).toBe(made[0].port)
    expect(sharedPdfWorker(pdfjs)).toBe(second)
  })
})
