import { useId, type ReactNode } from 'react'

import { Switch } from '@/components/ui/switch'
import { cn } from '@/lib/utils'

/**
 * A named field of a template's sheet: its name above the control, a hint
 * below. `htmlFor` binds the name to one control; without it the field names
 * a group of controls.
 */
export function SheetField({
  children,
  className,
  hint,
  htmlFor,
  label,
  trailing,
}: {
  children: ReactNode
  className?: string
  hint?: ReactNode
  htmlFor?: string
  label: string
  /** What stands at the end of the name's line, such as a count. */
  trailing?: ReactNode
}) {
  const groupLabelId = useId()
  const head = (name: ReactNode) => (
    <div className="flex items-baseline justify-between gap-2">
      {name}
      {trailing}
    </div>
  )
  if (htmlFor) {
    return (
      <div className={cn('flex flex-col gap-1.5', className)} data-sheet-field>
        {head(<label className="t-label text-muted-foreground" htmlFor={htmlFor}>{label}</label>)}
        {children}
        {hint ? <p className="t-meta text-muted-foreground">{hint}</p> : null}
      </div>
    )
  }
  return (
    <div aria-labelledby={groupLabelId} className={cn('flex flex-col gap-1.5', className)} data-sheet-field role="group">
      {head(<p className="t-label text-muted-foreground" id={groupLabelId}>{label}</p>)}
      {children}
      {hint ? <p className="t-meta text-muted-foreground">{hint}</p> : null}
    </div>
  )
}

/** A choice that is on or off, as a row: what it is, what it does, the switch. */
export function SwitchRow({
  checked,
  description,
  disabled,
  note,
  onChange,
  title,
}: {
  checked: boolean
  description: string
  disabled?: boolean
  /** Why the choice does not take effect, said in the row. */
  note?: ReactNode
  onChange: (checked: boolean) => void
  title: string
}) {
  const titleId = useId()
  const descriptionId = useId()
  return (
    <div className="flex items-center gap-4 py-2.5" data-switch-row>
      <div className="min-w-0 flex-1">
        <p className="t-list text-foreground" id={titleId}>{title}</p>
        <p className="mt-0.5 t-meta text-muted-foreground" id={descriptionId}>{description}</p>
        {note ? <p className="mt-0.5 t-meta text-warning" data-switch-note>{note}</p> : null}
      </div>
      <Switch
        aria-describedby={descriptionId}
        aria-labelledby={titleId}
        checked={checked}
        disabled={disabled}
        onCheckedChange={onChange}
      />
    </div>
  )
}
