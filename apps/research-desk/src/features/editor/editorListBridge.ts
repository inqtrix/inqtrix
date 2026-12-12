import { createContext, useContext, useEffect, useLayoutEffect, type MutableRefObject } from 'react'
import type { Editor } from '@tiptap/react'

import type { EditorDocumentRecord } from '@/features/project/types'

import { usePublishedEditorOutline, type EditorOutlineChannel } from './editorOutline'

/**
 * What only the open Editor knows about the document list the shell draws in
 * the sidebar: which document an AI step is working on, how to show a
 * document's details (some need the Editor's own dialog), and the outline of
 * the document whose text it shows. The Editor hands them over while it is
 * open; on a page the list shows none of them.
 */
export type EditorListBridge = {
  /** The open Editor's way to show a document's details; null while closed. */
  detailsRef: MutableRefObject<((document: EditorDocumentRecord) => void) | null>
  /** Where the open Editor publishes the outline of its document. */
  outline: EditorOutlineChannel
  setOpen: (open: boolean) => void
  setRunningDocumentId: (documentId: string | null) => void
}

export const EditorListBridgeContext = createContext<EditorListBridge | null>(null)

/** Hands the shell's document list what only the open Editor knows. */
export function useEditorListBridge({
  details,
  outlineOf,
  runningDocumentId,
}: {
  details: (document: EditorDocumentRecord) => void
  /** The editor whose text is on the page; null while none is, as in the
   * Markdown source, where the list shows no outline. */
  outlineOf: Editor | null
  runningDocumentId: string | null
}): void {
  const bridge = useContext(EditorListBridgeContext)
  // The handler follows the Editor's state; the list reads it when used, so
  // a new handler re-renders nothing.
  useLayoutEffect(() => {
    if (!bridge) return undefined
    bridge.detailsRef.current = details
    return undefined
  }, [bridge, details])
  useEffect(() => {
    if (!bridge) return undefined
    bridge.setOpen(true)
    return () => {
      bridge.setOpen(false)
      bridge.detailsRef.current = null
    }
  }, [bridge])
  useEffect(() => {
    if (!bridge) return undefined
    bridge.setRunningDocumentId(runningDocumentId)
    return () => bridge.setRunningDocumentId(null)
  }, [bridge, runningDocumentId])
  usePublishedEditorOutline(bridge?.outline ?? null, outlineOf)
}
