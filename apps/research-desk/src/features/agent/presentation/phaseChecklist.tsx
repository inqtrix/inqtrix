/**
 * The phase list of a run: the phases its workflow declares, each in one of
 * three tenses — to come, running, done.
 *
 * The phases come from the workflow's entry the server publishes
 * (`/v1/capabilities` -> `algorithms[].phases`; the snapshot
 * `tests/fixtures/registry_manifest.json`), where they stand from what the
 * run reported (`phase.changed` in its second version, the snapshot's
 * `phases`); a phase that runs counts from its newest progress frame, and
 * from its stored row again once it ended. Several phases may run at once.
 * An optional phase the run left out folds away: once a required phase
 * after it began, or once the run ended. A phase a stopped run was in reads
 * as stopped, never as failed: by the row that ended it `stopped`, or, where
 * none came, by the run's status.
 * The words are the translation keys the manifest names; no phase is named
 * by its id.
 */
import { Check, Circle, CirclePause, XCircle } from '@/components/icons'
import type { AlgorithmManifestEntry, RunPhaseEntry, WorkflowPhaseEntry } from '@/features/researchRuns'
import type { TranslationDictionary } from '@/i18n/translations'
import { useLocale } from '@/i18n/LocaleProvider'
import { cn } from '@/lib/utils'
import type { AgentPhaseEntry, AgentRunRecord } from '../model'
import { phaseProgress } from '../progress'
import { translationAt } from './operationDescriptors'

let registered: readonly AlgorithmManifestEntry[] | null | undefined
let byWorkflow = new Map<string, readonly WorkflowPhaseEntry[]>()

/** Replace the register with the workflows the server publishes. The desk
 * registers them as the capabilities arrive. */
export function registerWorkflowPhases(
  algorithms: readonly AlgorithmManifestEntry[] | null | undefined,
): void {
  if (algorithms === registered) return
  registered = algorithms
  byWorkflow = new Map((algorithms ?? []).map((entry) => [entry.id, entry.phases ?? []]))
}

/** The phases a workflow declares, in the order its list shows them; none for
 * a workflow the server does not publish. */
export function workflowPhases(workflowId: string | undefined): readonly WorkflowPhaseEntry[] {
  return (workflowId ? byWorkflow.get(workflowId) : undefined) ?? []
}

export type PhaseTense = 'upcoming' | 'running' | 'done' | 'stopped' | 'failed'

export type PhaseRow = {
  phaseId: string
  labelKey: string
  tense: PhaseTense
  count?: number
  total?: number
  /** The running phase opened last: the list's current step. */
  current: boolean
}

const ENDED: ReadonlySet<string> = new Set(['completed', 'failed', 'cancelled'])

/** The rows of a run's phase list: every declared phase in its tense, an
 * optional one the run left out folded away. A phase that runs counts from
 * the newest frame of it in *live*, the run's own progress; once it ended,
 * its stored row counts again. */
export function phaseRows(
  declared: readonly WorkflowPhaseEntry[],
  reported: readonly AgentPhaseEntry[] | undefined,
  runStatus: string,
  live?: Pick<AgentRunRecord, 'progress' | 'runId'>,
): PhaseRow[] {
  const ended = ENDED.has(runStatus)
  const byId = new Map((reported ?? []).map((entry) => [entry.phase_id, entry]))
  const rows = declared.flatMap((phase, index): PhaseRow[] => {
    const entry = byId.get(phase.phase_id)
    const state = entry?.state
    if (state === 'skipped' || (!state && phase.optional && leftOut(declared, index, byId, ended))) return []
    const tense = tenseOf(state, runStatus)
    const frame = tense === 'running' && live ? phaseProgress(live, phase.phase_id)?.frame : undefined
    const count = frame?.done ?? entry?.count
    const total = frame?.total ?? entry?.total
    return [{
      phaseId: phase.phase_id,
      labelKey: phase.label_key,
      tense,
      ...(typeof count === 'number' ? { count } : {}),
      ...(typeof total === 'number' ? { total } : {}),
      current: false,
    }]
  })
  const running = rows.filter((row) => row.tense === 'running')
  const opened = (row: PhaseRow) => byId.get(row.phaseId)?.openedSeq ?? -1
  const current = running.reduce<PhaseRow | undefined>(
    (latest, row) => (latest === undefined || opened(row) >= opened(latest) ? row : latest),
    undefined,
  )
  if (current) current.current = true
  return rows
}

/** Whether a run left an optional phase out: it ended, or a required phase
 * declared after it began. */
function leftOut(
  declared: readonly WorkflowPhaseEntry[],
  index: number,
  reported: ReadonlyMap<string, RunPhaseEntry>,
  ended: boolean,
): boolean {
  return ended || declared.slice(index + 1).some((later) => !later.optional && reported.has(later.phase_id))
}

function tenseOf(state: RunPhaseEntry['state'] | undefined, runStatus: string): PhaseTense {
  if (state === 'done') return 'done'
  if (state === 'failed') return 'failed'
  if (state === 'stopped') return 'stopped'
  if (state === 'active') {
    if (runStatus === 'completed') return 'done'
    return ENDED.has(runStatus) ? 'stopped' : 'running'
  }
  return 'upcoming'
}

/** The words of a running phase known by its id alone, as the frame of a
 * child names it: where every published workflow that declares the id words
 * it by one key. */
export function runningPhaseText(phaseId: string, t: TranslationDictionary): string | undefined {
  const keys = new Set([...byWorkflow.values()].flatMap((phases) => (
    phases.filter((phase) => phase.phase_id === phaseId).map((phase) => phase.label_key)
  )))
  const [key] = keys
  return keys.size === 1 && key ? translationAt(t, `${key}.running`) : undefined
}

/** The words of one row: its phase in its tense, a stopped or failed phase
 * named as it was to come with its state, a running count where known. */
export function phaseRowText(row: PhaseRow, t: TranslationDictionary): string | undefined {
  const tense = row.tense === 'stopped' || row.tense === 'failed' ? 'upcoming' : row.tense
  const name = translationAt(t, `${row.labelKey}.${tense}`)
  if (!name) return undefined
  if (row.tense === 'stopped' || row.tense === 'failed') return `${name} · ${t.agent.phaseList[row.tense]}`
  if (row.tense === 'running' && row.total !== undefined && row.total > 0) {
    const count = t.agent.activityOperations.progress
      .replace('{current}', String(row.count ?? 0))
      .replace('{total}', String(row.total))
    return `${name} · ${count}`
  }
  return name
}

/** The phase list of *run*, in the run's view; nothing for a workflow that
 * declares no phases. */
export function PhaseChecklist({
  className,
  run,
}: {
  className?: string
  run: Pick<AgentRunRecord, 'mode' | 'phases' | 'status'> & Partial<Pick<AgentRunRecord, 'progress' | 'runId'>>
}) {
  const { t } = useLocale()
  const live = run.runId !== undefined ? { progress: run.progress, runId: run.runId } : undefined
  const rows = phaseRows(workflowPhases(run.mode), run.phases, run.status, live)
    .map((row) => ({ row, text: phaseRowText(row, t) }))
    .filter((item): item is { row: PhaseRow; text: string } => Boolean(item.text))
  if (rows.length === 0) return null
  return (
    <ol aria-label={t.agent.phaseList.title} className={cn('space-y-0.5', className)}>
      {rows.map(({ row, text }) => (
        <li
          aria-current={row.current ? 'step' : undefined}
          className={cn(
            'flex items-start gap-1.5 t-meta',
            row.tense === 'running' ? 'text-foreground' : 'text-muted-foreground',
          )}
          key={row.phaseId}
        >
          <PhaseMark tense={row.tense} />
          <span className="min-w-0 break-words">{text}</span>
        </li>
      ))}
    </ol>
  )
}

function PhaseMark({ tense }: { tense: PhaseTense }) {
  const mark = 'mt-0.5 icon-xs shrink-0'
  if (tense === 'done') return <Check className={cn(mark, 'text-success')} />
  if (tense === 'running') return <Circle className={cn(mark, 'text-brand')} weight="fill" />
  if (tense === 'stopped') return <CirclePause className={mark} />
  if (tense === 'failed') return <XCircle className={cn(mark, 'text-destructive')} />
  return <Circle className={mark} />
}
