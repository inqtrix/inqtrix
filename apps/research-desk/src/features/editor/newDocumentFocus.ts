/**
 * A document a person creates takes the cursor once the editor shows it, from
 * whichever place it was created: the corner's "+ Neu", the sidebar or the
 * empty editor. Who creates one says so here; the editor takes the request
 * when it shows a document created since. The request is not project state:
 * it lives only until the document opens, or until the next request.
 */

let requestedAt: number | null = null

/** Asks that the next document created from now on take the cursor. */
export function requestNewDocumentFocus(now = Date.now()): void {
  requestedAt = now
}

/**
 * Whether the document shown now is the one a person just created; it then
 * takes the cursor, and the request is spent. A document older than the
 * request, such as one opened by a click, leaves the request waiting.
 */
export function takeNewDocumentFocus(document: { createdAt: string }): boolean {
  if (requestedAt === null) return false
  const created = Date.parse(document.createdAt)
  if (Number.isNaN(created) || created < requestedAt) return false
  requestedAt = null
  return true
}

/** For tests: forgets a request. */
export function resetNewDocumentFocus(): void {
  requestedAt = null
}
