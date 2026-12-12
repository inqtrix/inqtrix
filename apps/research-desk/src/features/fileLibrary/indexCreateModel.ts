import type { EmbedModelId, FileAssetRecord } from '@/features/project/types'
import { chunkEstimate } from './helpers'
import { indexSources } from './resourcesModel'

/** The steps in which an index is created, in their order. */
export const CREATE_STEPS = ['content', 'method', 'review'] as const
export type CreateStep = (typeof CREATE_STEPS)[number]

/** What a person has said about the index they create, so far. */
export type IndexDraft = {
  fileIds: ReadonlySet<string>
  model: EmbedModelId | null
  name: string
}

/** What a step still lacks. */
export type DraftGap = 'files' | 'model' | 'name'

/**
 * What stands against going on from a step: a name and at least one file
 * for the content, a model for the method; the last step lacks whatever a
 * step before it lacks. `null` where nothing stands against it.
 */
export function stepGap(step: CreateStep, draft: IndexDraft): DraftGap | null {
  const content: DraftGap | null = draft.name.trim() === '' ? 'name' : draft.fileIds.size === 0 ? 'files' : null
  if (step === 'content') return content
  const method: DraftGap | null = draft.model === null ? 'model' : null
  if (step === 'method') return method
  return content ?? method
}

/** The step after one, and the step before it; `null` at an end. */
export function stepAfter(step: CreateStep): CreateStep | null {
  return CREATE_STEPS[CREATE_STEPS.indexOf(step) + 1] ?? null
}

export function stepBefore(step: CreateStep): CreateStep | null {
  return CREATE_STEPS[CREATE_STEPS.indexOf(step) - 1] ?? null
}

/**
 * What a draft comes to: its files in the order of the library (a file that
 * is chosen and no longer there does not count), the collections they lie
 * in, and the sections they come to as an estimate.
 */
export function draftSummary(
  draft: Pick<IndexDraft, 'fileIds'>,
  files: readonly FileAssetRecord[],
  collectionTitle: (sectionId: string) => string,
): { fileIds: string[]; sections: number; sources: string[] } {
  const chosen = files.filter((file) => draft.fileIds.has(file.id))
  return {
    fileIds: chosen.map((file) => file.id),
    sections: chosen.reduce((sum, file) => sum + chunkEstimate(file), 0),
    sources: indexSources(chosen, collectionTitle),
  }
}
