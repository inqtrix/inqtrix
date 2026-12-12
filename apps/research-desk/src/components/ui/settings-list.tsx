import type { ReactNode, Ref } from 'react'

import { AlertTriangle } from '@/components/icons'

/**
 * The layout of a settings surface, in the settings and in the
 * administration: groups of rows, a hairline between the rows, a quiet
 * heading above a group. A row names a setting on the left and holds its
 * control on the right; the surface around it sets the margins.
 */

/** How a section that lists things begins: what it is for, and at the end
 * of the line what one does there first. In a narrow place the action
 * stands below the words. */
export function SectionIntro({ action, children }: { action?: ReactNode; children: ReactNode }) {
  return (
    <div
      className="flex flex-col items-start gap-2.5 roomy-place:flex-row roomy-place:items-center roomy-place:justify-between roomy-place:gap-4"
      data-section-intro
    >
      <p className="max-w-xl t-meta text-muted-foreground">{children}</p>
      {action ? <div className="flex shrink-0">{action}</div> : null}
    </div>
  )
}

/** What went wrong in a section, said where the person looks. */
export function SectionNotice({ children }: { children: ReactNode }) {
  return (
    <p className="flex gap-1.5 t-meta text-destructive" data-section-notice role="alert">
      <AlertTriangle aria-hidden className="mt-0.5 icon-sm shrink-0" />
      <span>{children}</span>
    </p>
  )
}

/** A group of rows, under a quiet heading if it has a name. What one does
 * about the whole group stands at the end of the heading's line. A
 * `titleRef` makes the heading a place the keyboard can be handed to. */
export function SettingsSection({
  action,
  children,
  description,
  title,
  titleRef,
}: {
  action?: ReactNode
  children: ReactNode
  description?: string
  title?: string
  titleRef?: Ref<HTMLHeadingElement>
}) {
  return (
    <section className="min-w-0" data-settings-section>
      {title ? (
        <div className="flex items-end justify-between gap-3 pb-1">
          <div className="min-w-0">
            <h3 className="t-caption text-muted-foreground outline-none" ref={titleRef} tabIndex={titleRef ? -1 : undefined}>
              {title}
            </h3>
            {description ? (
              <p className="mt-0.5 t-meta text-muted-foreground">{description}</p>
            ) : null}
          </div>
          {action ? <div className="flex shrink-0">{action}</div> : null}
        </div>
      ) : null}
      <div className="divide-y divide-border/70">{children}</div>
    </section>
  )
}

/** One thing the server reports: its name at the start of the line, what it
 * says at the end. What does not fit beside its name stands below it, from
 * the start of the line. */
export function SettingsFact({ children, label }: { children: ReactNode; label: string }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-0.5 py-2" data-settings-fact>
      <span className="t-list-regular text-muted-foreground">{label}</span>
      <span className="min-w-0 break-words t-list-regular text-foreground">{children}</span>
    </div>
  )
}

/** What a row says at its end in more than one part: states
 * (`components/ui/state`) and what merely is so, side by side, breaking where
 * the row is narrow. */
export function States({ children }: { children: ReactNode }) {
  return <div className="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-1 roomy-place:justify-end" data-states>{children}</div>
}

/** A setting: its name and what it does on the left, its control on the right. */
export function SettingsRow({
  children,
  description,
  descriptionId,
  title,
}: {
  children: ReactNode
  description?: string
  descriptionId?: string
  title: string
}) {
  return (
    <div className="flex flex-col gap-2.5 py-3 roomy-place:flex-row roomy-place:items-center roomy-place:gap-4" data-settings-row>
      <div className="min-w-0 roomy-place:flex-1">
        <h4 className="t-list text-foreground">{title}</h4>
        {description ? (
          <p className="mt-0.5 t-meta text-muted-foreground" id={descriptionId}>
            {description}
          </p>
        ) : null}
      </div>
      <div className="flex min-w-0 shrink-0 roomy-place:max-w-[60%] roomy-place:justify-end">
        {children}
      </div>
    </div>
  )
}

/** A setting whose content takes the whole width below its name. */
export function SettingsRowBlock({
  children,
  description,
  title,
}: {
  children: ReactNode
  description?: string
  title: string
}) {
  return (
    <div className="py-3" data-settings-row>
      <h4 className="t-list text-foreground">{title}</h4>
      {description ? (
        <p className="mt-0.5 t-meta text-muted-foreground">{description}</p>
      ) : null}
      <div className="mt-2.5">{children}</div>
    </div>
  )
}
