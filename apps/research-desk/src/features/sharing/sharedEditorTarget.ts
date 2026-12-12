import {
  getEditorDocument,
  type ClientOptions,
  type ServerEditorDocument,
} from '@/api/inqtrixClient'
import { documentRecordFromServer } from '@/features/editor/editorSync'
import type { EditorDocumentRecord } from '@/features/project/types'
import { translations } from '@/i18n/translations'

type EditorDocumentLoader = (
  documentId: string,
  options: ClientOptions,
) => Promise<ServerEditorDocument>

/** Resolve an inbox target from exact server detail, never metadata cache. */
export async function hydrateSharedEditorTarget(
  documentId: string,
  options: ClientOptions,
  locale: 'de' | 'en',
  loadDocument: EditorDocumentLoader = getEditorDocument,
): Promise<EditorDocumentRecord> {
  const serverDocument = await loadDocument(documentId, options)
  if (options.signal?.aborted) throw abortError()
  if (
    serverDocument.content_mode === 'collaboration'
    && typeof serverDocument.content_markdown !== 'string'
  ) {
    throw new Error(translations[locale].shareDialog.theSharedCollaborationDocument)
  }
  const document = documentRecordFromServer(serverDocument)
  if (document.id !== documentId || document.access?.mode !== 'shared') {
    throw new Error(translations[locale].shareDialog.theServerResponseDoes)
  }
  return document
}

function abortError(): Error {
  if (typeof DOMException === 'function') {
    return new DOMException('The shared editor target changed.', 'AbortError')
  }
  const error = new Error('The shared editor target changed.')
  error.name = 'AbortError'
  return error
}
