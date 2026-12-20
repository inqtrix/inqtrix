/**
 * How the interface shows every tool and operation: the register of descriptors.
 *
 * The server publishes one entry per operation of its catalog and per tool the
 * kernel still writes itself (`/v1/capabilities` -> `agent.tools`; the snapshot
 * `tests/fixtures/registry_manifest.json`). A row's wording, glyph and group, an
 * approval card's title, hint and extra facts, an approval row of the run
 * overview and the tools a skill may name come from that entry, found by the name
 * an event or an approval carries: a tool's name or an operation's id. The
 * interface never switches on such a name itself (`architecture/noBackendNames.test.ts`).
 *
 * A name nobody describes stays visible as it is, with one console warning, so an
 * unmapped tool never hides behind a guess. The kernel's own rows and the rows of
 * stored runs that no server publishes any more are described here
 * (`KERNEL_ROWS`); each goes when its producer becomes an operation.
 */
import { useSyncExternalStore } from 'react'

import type { AgentToolManifestEntry } from '@/features/researchRuns'
import type { TranslationDictionary } from '@/i18n/translations'

import { MODEL_TURN_SCOPE_ID } from '../progress'

/** The glyphs the interface draws: the server's `IconKey`, a closed set. */
export const ICON_KEYS = ['web', 'knowledge', 'document', 'canvas', 'generic'] as const
export type IconKey = (typeof ICON_KEYS)[number]

/** The group of evidence reads, whose consecutive rows fold into one. */
export const EVIDENCE_GROUP = 'evidence'

/** The approval card of a call that starts several child runs: one item per child. */
export const FANOUT_RENDERER = 'gate.fanout'

/** A stored run's delegation to the retired mission engine: its row keeps one
 * line of how the mission ended. */
export const STORED_MISSION_RENDERER = 'stored.mission'

/** The argument condition a web search's approval card shows and its edit offers. */
export const ANSWER_FORM_CONTEXT = 'answer_form'

/** The argument condition a web research's approval card shows. */
export const RECENCY_CONTEXT = 'recency'

export type OperationDescriptor = {
  /** The operation's id; null for a row the kernel writes itself. */
  id: string | null
  /** The tool the model calls it by; null for an operation only the host calls. */
  tool: string | null
  /** The translation key of its name. */
  labelKey: string
  /** The wording while its row runs, where it differs (kernel rows only). */
  activeLabelKey?: string
  /** The wording of a row that failed before it read anything (kernel rows only). */
  failedLabelKey?: string
  /** The wording of a row that failed after reading part of its work (kernel rows only). */
  partialLabelKey?: string
  /** The scope of the run's own progress that says whether its row runs (kernel rows only): the
   * row's own status no longer does. */
  progressScope?: string
  /** The stages its progress declares, by stage id: the translation key of each stage's words. */
  progressStages: Readonly<Record<string, string>>
  /** What its progress counts, where it declares that. */
  progressUnit?: string
  iconKey: IconKey
  /** The group whose consecutive rows fold into one; '' for none. */
  groupKey: string
  gateTitleKey: string
  gateHintKey: string
  /** The approval row of the run overview; '' names the tool by its label. */
  approvalRow: string
  rendererId: string
  /** The timeline shows no row for it. */
  hidden: boolean
  /** The facts its approval card shows beside the request. */
  gateContext: readonly string[]
  /** A skill's tool list may name it. */
  skillRestrictable: boolean
  /** Every call asks, in every mode; a grant for the run is refused. */
  alwaysGated: boolean
  /** This server built its plugin. */
  available: boolean
}

type KernelRow = Pick<OperationDescriptor, 'labelKey'> & Partial<OperationDescriptor>

/** Rows no catalog entry describes: the kernel's own, and those of stored runs. */
const KERNEL_ROWS: Record<string, KernelRow> = {
  // The planner's own tool: its list renders as the run's checklist.
  write_todos: { labelKey: '', hidden: true },
  // The row of the run's model turn while it runs: one word. Whether a turn
  // runs, at which stage and how alive, says the run's progress of its
  // model turn; no stored row marks a turn.
  'agent.model.turn': {
    labelKey: 'agent.activityOperations.modelTurnSummary',
    progressScope: MODEL_TURN_SCOPE_ID,
    progressStages: {
      thinking: 'agent.activity.thinking',
      compacting: 'agent.activity.compacting',
      // From the first part of a call that writes a document; the frame names no tool.
      writing_document: 'agent.activity.writingDocument',
    },
  },
  // One row per document an analysis reads, counted against its planned windows.
  document_analysis: {
    labelKey: 'agent.activityOperations.documentAnalysisSummary',
    activeLabelKey: 'agent.activityOperations.documentAnalysis',
    failedLabelKey: 'agent.activityOperations.documentAnalysisFailed',
    partialLabelKey: 'agent.activityOperations.documentAnalysisPartial',
    iconKey: 'document',
  },
  // The delegation row of the Deep review, a bounded role child.
  review_role: { labelKey: 'agent.tools.reviewRole' },
  // Stored runs: names no server publishes any more.
  run_deep_mission: { labelKey: 'agent.tools.deepMission', rendererId: STORED_MISSION_RENDERER },
  section_role: { labelKey: 'agent.tools.sectionRole' },
  evidence_read: { labelKey: 'agent.tools.readEvidence', groupKey: EVIDENCE_GROUP },
  knowledge_search: { labelKey: 'agent.tools.knowledgeSearch', iconKey: 'knowledge' },
  knowledge_collections: {
    labelKey: 'agent.activityOperations.knowledgeCollectionsSummary',
    iconKey: 'knowledge',
  },
  'knowledge.collections': {
    labelKey: 'agent.activityOperations.knowledgeCollectionsSummary',
    iconKey: 'knowledge',
  },
  discovery_summary: {
    labelKey: 'agent.activityOperations.discoverySummaryNoun',
    activeLabelKey: 'agent.activityOperations.discoverySummary',
  },
}

/** The names the kernel and stored runs describe without a manifest. */
export const KERNEL_ROW_NAMES: readonly string[] = Object.keys(KERNEL_ROWS)

const PLAIN: Omit<OperationDescriptor, 'id' | 'tool' | 'labelKey'> = {
  progressStages: {},
  iconKey: 'generic',
  groupKey: '',
  gateTitleKey: '',
  gateHintKey: '',
  approvalRow: '',
  rendererId: 'tool.generic',
  hidden: false,
  gateContext: [],
  skillRestrictable: false,
  alwaysGated: false,
  available: true,
}

let registered: readonly AgentToolManifestEntry[] | null | undefined
let published: readonly OperationDescriptor[] = []
let byName = new Map<string, OperationDescriptor>()
const listeners = new Set<() => void>()
const warned = new Set<string>()

function iconKey(value: string, name: string): IconKey {
  if ((ICON_KEYS as readonly string[]).includes(value)) return value as IconKey
  console.warn(`Operation ${name}: icon key ${JSON.stringify(value)} is not drawn; it shows the generic glyph.`)
  return 'generic'
}

function descriptorOf(entry: AgentToolManifestEntry): OperationDescriptor & { id: string } {
  const name = entry.tool ?? entry.id
  return {
    id: entry.id,
    tool: entry.tool,
    labelKey: entry.label_key,
    progressStages: Object.fromEntries(
      (entry.progress?.stages ?? []).map((stage) => [stage.stage_id, stage.label_key]),
    ),
    ...(entry.progress?.unit ? { progressUnit: entry.progress.unit } : {}),
    iconKey: iconKey(entry.icon_key, name),
    groupKey: entry.group_key,
    gateTitleKey: entry.gate_title_key,
    gateHintKey: entry.gate_hint_key,
    approvalRow: entry.approval_row,
    rendererId: entry.renderer_id,
    hidden: entry.timeline === 'hidden',
    // A list of names, whatever a server of another version sends: a card must still open.
    gateContext: Array.isArray(entry.gate_context)
      ? entry.gate_context.filter((item): item is string => typeof item === 'string')
      : [],
    skillRestrictable: entry.skill_restrictable,
    alwaysGated: entry.always_gated,
    available: entry.available !== false,
  }
}

/** Replace the register with what the server (or the demo) publishes. The
 * desk registers them as the capabilities arrive, before a run's events
 * apply; the event reducer reads which rows to hide from here. */
export function registerOperationDescriptors(
  entries: readonly AgentToolManifestEntry[] | null | undefined,
): void {
  if (entries === registered) return
  registered = entries
  const next = (entries ?? []).map(descriptorOf)
  const names = new Map<string, OperationDescriptor>()
  for (const descriptor of next) {
    names.set(descriptor.id, descriptor)
    if (descriptor.tool) names.set(descriptor.tool, descriptor)
  }
  published = next
  byName = names
  for (const listener of listeners) listener()
}

/** Every descriptor the server published, in its order. */
export function publishedDescriptors(): readonly OperationDescriptor[] {
  return published
}

/** The descriptor of a tool's name or an operation's id; undefined for a name nobody describes. */
export function describeOperation(name: string | null | undefined): OperationDescriptor | undefined {
  if (!name) return undefined
  const found = byName.get(name)
  if (found) return found
  // Own rows only: a tool named `constructor` must not read a member of every object.
  const kernel = Object.hasOwn(KERNEL_ROWS, name) ? KERNEL_ROWS[name] : undefined
  return kernel ? { id: null, tool: null, ...PLAIN, ...kernel } : undefined
}

/** The descriptor of the kernel row whose live state a scope of the run's own progress carries,
 * such as the model turn; undefined for a scope no row names. */
export function describeProgressScope(scopeId: string): OperationDescriptor | undefined {
  const name = KERNEL_ROW_NAMES.find((row) => KERNEL_ROWS[row].progressScope === scopeId)
  return name ? describeOperation(name) : undefined
}

/** Re-render a component when the register changes (the capabilities arrive). */
export function useOperationDescriptors(): readonly OperationDescriptor[] {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    () => published,
    () => published,
  )
}

/** The text at a translation key; undefined without a key and where the dictionary has none. */
export function translationAt(t: TranslationDictionary, key: string | null | undefined): string | undefined {
  if (!key) return undefined
  let node: unknown = t
  for (const part of key.split('.')) {
    if (typeof node !== 'object' || node === null) return undefined
    node = (node as Record<string, unknown>)[part]
  }
  return typeof node === 'string' && node ? node : undefined
}

/** A tool's or an operation's name in the reader's words; the name itself where nobody describes it. */
export function operationName(name: string, t: TranslationDictionary): string {
  const descriptor = describeOperation(name)
  const label = descriptor ? translationAt(t, descriptor.labelKey) : undefined
  if (label) return label
  if (name && !warned.has(name)) {
    warned.add(name)
    console.warn(`Operation ${name}: no published label; the row shows its name.`)
  }
  return name
}

/** Whether the timeline shows no row for this name. */
export function isHiddenOperation(name: string | null | undefined): boolean {
  return describeOperation(name)?.hidden === true
}

/** The glyph beside a row of this name. */
export function operationIcon(name: string | null | undefined): IconKey {
  return describeOperation(name)?.iconKey ?? 'generic'
}

/** The tools a skill's tool list may name, in the order the server published them. */
export function skillToolOptions(
  descriptors: readonly OperationDescriptor[],
): Array<OperationDescriptor & { tool: string }> {
  return descriptors.filter(
    (descriptor): descriptor is OperationDescriptor & { tool: string } =>
      descriptor.tool !== null && descriptor.skillRestrictable,
  )
}
