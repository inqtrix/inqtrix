import { Layers, Plus } from '@/components/icons'
import { DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator } from '@/components/ui/dropdown-menu'
import { useLocale } from '@/i18n/LocaleProvider'
import type { KnowledgeTarget } from './resourcesModel'

/**
 * Where files can go in the knowledge, as the items of a menu: each index
 * by its name, and the way to an index created with these files. An index
 * that holds all of them says so and takes nothing.
 */
export function KnowledgeTargetItems({
  onAdd,
  onNew,
  targets,
}: {
  onAdd: (indexId: string) => void
  /** Opens the sheet that creates an index, with the files chosen. */
  onNew: () => void
  targets: readonly KnowledgeTarget[]
}) {
  const { t } = useLocale()
  const r = t.resources
  return (
    <>
      <DropdownMenuLabel>{r.toKnowledgeChoose}</DropdownMenuLabel>
      {targets.map((target) => (
        <DropdownMenuItem
          data-knowledge-target={target.id}
          disabled={target.missing === 0}
          key={target.id}
          onSelect={() => onAdd(target.id)}
        >
          <Layers aria-hidden className="text-muted-foreground" />
          <span className="min-w-0 flex-1 truncate">{target.title}</span>
          {target.missing === 0 ? (
            <span className="shrink-0 t-meta text-muted-foreground" data-knowledge-target-has>{r.toKnowledgeHas}</span>
          ) : null}
        </DropdownMenuItem>
      ))}
      {targets.length > 0 ? <DropdownMenuSeparator /> : null}
      <DropdownMenuItem data-knowledge-target-new onSelect={onNew}>
        <Plus aria-hidden className="text-muted-foreground" />
        {r.newIndex}
      </DropdownMenuItem>
    </>
  )
}
