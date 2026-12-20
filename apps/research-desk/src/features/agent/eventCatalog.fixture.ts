/**
 * The run event catalog the server publishes (`/v1/capabilities` ->
 * `events`), and its workflows with their phases (`algorithms`), read from
 * the snapshot its tests hold equal to it
 * (`tests/fixtures/registry_manifest.json`): what a test or the demo may send
 * as a server would.
 */
import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import type { AlgorithmManifestEntry, RunEventCatalogEntry } from '@/features/researchRuns'

const SNAPSHOT = fileURLToPath(
  new URL('../../../../../tests/fixtures/registry_manifest.json', import.meta.url),
)

const PUBLISHED = JSON.parse(readFileSync(SNAPSHOT, 'utf-8')) as {
  algorithms: AlgorithmManifestEntry[]
  events: RunEventCatalogEntry[]
}

export const PUBLISHED_EVENT_CATALOG: readonly RunEventCatalogEntry[] = PUBLISHED.events

/** Every first-party workflow with the phases its runs go through. */
export const PUBLISHED_WORKFLOWS: readonly AlgorithmManifestEntry[] = PUBLISHED.algorithms

/** What every parent row of a child's event says of itself: the child, its
 * place in the tree, its status, the event it is about and when. */
const CHILD_ROW_OWN_KEYS = [
  'task_id', 'child_run_id', 'path', 'depth', 'parent_invocation_id',
  'run_status', 'event_type', 'attempt', 'updated_at',
]

/** The keys of the parent's row of a child's event of *eventType*: the row's
 * own, and the fields the catalog lets that type cross, by their place in
 * the row (`snapshot.current_node` is the row's `snapshot`, `metrics.x=y` its
 * `metrics`). None for a type that does not cross: no row has it. */
export function childRowKeys(eventType: string): ReadonlySet<string> {
  const entry = PUBLISHED_EVENT_CATALOG.find((item) => item.type === eventType)
  if (!entry?.child_visible) return new Set()
  const crossing = entry.projected_fields.map((field) => field.split('=')[0].split('.')[0])
  return new Set([...CHILD_ROW_OWN_KEYS, ...crossing])
}
