import type { Locale, TranslationDictionary } from '@/i18n/translations'
import type { AutoResumePlan } from './indexingTypes'
import { autoResumeNotice, pauseCause, type AutoResumeNotice, type PauseCause } from './pauseNotice'
import { intlLocale } from '@/lib/time'
import { fill } from '@/i18n/fill'

/** The two sentences of a pause: what it waits for, and when the server
 * tries again on its own (`null` where it plans nothing). */
export function pauseNoticeTexts(
  {
    autoResume,
    errorType,
    nowMs,
    pausedDocuments = 0,
    status,
  }: {
    autoResume: AutoResumePlan | null | undefined
    errorType: string | null | undefined
    nowMs: number
    pausedDocuments?: number
    status: string | undefined
  },
  t: TranslationDictionary,
  locale: Locale,
): { cause: string; next: string | null } {
  const notice = autoResumeNotice(status, autoResume, nowMs)
  const several = pausedDocuments > 1
    ? ` ${fill(t.vectorIndex.pausedDocuments, { count: String(pausedDocuments) })}`
    : ''
  return {
    cause: `${causeText(pauseCause(errorType), t)}${several}`,
    next: notice ? noticeText(notice, t, locale) : null,
  }
}

function causeText(cause: PauseCause, t: TranslationDictionary): string {
  switch (cause) {
    case 'contextualization':
      return t.vectorIndex.pauseCauseContextualization
    case 'circuitOpen':
      return t.vectorIndex.pauseCauseCircuitOpen
    case 'embedding':
      return t.vectorIndex.pauseCauseEmbedding
    case 'vectorStore':
      return t.vectorIndex.pauseCauseVectorStore
    case 'quota':
      return t.vectorIndex.pauseCauseQuota
    case 'unknown':
      return t.vectorIndex.pausedFallback
  }
}

function noticeText(notice: AutoResumeNotice, t: TranslationDictionary, locale: Locale): string {
  if (notice.kind === 'planned') {
    const time = notice.at.toLocaleTimeString(intlLocale(locale), { hour: '2-digit', minute: '2-digit' })
    return fill(t.vectorIndex.autoResumePlanned, { attempt: notice.attempt, max: notice.max, time })
  }
  if (notice.kind === 'soon') return fill(t.vectorIndex.autoResumeSoon, { attempt: notice.attempt, max: notice.max })
  // A build the server cannot take up again is not continued by hand
  // either: its sentence says by itself what is left to do.
  if (notice.reason === 'unavailable') return t.vectorIndex.autoResumeStoppedUnavailable
  const reason = notice.reason === 'exhausted'
    ? fill(t.vectorIndex.autoResumeStoppedExhausted, { attempts: String(notice.attempts), max: String(notice.max) })
    : t.vectorIndex.autoResumeStoppedAccess
  return `${reason} ${t.vectorIndex.autoResumeManual}`
}
