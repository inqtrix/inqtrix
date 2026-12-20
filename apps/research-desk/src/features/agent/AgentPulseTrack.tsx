import { motion, useReducedMotion } from 'motion/react'
import { cn } from '@/lib/utils'
import { appMotion } from '@/motion/transitions'
import {
  isActiveAgentRun,
  personWaitStatus,
  type AgentRunRecord,
} from './model'
import { phaseRows, workflowPhases } from './presentation/phaseChecklist'

/**
 * The Agent Desk signature progress element ("Agenten-Puls"): a compact
 * metro line whose stations are the phases of the run's workflow, as its
 * phase list shows them (`presentation/phaseChecklist.tsx`), which names
 * them. Done phases are filled brand dots, a running one carries the
 * expanding halo pulse (`inqtrix-active-node-*` — the agent's exclusive
 * motion), the connector into it drifts a light packet while working
 * (`inqtrix-agent-flow`); several phases may run at once. A PARKED run
 * (waiting for approval/input) switches a running node to a calm warning
 * breathe — ambient -> attention without a blink. One row, ~16px tall;
 * nothing for a workflow that declares no phases.
 */
export function AgentPulseTrack({
  className,
  compact = false,
  run,
}: {
  className?: string
  /** Micro variant for rail rows: dots only, tighter gaps. */
  compact?: boolean
  run: Pick<AgentRunRecord, 'mode' | 'phases' | 'status' | 'children'>
}) {
  const reduceMotion = Boolean(useReducedMotion())
  const isGate = personWaitStatus(run) !== undefined
  const isWorking = isActiveAgentRun(run.status) && !isGate
  const rows = phaseRows(workflowPhases(run.mode), run.phases, run.status)
  if (rows.length === 0) return null

  return (
    <div aria-hidden="true" className={cn('min-w-0', className)}>
      <div
        className={cn(
          'flex items-center',
          compact ? 'gap-0.5' : 'gap-1',
        )}
      >
        {rows.map((row, index) => {
          const running = row.tense === 'running'
          return (
            <StationNode
              connectorFlowing={index > 0 && running && isWorking && !reduceMotion}
              connectorDone={index > 0 && rows[index - 1].tense === 'done'}
              done={row.tense === 'done'}
              first={index === 0}
              gate={running && isGate}
              key={row.phaseId}
              active={running && (isWorking || isGate)}
              pulse={running && isWorking && !reduceMotion}
              stopped={row.tense === 'stopped' || row.tense === 'failed'}
              compact={compact}
            />
          )
        })}
      </div>
    </div>
  )
}

function StationNode({
  active,
  compact,
  connectorDone,
  connectorFlowing,
  done,
  first,
  gate,
  pulse,
  stopped,
}: {
  active: boolean
  compact: boolean
  connectorDone: boolean
  connectorFlowing: boolean
  done: boolean
  first: boolean
  gate: boolean
  pulse: boolean
  stopped: boolean
}) {
  return (
    <>
      {!first && (
        <span
          className={cn(
            'h-0.5 min-w-2 flex-1 rounded-full',
            connectorFlowing
              ? 'inqtrix-agent-flow'
              : connectorDone
                ? 'bg-brand/45'
                : 'bg-muted',
          )}
        />
      )}
      <span className="relative flex size-3 shrink-0 items-center justify-center">
        {pulse && !gate && (
          <>
            <span className="inqtrix-active-node-ring absolute inset-0 rounded-full border border-brand/50" />
            <span className="inqtrix-active-node-ring-delayed absolute inset-0 rounded-full border border-brand/35" />
          </>
        )}
        <span
          className={cn(
            'rounded-full',
            compact ? 'size-1.5' : 'size-2',
            done
              ? 'bg-brand'
              : active
                ? gate
                  ? 'inqtrix-running-dot bg-warning'
                  : 'bg-brand'
                : stopped
                  ? 'bg-destructive/70'
                  : 'bg-muted-foreground/30',
          )}
        />
      </span>
    </>
  )
}

/**
 * The live activity readout under the pulse track replaces the old label
 * immediately, then settles the new one. Prefers the
 * explicit activity event, falls back to a phase/task summary the caller
 * derives. Companion piece of the pulse track — same recurring gestalt.
 */
export function AgentActivityLine({
  className,
  announce = true,
  gate = false,
  text,
}: {
  className?: string
  /** The transcript announces changes. A second visible view stays quiet. */
  announce?: boolean
  /** Waiting state: warning tone instead of brand. */
  gate?: boolean
  text: string
}) {
  const reduceMotion = Boolean(useReducedMotion())
  return (
    <div
      aria-atomic={announce || undefined}
      className={cn(
        'flex min-w-0 items-center gap-1.5 t-list',
        gate ? 'text-warning' : 'text-muted-foreground',
        className,
      )}
      role={announce ? 'status' : undefined}
    >
      <span
        aria-hidden="true"
        className={cn(
          'size-1.5 shrink-0 rounded-full',
          gate ? 'bg-warning' : 'bg-brand',
          !reduceMotion && 'inqtrix-running-dot',
        )}
      />
      <motion.span
        animate={{ opacity: 1 }}
        className="break-words"
        initial={reduceMotion ? false : { opacity: 0.6 }}
        key={text}
        transition={appMotion.list}
      >
        {text}
      </motion.span>
    </div>
  )
}
