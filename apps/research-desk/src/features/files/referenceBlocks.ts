/**
 * Wire shape for an attached reference document (file or file group) sent to the
 * backend editor endpoints. Context templates label their own context blocks
 * with matching `[N]` markers (`renderAttachmentContextBlocks`); the editor path
 * sends these DTOs as `attachments` and the backend renders the delimiter-wrapped
 * `<reference_documents>` block (see `server/reference_documents.py`).
 */
export type ReferenceDoc = {
  content: string
  label: string
  pageCount?: number | null
  sizeBytes?: number
}
