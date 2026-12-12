import { useRef } from 'react'

import { Search, X } from '@/components/icons'
import { cn } from '@/lib/utils'

type SearchFieldProps = {
  /** Among fields with a border the search is one of them: it carries their
   * border and ground. Without it the field is quiet, as in a toolbar, a
   * page's head or over a list. */
  bordered?: boolean
  className?: string
  clearLabel: string
  label: string
  onChange: (value: string) => void
  /** What clearing does; by default it empties the field. */
  onClear?: () => void
  placeholder: string
  value: string
}

/**
 * The search of a list or a page: a quiet field of a toolbar's height with
 * the lens before the words and, once it holds a query, a cross that clears
 * it and leaves the keyboard in the field. Escape clears a query too and is
 * spent on that: only in an empty field does the key reach whatever lies
 * around it. In a row of fields with a border it is `bordered` like them.
 */
export function SearchField({ bordered = false, className, clearLabel, label, onChange, onClear, placeholder, value }: SearchFieldProps) {
  const clear = onClear ?? (() => onChange(''))
  const inputRef = useRef<HTMLInputElement>(null)
  return (
    <div
      className={cn(
        'flex h-control-sm items-center gap-1.5 rounded-md',
        bordered
          ? 'border border-input bg-card px-2 transition-[border-color,box-shadow] focus-within:border-ring focus-within:ring-[3px] focus-within:ring-ring/25'
          : 'bg-accent px-1.5',
        className,
      )}
      data-bordered={bordered || undefined}
      data-search-field
    >
      <Search className="icon-sm shrink-0 text-muted-foreground" />
      <input
        aria-label={label}
        autoComplete="off"
        className="t-list-regular min-w-0 flex-1 border-0 bg-transparent text-foreground outline-none placeholder:text-muted-foreground"
        onChange={(event) => onChange(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== 'Escape' || !value) return
          event.preventDefault()
          event.stopPropagation()
          clear()
        }}
        placeholder={placeholder}
        ref={inputRef}
        role="searchbox"
        type="text"
        value={value}
      />
      {value ? (
        <button
          aria-label={clearLabel}
          className="inqtrix-search-clear"
          onClick={() => {
            clear()
            inputRef.current?.focus()
          }}
          type="button"
        >
          <X className="icon-sm" />
        </button>
      ) : null}
    </div>
  )
}
