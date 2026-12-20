import type { CSSProperties } from 'react'

import { DropdownMenuItem } from '@/components/ui/dropdown-menu'
import { useLocale } from '@/i18n/LocaleProvider'
import { reasoningLevelOptions } from '@/lib/modelCard'

type ReasoningEffortControlProps = {
  /** The model's accepted effort tokens (`ModelCard.reasoning_levels`). */
  levels: string[]
  selectedEffort: string | null
  onEffortChange: (effort: string | null) => void
  /** Eyebrow label (e.g. "Reasoning"). */
  label: string
}

/**
 * The model card orders the available levels. Position zero restores
 * automatic selection, distinct from an explicit no-reasoning level.
 */
export function ReasoningEffortControl({
  levels,
  selectedEffort,
  onEffortChange,
  label,
}: ReasoningEffortControlProps) {
  const { t } = useLocale()
  const options = reasoningLevelOptions(levels, t.agent.timeline.effortLevels)
  if (!options.length) return null
  const index = options.findIndex((option) => option.token === selectedEffort)
  const value = options[index]?.label ?? t.agent.composer.modelAuto
  const position = index + 1

  return (
    <div className="space-y-1 border-t border-border px-3 py-2">
      <div className="flex items-center justify-between t-meta">
        <span>{label}</span>
        <span className="font-medium">{value}</span>
      </div>
      <div className="effort-range">
        <div
          aria-hidden
          className="effort-scale"
          style={{ '--progress': `${position / options.length * 100}%` } as CSSProperties}
        >
          {[null, ...options].map((option, stop) => (
            <span
              className={stop <= position ? 'text-brand' : 'text-muted-foreground'}
              data-effort-tick
              key={option?.token ?? 'auto'}
            />
          ))}
        </div>
        <DropdownMenuItem asChild className="p-0 focus:bg-transparent" onSelect={(event) => event.preventDefault()}>
          <input
            aria-label={label}
            aria-valuetext={value}
            className="block h-control-sm w-full cursor-pointer appearance-none bg-transparent inqtrix-focus"
            max={options.length}
            min={0}
            onChange={(event) => onEffortChange(options[event.currentTarget.valueAsNumber - 1]?.token ?? null)}
            onKeyDownCapture={(event) => {
              if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) event.stopPropagation()
            }}
            role="slider"
            step={1}
            type="range"
            value={position}
          />
        </DropdownMenuItem>
      </div>
      <div aria-hidden className="flex justify-between t-meta-sm text-muted-foreground">
        <span>{t.agent.composer.modelAuto}</span>
        <span>{options.at(-1)?.label}</span>
      </div>
    </div>
  )
}
