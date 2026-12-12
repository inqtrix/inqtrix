import { Binoculars, Database, FileText, Layers, MessageSquareText, type LucideIcon } from '@/components/icons'
import { agentSessionHistoryTimeIso, type AgentRunRecord, type AgentSessionRecord } from '@/features/agent/model'
import { researchExtent } from '@/features/deepResearch'
import { isConversation, type ResearchEntry } from '@/features/deepResearch/researchLibrary'
import { indexBackedCollectionIds, railVisibleServerCollections, typeMeta } from '@/features/fileLibrary/helpers'
import type {
  EditorDocumentRecord,
  EditorFolderRecord,
  FileAssetRecord,
  FileLibrarySectionRecord,
  VectorIndexRecord,
} from '@/features/project/types'
import { templateKind, type TemplateItem } from '@/features/promptLibrary/templates'
import type { KnowledgeCollectionInfo } from '@/features/researchRuns/types'
import type { TranslationDictionary } from '@/i18n/translations'
import { formatWhen } from '@/lib/time'

import type { SearchItem } from './searchModel'

// What each group of the search finds and what its rows say. Only what the
// app holds for every thing without opening it: names, the questions of
// sessions and researches, and of a template the name one calls it by and
// its text. The text of answers, reports and documents comes from the server
// only once the thing is opened, so a search over it would find different
// things depending on what was opened before.

/** A time as the ordering of the search reads it; an unreadable one counts as oldest. */
function timeOf(iso: string): number {
  const ms = Date.parse(iso)
  return Number.isNaN(ms) ? 0 : ms
}

/** The conversations of the Agent Desk, as its sidebar lists them: by their
 * title and the questions of their turns, with when they were last spoken in. */
export function sessionItems({
  locale,
  now,
  onOpen,
  order,
  runs,
  sessions,
}: {
  locale: string
  now: number
  onOpen: (sessionId: string) => void
  order: readonly string[]
  runs: Readonly<Record<string, AgentRunRecord>>
  sessions: Readonly<Record<string, AgentSessionRecord>>
}): SearchItem[] {
  return order.flatMap((id) => {
    const session = sessions[id]
    if (!session || !isConversation(session) || session.deletion) return []
    const when = agentSessionHistoryTimeIso(session, runs)
    const questions = session.runIds
      .map((runId) => runs[runId]?.question.trim() ?? '')
      .filter(Boolean)
    return [{
      details: questions,
      hint: formatWhen(when, locale, now),
      icon: MessageSquareText,
      id: session.id,
      recency: timeOf(when),
      run: () => onOpen(session.id),
      title: session.title,
    }]
  })
}

/** The researches the place "Deep Research" lists, by their title and
 * question; one that runs says so instead of when it was asked. Beside when,
 * a row says how long and how deep, as the card does, so that two researches
 * of the same question stand apart. */
export function researchItems({
  entries,
  locale,
  now,
  onOpen,
  running,
  t,
}: {
  entries: readonly ResearchEntry[]
  locale: string
  now: number
  onOpen: (researchId: string) => void
  running: string
  t: TranslationDictionary
}): SearchItem[] {
  return entries.map((entry) => ({
    details: entry.question && entry.question !== entry.title ? [entry.question] : [],
    hint: entry.end === 'running' && !entry.pending
      ? running
      : [formatWhen(entry.createdAt, locale, now), ...researchExtent(entry, t)].join(' · '),
    hintWhole: true,
    icon: Binoculars,
    id: entry.id,
    recency: timeOf(entry.createdAt),
    run: () => onOpen(entry.id),
    title: entry.title,
  }))
}

/** The files of the resources, by their name, with the collection they are
 * in and the icon of their kind, as the list of files shows them. A file on
 * its way out is not offered. */
export function fileItems({
  assets,
  onOpen,
  sections,
}: {
  assets: readonly FileAssetRecord[]
  onOpen: (fileId: string) => void
  sections: Readonly<Record<string, FileLibrarySectionRecord>>
}): SearchItem[] {
  return assets.flatMap((asset) => (asset.lifecycleStatus === 'deleting' ? [] : [{
    hint: sections[asset.sectionId]?.title || undefined,
    icon: typeMeta(asset).Icon,
    id: asset.id,
    recency: timeOf(asset.updatedAt),
    run: () => onOpen(asset.id),
    title: asset.fileName,
  }]))
}

/** The indexes of the knowledge, by their name, with how many files they hold. */
export function indexItems({
  files,
  indexes,
  onOpen,
}: {
  /** How many files an index holds, in words. */
  files: (count: number) => string
  indexes: readonly VectorIndexRecord[]
  onOpen: (indexId: string) => void
}): SearchItem[] {
  return indexes.map((index) => ({
    hint: files(index.members.length),
    icon: Layers,
    id: index.id,
    recency: timeOf(index.updatedAt),
    run: () => onOpen(index.id),
    title: index.title,
  }))
}

/** The collections of the server the knowledge shows as cards beside the
 * indexes (shared with the person, or made outside an index), by their name,
 * with how many documents they hold, as their card says. A collection that is
 * the storage of an index is that index, and is not offered a second time. */
export function collectionItems({
  collections,
  documents,
  indexes,
  onOpen,
}: {
  collections: readonly KnowledgeCollectionInfo[]
  /** How many documents a collection holds, in words. */
  documents: (count: number) => string
  indexes: readonly Pick<VectorIndexRecord, 'serverCollectionId'>[]
  onOpen: (collectionId: string) => void
}): SearchItem[] {
  return railVisibleServerCollections(collections, indexBackedCollectionIds(indexes)).map((collection) => ({
    hint: documents(collection.document_count),
    icon: Database,
    id: collection.id,
    // The server counts in seconds.
    recency: collection.created_at * 1000,
    run: () => onOpen(collection.id),
    title: collection.name,
  }))
}

/** The templates, as their gallery lists them: found by their name, by the
 * name one calls them by and by the whole text their card begins (a rule's
 * text, a skill's description). */
export function templateSearchItems({
  items,
  onOpen,
}: {
  items: readonly TemplateItem[]
  onOpen: (key: string) => void
}): SearchItem[] {
  return items.map((item) => ({
    details: item.text ? [item.text] : [],
    hint: item.callName,
    icon: templateKind(item.kind).icon,
    id: item.key,
    keywords: [item.callName],
    recency: item.updatedAt,
    run: () => onOpen(item.key),
    title: item.title,
  }))
}

/** The sections of the settings and, for the one who administers, of the
 * administration, by their names and by the name of the group the window
 * lists them under („Konto“ finds „Sicherheit“); at the end of the row the
 * window they stand in. They keep the order of their windows. */
export function settingsItems({
  sections,
}: {
  sections: ReadonlyArray<{ group?: string; icon: LucideIcon; id: string; label: string; open: () => void; window: string }>
}): SearchItem[] {
  return sections.map((section) => ({
    // The window takes the focus itself.
    focus: 'own' as const,
    hint: section.window,
    icon: section.icon,
    id: section.id,
    keywords: section.group ? [section.group] : undefined,
    recency: 0,
    run: section.open,
    title: section.label,
  }))
}

/** The documents of the Editor, by their title, with the folder they are in. */
export function documentItems({
  documents,
  folders,
  onOpen,
}: {
  documents: readonly EditorDocumentRecord[]
  folders: Readonly<Record<string, EditorFolderRecord>>
  onOpen: (documentId: string) => void
}): SearchItem[] {
  return documents.map((document) => ({
    hint: document.folderId ? folders[document.folderId]?.title : undefined,
    icon: FileText,
    id: document.id,
    recency: timeOf(document.updatedAt),
    run: () => onOpen(document.id),
    title: document.title,
  }))
}
