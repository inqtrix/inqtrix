import type { CSSProperties, KeyboardEvent } from 'react'

import type { LucideIcon } from '@/components/icons'
import { cn } from '@/lib/utils'

/** A field of the switch; `count` says how many things the choice holds. */
export type SegmentedOption<T extends string> = { count?: number; icon?: LucideIcon; label: string; value: T }

/**
 * A choice among two to five that names its fields in words: a light track
 * and a thumb that slides to the chosen field (segmented.css,
 * .inqtrix-segmented). The fields are as wide as the longest of them. Left
 * and right choose the neighbouring field.
 */
export function Segmented<T extends string>({
  className,
  disabled = false,
  label,
  labelledBy,
  onChange,
  options,
  value,
}: {
  className?: string
  /** While what it chooses is being changed, the switch takes no choice. */
  disabled?: boolean
  /** Names the choice; or `labelledBy`, the id of the element that does. */
  label?: string
  labelledBy?: string
  onChange: (value: T) => void
  options: ReadonlyArray<SegmentedOption<T>>
  value: T
}) {
  const chosen = Math.max(0, options.findIndex((option) => option.value === value))
  const style = { '--segment-count': options.length, '--segment-index': chosen } as CSSProperties

  const move = (event: KeyboardEvent<HTMLButtonElement>) => {
    const step = event.key === 'ArrowRight' || event.key === 'ArrowDown'
      ? 1
      : event.key === 'ArrowLeft' || event.key === 'ArrowUp' ? -1 : 0
    const next = options[chosen + step]
    if (step === 0 || !next) return
    event.preventDefault()
    onChange(next.value)
    const fields = event.currentTarget.parentElement?.querySelectorAll<HTMLElement>('[role="radio"]')
    fields?.[chosen + step]?.focus()
  }

  return (
    <div
      aria-label={label}
      aria-labelledby={labelledBy}
      className={cn('inqtrix-segmented', className)}
      data-segmented
      role="radiogroup"
      style={style}
    >
      {options.map((option, index) => {
        const Icon = option.icon
        return (
          <button
            aria-checked={index === chosen}
            className="inqtrix-segmented-item t-label"
            data-words
            disabled={disabled}
            key={option.value}
            onClick={() => onChange(option.value)}
            onKeyDown={move}
            role="radio"
            tabIndex={index === chosen ? 0 : -1}
            type="button"
          >
            {Icon ? <Icon aria-hidden className="icon-sm shrink-0" /> : null}
            <span className="truncate">{option.label}</span>
            {option.count === undefined ? null : <span className="inqtrix-segmented-count">{option.count}</span>}
          </button>
        )
      })}
    </div>
  )
}
