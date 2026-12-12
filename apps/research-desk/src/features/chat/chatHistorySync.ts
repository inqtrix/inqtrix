/**
 * Pure conversion + diff helpers between the local ProjectState chat
 * records and the server wire shape (project-persistence tier).
 *
 * The boundary the API client (inqtrixClient.ts) does NOT cross: the
 * client speaks the verbatim server shape (snake_case, unix-seconds float
 * timestamps); this module maps that to/from the ISO-timestamped
 * ChatThreadRecord / ChatMessageRecord / ChatThreadGroupRecord the reducer
 * uses, exactly as fromRunSummary maps the run wire shape. Group
 * membership lives in ProjectState.chatThreadGroupMemberships (a
 * thread->group map), NOT on the thread record, so the converters carry
 * the group id alongside the record.
 *
 * The functions here are pure (no I/O, no React) so the conversion is
 * unit-testable; the project import (useProjectServerImport) sends the chats
 * of a project file with them.
 */

import {
  appendChatMessages,
  saveChatThread,
  saveChatThreadGroup,
  type ClientOptions,
} from '@/api/inqtrixClient'
import type {
  ChatMessageRecord,
  ChatThreadGroupRecord,
  ChatThreadRecord,
} from '@/features/project/types'
import { unixSecondsFromIso } from '@/lib/time'
import { titleWire } from '@/features/sessionTitle/model'

/** A thread record + its group membership -> the server PUT body. */
export function serverThreadPayload(
  record: ChatThreadRecord,
  groupId: string | null,
): {
  created_at: number
  group_id: string | null
  preview: string
  source: string
  title: string
  title_revision?: number
  title_source?: import('@/features/sessionTitle/model').TitleSource
  updated_at: number
  model_selection: string
} {
  return {
    created_at: unixSecondsFromIso(record.createdAt),
    group_id: groupId,
    preview: record.preview,
    source: record.source,
    ...titleWire(record),
    updated_at: unixSecondsFromIso(record.updatedAt),
    // Whole-row PUT: the field must ride every save or the server resets
    // the stored pick to '' on the next unrelated title/preview save.
    model_selection: record.modelSelection
      ? JSON.stringify(record.modelSelection)
      : '',
  }
}

/** A message record -> the server append body, packing the optional
 * fields back into ``metadata`` verbatim (round-trip fidelity). */
export function serverMessagePayload(message: ChatMessageRecord): {
  content_markdown: string
  created_at: number
  id: string
  metadata: Record<string, unknown>
  role: string
} {
  const metadata: Record<string, unknown> = {}
  if (message.attachments) metadata.attachments = message.attachments
  if (message.chainTrace) metadata.chainTrace = message.chainTrace
  if (message.modelResolution) metadata.modelResolution = message.modelResolution
  if (message.requestContext) metadata.requestContext = message.requestContext
  return {
    content_markdown: message.contentMarkdown,
    created_at: unixSecondsFromIso(message.createdAt),
    id: message.id,
    metadata,
    role: message.role,
  }
}

/** A group record -> the server PUT body. */
export function serverGroupPayload(group: ChatThreadGroupRecord): {
  created_at: number
  title: string
  updated_at: number
} {
  return {
    created_at: unixSecondsFromIso(group.createdAt),
    title: group.title,
    updated_at: unixSecondsFromIso(group.updatedAt),
  }
}

/** Push ALL of a local project's chat entities to the server (the one-time
 * import). Groups first, then threads (each with its messages). Idempotent
 * server upserts make a re-run safe; the per-entity sync hooks then hydrate
 * the pushed data and quiesce. */
export async function pushAllChatEntities(
  args: {
    threads: Record<string, ChatThreadRecord>
    groups: Record<string, ChatThreadGroupRecord>
    memberships: Record<string, string | null>
  },
  options: ClientOptions,
): Promise<void> {
  for (const group of Object.values(args.groups)) {
    await saveChatThreadGroup(group.id, serverGroupPayload(group), options)
  }
  for (const thread of Object.values(args.threads)) {
    await saveChatThread(
      thread.id,
      serverThreadPayload(thread, args.memberships[thread.id] ?? null),
      options,
    )
    if (thread.messages.length > 0) {
      await appendChatMessages(
        thread.id,
        thread.messages.map(serverMessagePayload),
        options,
      )
    }
  }
}
