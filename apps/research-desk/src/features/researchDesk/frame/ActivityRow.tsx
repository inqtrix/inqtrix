import { AlertTriangle, LoaderCircle } from '@/components/icons'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { NavRow } from '@/components/ui/nav-row'
import type { ResourceActivity } from '@/features/fileLibrary/resourcesModel'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { cn } from '@/lib/utils'

/** How many entries the list names; the rest is counted. */
const SHOWN = 6

/** Whether anything goes on that the sidebar should say. */
export function hasActivity(activity: ResourceActivity | undefined): activity is ResourceActivity {
  return Boolean(activity) && (activity!.running.length > 0 || activity!.stopped.length > 0)
}

/**
 * What goes on among the resources while a person works elsewhere: a row
 * above the account that says how much is running, or that something has
 * stopped. It opens the list of what it counts, what has stopped first; an
 * entry leads to the resources, where each thing says more. The row is
 * there only while there is something to say.
 */
export function ActivityRow({ activity, onShow }: { activity: ResourceActivity; onShow: () => void }) {
  const { t } = useLocale()
  const a = t.frame.activity
  const running = activity.running.length
  const stopped = activity.stopped.length
  const entries = [...activity.stopped, ...activity.running]
  const more = entries.length - SHOWN
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <NavRow
          data-frame-activity-row
          icon={running > 0 ? LoaderCircle : AlertTriangle}
          label={running > 0 ? countLabel(running, a.runningOne, a.running) : countLabel(stopped, a.stoppedOne, a.stopped)}
          trailing={running > 0 && stopped > 0 ? (
            <span className="ml-auto shrink-0 t-hint text-warning" data-frame-activity-stopped>
              {countLabel(stopped, a.stoppedShortOne, a.stoppedShort)}
            </span>
          ) : null}
          working={running > 0}
        />
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-72" side="top">
        <DropdownMenuLabel>{a.title}</DropdownMenuLabel>
        {entries.slice(0, SHOWN).map((entry) => {
          const waits = entry.state === 'paused' || entry.state === 'upload-failed' || entry.state === 'leave-failed'
          return (
            <DropdownMenuItem data-frame-activity-entry key={`${entry.kind}:${entry.id}`} onSelect={onShow}>
              <span className="min-w-0 flex-1 truncate">{entry.title}</span>
              <span className={cn('shrink-0 t-hint', waits ? 'text-warning' : 'text-muted-foreground')}>
                {a.states[entry.state]}
              </span>
            </DropdownMenuItem>
          )
        })}
        {more > 0 ? (
          <p className="px-2 py-1 t-hint text-muted-foreground" data-frame-activity-more>
            {countLabel(more, a.moreOne, a.more)}
          </p>
        ) : null}
        <DropdownMenuSeparator />
        <DropdownMenuItem data-frame-activity-show onSelect={onShow}>{a.show}</DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
