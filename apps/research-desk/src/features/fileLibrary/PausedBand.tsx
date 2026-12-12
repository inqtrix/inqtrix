import { Button } from '@/components/ui/button'
import { SheetBand } from '@/components/ui/sheet'
import { useLocale } from '@/i18n/LocaleProvider'
import type { AutoResumePlan } from './indexingTypes'
import { pauseNoticeTexts } from './IndexPauseNotice'
import { indexPhaseText } from './indexPhaseText'
import { allowsRawRebuild } from './pauseNotice'

/** What a paused build says of itself, whoever runs it. */
export type PausedJob = {
  autoResume?: AutoResumePlan | null
  currentBatch?: number
  pauseErrorType?: string | null
  phase?: string
  status?: string
  totalBatches?: number
}

/**
 * The band of a build that has paused, in the sheet of an index or of a
 * collection: what it waits for, when the server tries again on its own,
 * where the build stands, and the ways on besides continuing: without
 * context where context is what failed, or giving the build up. Continuing
 * itself is the one thing the foot of the sheet offers.
 */
export function PausedBand({
  job,
  onCancel,
  onResumeRaw,
  pausedDocuments = 0,
  recoveryPending,
}: {
  job: PausedJob
  onCancel: () => void
  onResumeRaw: () => void
  /** Paused files of a build of several; more than one is named. */
  pausedDocuments?: number
  /** A request to continue waits for the server's answer. */
  recoveryPending: 'raw' | 'resume' | null
}) {
  const { locale, t } = useLocale()
  const v = t.vectorIndex
  const recovering = recoveryPending !== null
  const rawRebuild = allowsRawRebuild(job.status, job.pauseErrorType)
  const pause = pauseNoticeTexts(
    { autoResume: job.autoResume, errorType: job.pauseErrorType, nowMs: Date.now(), pausedDocuments, status: job.status },
    t,
    locale,
  )
  const place = indexPhaseText(job.phase, job.currentBatch ?? 0, job.totalBatches ?? 0, t)
  return (
    <SheetBand
      actions={(
        <>
          {rawRebuild ? (
            <Button data-index-resume-raw disabled={recovering} onClick={onResumeRaw} size="sm" type="button" variant="outline">
              {recoveryPending === 'raw' ? v.resumeWithoutContextRequesting : v.resumeWithoutContext}
            </Button>
          ) : null}
          <Button data-index-cancel disabled={recovering} onClick={onCancel} size="sm" type="button" variant="ghost">
            {t.resources.indexSheet.cancelBuild}
          </Button>
        </>
      )}
      data-index-notice="paused"
      title={job.status === 'paused_validation' ? v.pausedValidationTitle : v.pausedDependencyTitle}
    >
      <p>{pause.cause}</p>
      {pause.next ? <p className="font-medium text-foreground" data-index-next-try>{pause.next}</p> : null}
      {/* One job's place; a paused run of several files shows each
          file's place in its row. */}
      <p data-index-pause-place>{place ? `${place} · ` : null}{v.activeGenerationUnchanged}</p>
      {rawRebuild ? <p>{v.resumeWithoutContextHint}</p> : null}
    </SheetBand>
  )
}
