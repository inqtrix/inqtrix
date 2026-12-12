import { Layers } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { DropdownMenu, DropdownMenuContent, DropdownMenuTrigger } from '@/components/ui/dropdown-menu'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { KnowledgeTargetItems } from './KnowledgeTargets'
import type { KnowledgeTarget } from './resourcesModel'
import { fill } from '@/i18n/fill'

export type UploadHintProps = {
  /** How many uploaded files are ready for the knowledge. */
  count: number
  /** Puts them into an index. */
  onAdd: (indexId: string) => void
  /** Puts the offer away; the files stay as they are. */
  onLater: () => void
  /** Opens the sheet that creates an index, with the files chosen. */
  onNew: () => void
  /** The indexes the files can go to. */
  targets: readonly KnowledgeTarget[]
}

/**
 * What the page offers once uploaded files are ready: to put them into the
 * knowledge, so that the agent finds them. With one index it names the index
 * and adds the files to it; with several it asks which; without one it leads
 * to an index created with the files. "Later" puts the offer away.
 */
export function UploadHint({ count, onAdd, onLater, onNew, targets }: UploadHintProps) {
  const { t } = useLocale()
  const r = t.resources
  const h = r.uploadHint
  // The one index there is, where there is no other to choose from.
  const [first, ...others] = targets
  const only = first !== undefined && others.length === 0 ? first : null
  const ask = only
    ? fill(countLabel(count, h.askIntoOne, h.askInto), { title: only.title })
    : countLabel(count, h.askOne, h.ask)
  return (
    <div className="inqtrix-hint" data-upload-hint role="status">
      <p className="flex items-start gap-2 t-list-regular text-foreground">
        <Layers aria-hidden className="icon-sm mt-0.5 shrink-0 text-brand" />
        <span className="min-w-0">
          <span className="t-list" data-upload-hint-ready>{countLabel(count, h.readyOne, h.ready)}</span>
          {' '}
          <span data-upload-hint-ask>{ask}</span>
        </span>
      </p>
      <span className="flex shrink-0 items-center gap-1">
        <Button data-upload-hint-later onClick={onLater} size="sm" type="button" variant="ghost">{h.later}</Button>
        {only ? (
          <Button data-upload-hint-add onClick={() => onAdd(only.id)} size="sm" type="button">{h.add}</Button>
        ) : targets.length === 0 ? (
          <Button data-upload-hint-add onClick={onNew} size="sm" type="button">{r.newIndex}</Button>
        ) : (
          <DropdownMenu>
            <DropdownMenuTrigger asChild>
              <Button data-upload-hint-add size="sm" type="button">{h.add}</Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent align="end" className="max-h-72 overflow-y-auto">
              <KnowledgeTargetItems onAdd={onAdd} onNew={onNew} targets={targets} />
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </span>
    </div>
  )
}
