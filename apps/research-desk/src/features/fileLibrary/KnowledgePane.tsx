import { Database, Gauge, Layers, Plus, Search } from '@/components/icons'
import { Card, CardFoot, CardHead, CardText, Gallery } from '@/components/ui/card'
import { EmptyState } from '@/components/ui/empty-state'
import { IconTile } from '@/components/ui/icon-tile'
import { formatQuotaAmount } from '@/features/quota/model'
import type { EmbeddingQuota } from '@/features/quota/useEmbeddingQuota'
import { State } from '@/components/ui/state'
import type { ResourceAccess } from '@/features/sharing/types'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { formatAddedDay } from './helpers'
import { BuildLine, buildNote, collectionAccessWords, indexConditionWords, indexFilesSentence } from './indexParts'
import type { IndexCondition } from './resourcesModel'
import { fill } from '@/i18n/fill'

/** An index as its card shows it. */
export type KnowledgeIndexEntry = {
  /** When the index last changed. */
  changedAt: string
  condition: IndexCondition
  files: number
  id: string
  /** The collections its files lie in, by their names. */
  sources: string[]
  title: string
}

/** A collection on the server that is no index's storage: one shared with
 * the person, or one of their own without an index here. */
export type KnowledgeSharedEntry = { access: ResourceAccess; documents: number; id: string; title: string }

type KnowledgePaneProps = {
  /** The sheet in which an index is created lies beside the gallery. */
  creating: boolean
  /** The person's use of embeddings; `null` where no quota applies. */
  embeddingQuota: EmbeddingQuota | null
  indexes: KnowledgeIndexEntry[]
  onNewIndex: () => void
  onOpenIndex: (indexId: string) => void
  onOpenShared: (collectionId: string) => void
  /** The index whose sheet lies beside the gallery, or `null`. */
  openIndexId: string | null
  /** The collection of the server whose sheet lies beside the gallery, or `null`. */
  openSharedId: string | null
  /** A shared collection's documents come from the server: the card under
   * the pointer or the keyboard fetches them ahead. */
  onPrefetchShared?: (collectionId: string) => void
  query: string
  shared: KnowledgeSharedEntry[]
  /** Why nothing is built or taken in here, as a name and as a sentence;
   * `null` where the knowledge works. */
  unavailable: { label: string; says: string } | null
}

/**
 * The knowledge of the resources: what the agent can find in a person's
 * files. An index is a card with one sentence, what is in it, and its state;
 * a build shows on its card how far it has come. Collections of the server
 * that are no index's storage stand as cards in the same gallery, as does
 * the card that creates an index. A card opens its thing; the card of the
 * index whose sheet lies beside the gallery is marked, and so is the card
 * that creates one while its sheet is open. The page's search narrows the
 * cards by their names. Where the knowledge does not work, the page says
 * why above its cards and offers to create none; without a card it says
 * so in their place.
 */
export function KnowledgePane({
  creating,
  embeddingQuota,
  indexes,
  onNewIndex,
  onOpenIndex,
  onOpenShared,
  onPrefetchShared,
  openIndexId,
  openSharedId,
  query,
  shared,
  unavailable,
}: KnowledgePaneProps) {
  const { locale, t } = useLocale()
  const r = t.resources
  const wanted = query.trim().toLocaleLowerCase(locale)
  const searching = wanted !== ''
  const named = (title: string) => !searching || title.toLocaleLowerCase(locale).includes(wanted)
  const shownIndexes = indexes.filter((entry) => named(entry.title))
  const shownShared = shared.filter((entry) => named(entry.title))
  const used = embeddingQuota ? formatQuotaAmount('embedding_tokens', embeddingQuota.used) : ''
  const limit = embeddingQuota?.limit != null && embeddingQuota.limit > 0
    ? formatQuotaAmount('embedding_tokens', embeddingQuota.limit)
    : null
  const cards = indexes.length + shared.length
  // Without a card the reason stands in their place; with cards, above them.
  const unavailableAbove = unavailable !== null && cards > 0

  return (
    <>
      <div className="inqtrix-page-column inqtrix-path-row" data-knowledge-intro>
        {unavailableAbove ? (
          <State className="min-w-0" data-knowledge-unavailable="above" tone="attention">
            <span className="truncate">{unavailable.label}</span>
          </State>
        ) : (
          <p className="min-w-0 t-meta text-muted-foreground">{r.knowledgeIntro}</p>
        )}
        {embeddingQuota ? (
          <span
            aria-label={r.knowledgeQuotaLabel}
            className="inqtrix-storage ml-auto shrink-0 t-meta"
            data-exhausted={embeddingQuota.exhausted || undefined}
            data-knowledge-quota
            role="img"
          >
            <Gauge aria-hidden className="icon-xs" />
            {/* The amount and its unit, as the quota's meter writes them. */}
            {limit ? fill(r.knowledgeQuota, { used, limit }) : used}
            {' '}
            {t.vectorIndex.tokensUnit}
          </span>
        ) : null}
      </div>

      <div className="inqtrix-page-column min-h-0 flex-1 overflow-y-auto pb-20" data-knowledge-scroll>
        {unavailableAbove ? (
          <p className="pb-3 t-meta text-muted-foreground" data-knowledge-unavailable-says>{unavailable.says}</p>
        ) : null}
        {unavailable !== null && cards === 0 ? (
          <EmptyState body={unavailable.says} data-knowledge-unavailable="alone" icon={Layers} title={unavailable.label} />
        ) : searching && shownIndexes.length === 0 && shownShared.length === 0 ? (
          <EmptyState body={r.knowledgeNoneBody} data-knowledge-none icon={Search} title={r.knowledgeNone} />
        ) : (
          <Gallery aria-label={r.knowledgeCards} data-knowledge-cards role="group">
            {shownIndexes.map((entry) => {
              const { tone, words } = indexConditionWords(entry.condition, r)
              const building = entry.condition.kind === 'building' ? entry.condition : null
              return (
                <Card
                  data-knowledge-card={entry.id}
                  data-knowledge-kind="index"
                  key={`index:${entry.id}`}
                  onClick={() => onOpenIndex(entry.id)}
                  selected={entry.id === openIndexId}
                >
                  <CardHead icon={Layers} title={entry.title} />
                  <CardText data-index-files>{indexFilesSentence(entry.files, entry.sources, r)}</CardText>
                  {building ? <BuildLine condition={building} r={r} /> : null}
                  <CardFoot>
                    <State className="min-w-0" data-index-state={entry.condition.kind} tone={tone}>
                      <span className="truncate">{words}</span>
                    </State>
                    {/* At the foot's end: how far a build has come, or else
                        the day the index last changed. */}
                    <span className="ml-auto shrink-0 tabular-nums" data-index-note>
                      {building ? buildNote(building, r) : formatAddedDay(entry.changedAt, locale)}
                    </span>
                  </CardFoot>
                </Card>
              )
            })}
            {shownShared.map((entry) => (
              <Card
                data-knowledge-card={entry.id}
                data-knowledge-kind="shared"
                key={`shared:${entry.id}`}
                onClick={() => onOpenShared(entry.id)}
                onFocus={() => onPrefetchShared?.(entry.id)}
                onPointerEnter={() => onPrefetchShared?.(entry.id)}
                selected={entry.id === openSharedId}
              >
                <CardHead icon={Database} title={entry.title} />
                <CardText data-index-files>{countLabel(entry.documents, r.docsOne, r.docs)}</CardText>
                {/* Whose it is stands in the foot, as an index says its
                    state there; the sheet's foot says the same. */}
                <CardFoot>
                  <State className="min-w-0" data-collection-access={entry.access.mode}>
                    <span className="truncate">{collectionAccessWords(entry.access, r)}</span>
                  </State>
                </CardFoot>
              </Card>
            ))}
            {/* The card that creates an index steps aside while a search
                narrows the cards, and where no index can be built. */}
            {searching || unavailable !== null ? null : (
              <button
                aria-current={creating ? 'true' : undefined}
                className="inqtrix-card inqtrix-card-new"
                data-card
                data-knowledge-new
                onClick={onNewIndex}
                type="button"
              >
                <IconTile icon={Plus} tone="quiet" />
                <span className="t-list-regular text-muted-foreground">{r.newIndex}</span>
              </button>
            )}
          </Gallery>
        )}
      </div>
    </>
  )
}
