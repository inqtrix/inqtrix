import { useEffect, useId, useRef, useState } from 'react'

import { ChevronRight, Layers } from '@/components/icons'
import { Button } from '@/components/ui/button'
import { IconTile } from '@/components/ui/icon-tile'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { SheetBand, SheetBody, SheetFoot, SheetHead, SheetTitle } from '@/components/ui/sheet'
import type { EmbedModelDescriptor, EmbedModelId } from '@/features/project/types'
import { SheetField } from '@/features/promptLibrary/sheetParts'
import { formatQuotaAmount } from '@/features/quota/model'
import type { EmbeddingQuota } from '@/features/quota/useEmbeddingQuota'
import { useLocale } from '@/i18n/LocaleProvider'
import { countLabel } from '@/i18n/plural'
import { FileChoice, type FileChoiceProps } from './FileChoice'
import { CREATE_STEPS, draftSummary, stepAfter, stepBefore, stepGap, type CreateStep, type IndexDraft } from './indexCreateModel'
import { indexFilesSentence } from './indexParts'
import { intlLocale } from '@/lib/time'
import { fill } from '@/i18n/fill'

/** What the sheet hands over once a person creates the index. */
export type NewIndex = {
  /** The index is built at once; not where the quota for embeddings is used up. */
  build: boolean
  fileIds: string[]
  model: EmbedModelId
  title: string
}

export type IndexCreateProps = {
  /** The library the files of the index are chosen from. */
  choice: Pick<FileChoiceProps, 'files' | 'groups' | 'sections'>
  embedModels: readonly EmbedModelDescriptor[]
  embeddingQuota: EmbeddingQuota | null
  onClose: () => void
  onCreate: (index: NewIndex) => void
  /** Uploads new files into the library, from the choice of files. */
  onUpload?: () => void
  /** Files a person brings along from the list of files: chosen from the start. */
  presetFileIds?: readonly string[]
  /** The index is built on a server; otherwise as a demonstration. */
  serverBacked: boolean
  /** What the server does besides embedding, by its names. */
  serverFeatureLabels: string[] | null
  /** The id the sheet is named by. */
  titleId: string
}

const NONE: ReadonlySet<string> = new Set()

/** The second step: with which model the index is built, and what else the
 * place it is built in does. */
export function CreateMethod({
  embedModels,
  model,
  onModel,
  serverBacked,
  serverFeatureLabels,
}: Pick<IndexCreateProps, 'embedModels' | 'serverBacked' | 'serverFeatureLabels'> & {
  model: EmbedModelId | null
  onModel: (model: EmbedModelId) => void
}) {
  const { locale, t } = useLocale()
  const s = t.resources.indexSheet
  const chosen = embedModels.find((entry) => entry.id === model)
  return (
    <dl className="inqtrix-facts" data-create-method>
      <dt className="t-meta">{s.model}</dt>
      <dd className="min-w-0">
        <Select onValueChange={(value) => onModel(value as EmbedModelId)} value={model ?? undefined}>
          <SelectTrigger aria-label={s.model} className="max-w-full" data-create-model density="table">
            <SelectValue>{chosen?.label ?? ''}</SelectValue>
          </SelectTrigger>
          <SelectContent>
            {embedModels.map((entry) => (
              <SelectItem key={entry.id} value={entry.id}>{entry.label}</SelectItem>
            ))}
          </SelectContent>
        </Select>
        {/* On a server the model stays; a demonstration lets it be changed. */}
        {serverBacked ? (
          <p className="mt-1 t-meta text-muted-foreground" data-create-model-note>{t.resources.indexCreate.modelNote}</p>
        ) : null}
      </dd>
      {chosen ? (
        <>
          <dt className="t-meta">{t.vectorIndex.dimensions}</dt>
          <dd className="t-list-regular tabular-nums" data-fact="dimensions">{chosen.dims.toLocaleString(intlLocale(locale))}</dd>
        </>
      ) : null}
      <dt className="t-meta">{s.built}</dt>
      <dd className="t-list-regular" data-fact="built">
        {serverBacked ? s.builtServer : s.builtDemo}
        {serverBacked && serverFeatureLabels && serverFeatureLabels.length > 0 ? (
          <span className="block t-meta text-muted-foreground" data-index-server-does>
            {fill(s.serverDoes, { names: serverFeatureLabels.join(', ') })}
          </span>
        ) : null}
      </dd>
    </dl>
  )
}

/** The last step: what the index will be, before it is created. */
export function CreateReview({
  embeddingQuota,
  files,
  modelLabel,
  name,
  sections,
  serverBacked,
  sources,
}: Pick<IndexCreateProps, 'embeddingQuota' | 'serverBacked'> & {
  /** How many files the index takes. */
  files: number
  modelLabel: string
  name: string
  /** The sections its files come to, as an estimate. */
  sections: number
  /** The collections its files lie in, by their names. */
  sources: readonly string[]
}) {
  const { locale, t } = useLocale()
  const r = t.resources
  const c = r.indexCreate
  const s = r.indexSheet
  // Only a build on a server draws on the quota for embeddings.
  const quota = serverBacked ? embeddingQuota : null
  const exhausted = quota?.exhausted ?? false
  const free = quota?.limit != null && quota.limit > 0 ? Math.max(0, quota.limit - quota.used) : null
  const reset = quota && quota.resetAt > 0
    ? new Date(quota.resetAt * 1000).toLocaleDateString(intlLocale(locale), { day: 'numeric', month: 'long', timeZone: 'UTC' })
    : ''
  return (
    <>
      <p className="t-list-regular text-foreground" data-create-says>{exhausted ? c.saysNoBuild : c.says}</p>
      <dl className="inqtrix-facts" data-create-review>
        <dt className="t-meta">{r.nameField}</dt>
        <dd className="t-list-regular [overflow-wrap:anywhere]" data-fact="name">{name}</dd>
        <dt className="t-meta">{c.files}</dt>
        <dd className="t-list-regular" data-fact="files">{indexFilesSentence(files, sources, r)}</dd>
        <dt className="t-meta">{s.sections}</dt>
        <dd className="t-list-regular tabular-nums" data-fact="sections">
          {fill(s.about, { amount: sections.toLocaleString(intlLocale(locale)) })}
          <span className="block t-meta text-muted-foreground">{s.sectionsEstimate}</span>
        </dd>
        <dt className="t-meta">{s.model}</dt>
        <dd className="t-list-regular" data-fact="model">{modelLabel}</dd>
        {quota ? (
          <>
            <dt className="t-meta">{c.quota}</dt>
            <dd className="t-list-regular tabular-nums" data-fact="quota">
              {free === null
                ? c.quotaUnlimited
                : `${formatQuotaAmount('embedding_tokens', free)} ${t.vectorIndex.tokensUnit} ${c.quotaFree}`}
            </dd>
          </>
        ) : null}
      </dl>
      {exhausted ? (
        <SheetBand data-create-notice="quota"><p>{t.vectorIndex.embeddingQuotaBanner(reset)}</p></SheetBand>
      ) : null}
    </>
  )
}

/**
 * The sheet in which an index is created, in three steps under one head:
 * its content (a name and the files it takes), its method (the model it is
 * built with), and a look at what it will be. The steps stand above as a
 * path; a step a person has passed leads back. The foot says what a step
 * still lacks and leads on; from the last step it creates the index.
 */
export function IndexCreate({
  choice,
  embedModels,
  embeddingQuota,
  onClose,
  onCreate,
  onUpload,
  presetFileIds,
  serverBacked,
  serverFeatureLabels,
  titleId,
}: IndexCreateProps) {
  const { t } = useLocale()
  const r = t.resources
  const c = r.indexCreate
  const nameId = useId()
  const nameRef = useRef<HTMLInputElement>(null)
  const [step, setStep] = useState<CreateStep>('content')
  const [name, setName] = useState<string>(t.vectorIndex.newIndexTitle)
  const [fileIds, setFileIds] = useState<Set<string>>(() => new Set(presetFileIds))
  // The first model of the list is the one the place recommends.
  const [model, setModel] = useState<EmbedModelId | null>(embedModels[0]?.id ?? null)

  // The name a new index begins with is there to be replaced.
  useEffect(() => {
    nameRef.current?.focus()
    nameRef.current?.select()
  }, [])

  const draft: IndexDraft = { fileIds, model, name }
  const gap = stepGap(step, draft)
  const summary = draftSummary(draft, choice.files, (sectionId) => (
    choice.sections.find((section) => section.id === sectionId)?.title ?? ''
  ))
  const chosenModel = embedModels.find((entry) => entry.id === model)
  const before = stepBefore(step)
  const after = stepAfter(step)
  const at = CREATE_STEPS.indexOf(step)
  const exhausted = serverBacked && (embeddingQuota?.exhausted ?? false)
  // What the foot says: what the step lacks, or how much is chosen.
  const says = gap === 'name'
    ? c.gapName
    : gap === 'files'
      ? c.gapFiles
      : gap === 'model'
        ? c.gapModel
        : step === 'content' ? countLabel(summary.fileIds.length, c.chosenOne, c.chosen) : ''

  return (
    <>
      <SheetHead backLabel={t.common.back} closeLabel={t.common.close} onClose={onClose}>
        <IconTile icon={Layers} size="sm" tone="quiet" />
        <SheetTitle className="ml-1" id={titleId}>{r.newIndex}</SheetTitle>
      </SheetHead>

      <SheetBody className="flex flex-col gap-4" data-index-create={step}>
        <ol aria-label={c.steps} className="flex min-w-0 flex-wrap items-center gap-1.5" data-create-steps>
          {CREATE_STEPS.map((entry, position) => (
            <li className="flex items-center gap-1.5" key={entry}>
              {position > 0 ? <ChevronRight aria-hidden className="icon-xs shrink-0 text-muted-foreground" /> : null}
              {position < at ? (
                <button className="inqtrix-path-step t-list-regular" onClick={() => setStep(entry)} type="button">
                  {c.step[entry]}
                </button>
              ) : (
                <span
                  aria-current={entry === step ? 'step' : undefined}
                  className={entry === step ? 't-list text-foreground' : 't-list-regular text-muted-foreground'}
                >
                  {c.step[entry]}
                </span>
              )}
            </li>
          ))}
        </ol>

        {step === 'content' ? (
          <>
            <SheetField htmlFor={nameId} label={r.nameField}>
              <Input id={nameId} onChange={(event) => setName(event.target.value)} ref={nameRef} value={name} />
            </SheetField>
            <div className="flex min-w-0 flex-col gap-2">
              <h3 className="t-label text-muted-foreground">{c.files}</h3>
              <FileChoice
                chosen={fileIds}
                emptyText={r.indexSheet.addEmpty}
                files={choice.files}
                groups={choice.groups}
                onChange={setFileIds}
                onUpload={onUpload}
                sections={choice.sections}
                taken={NONE}
                takenText={() => ''}
              />
            </div>
          </>
        ) : null}
        {step === 'method' ? (
          <CreateMethod
            embedModels={embedModels}
            model={model}
            onModel={setModel}
            serverBacked={serverBacked}
            serverFeatureLabels={serverFeatureLabels}
          />
        ) : null}
        {step === 'review' ? (
          <CreateReview
            embeddingQuota={embeddingQuota}
            files={summary.fileIds.length}
            modelLabel={chosenModel?.label ?? model ?? ''}
            name={name.trim()}
            sections={summary.sections}
            serverBacked={serverBacked}
            sources={summary.sources}
          />
        ) : null}
      </SheetBody>

      <SheetFoot>
        <span className="min-w-0 truncate t-meta text-muted-foreground" data-create-says-foot>{says}</span>
        <span className="ml-auto flex shrink-0 items-center gap-2">
          {before ? (
            <Button data-create-back onClick={() => setStep(before)} type="button" variant="ghost">{t.common.back}</Button>
          ) : null}
          <Button
            data-create-next
            disabled={gap !== null}
            onClick={() => {
              if (after) setStep(after)
              else if (model) onCreate({ build: !exhausted, fileIds: summary.fileIds, model, title: name.trim() })
            }}
            type="button"
          >
            {after ? c.next : r.newIndex}
          </Button>
        </span>
      </SheetFoot>
    </>
  )
}
