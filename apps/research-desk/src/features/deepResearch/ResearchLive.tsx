import { useEffect, useState, type CSSProperties } from 'react'

import { countLabel } from '@/i18n/plural'
import { useLocale } from '@/i18n/LocaleProvider'
import type { TranslationDictionary } from '@/i18n/translations'
import { formatDurationMsShort } from '@/lib/time'
import type { CourseStep, ResearchNow } from './researchProgress'
import { fill } from '@/i18n/fill'

/** A ring that fills with the run's own estimate of its progress; without an
 * estimate it turns slowly, it never invents a number. */
export function ProgressRing({ label, progress, size = 'md' }: { label: string; progress: number | null; size?: 'md' | 'sm' }) {
  return (
    <span
      aria-label={label}
      className="inqtrix-research-ring"
      data-known={progress === null ? undefined : ''}
      data-size={size}
      role="img"
      style={{ '--ring': String(progress ?? 0) } as CSSProperties}
    />
  )
}

/** The time since the run started, counting while it runs. */
function useClock(startedAt: number | null, running: boolean): string | null {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!running) return undefined
    const timer = window.setInterval(() => setNow(Date.now()), 1000)
    return () => window.clearInterval(timer)
  }, [running])
  return startedAt === null ? null : formatDurationMsShort(Math.max(0, now - startedAt))
}

export function activityWords(now: ResearchNow, t: TranslationDictionary): { detail: string; title: string } {
  const d = t.deepResearch
  const title = d.activity[now.activity]
  const round = now.round === null
    ? null
    : now.maxRounds
      ? fill(d.roundOf, { round: String(now.round), max: String(now.maxRounds) })
      : fill(d.roundOnly, { round: String(now.round) })
  const section = now.section !== null && now.sections !== null
    ? fill(d.sectionOf, { section: String(now.section), total: String(now.sections) })
    : null
  const place = now.activity === 'writes' ? section : round
  // The run's message often says the same as the round or the section.
  const message = now.message && !(place ?? '').toLocaleLowerCase().includes(now.message.toLocaleLowerCase()) ? now.message : null
  return { detail: [place, message].filter(Boolean).join(' · '), title }
}

/** The line above the figures while the research runs: the ring, what it
 * does right now, its last message and the clock. */
export function NowLine({ now }: { now: ResearchNow }) {
  const { t } = useLocale()
  const d = t.deepResearch
  const clock = useClock(now.startedAt, true)
  const words = activityWords(now, t)
  const percent = now.progress === null ? null : `${Math.round(now.progress * 100)} %`
  return (
    <div className="inqtrix-research-now" data-activity={now.activity} data-research-now>
      <ProgressRing
        label={percent === null ? d.progressUnknown : fill(d.progressOf, { percent })}
        progress={now.progress}
      />
      <span className="flex min-w-0 flex-1 flex-col">
        <span className="t-list text-foreground" data-research-now-title>{words.title}</span>
        {words.detail ? <span className="truncate t-meta text-muted-foreground" data-research-now-detail>{words.detail}</span> : null}
      </span>
      {clock ? <time className="shrink-0 t-meta tabular-nums text-muted-foreground" data-research-clock>{clock}</time> : null}
    </div>
  )
}

function stepWords(step: CourseStep, t: TranslationDictionary): { detail: string | null; title: string } {
  const d = t.deepResearch
  if (step.kind === 'subtask') return { detail: null, title: fill(d.steps.subtask, { number: String(step.number) }) }
  if (step.kind === 'classified') return { detail: null, title: d.steps.classified }
  if (step.kind === 'review') return { detail: null, title: d.steps.review }
  if (step.kind === 'report') {
    return {
      detail: step.state === 'running' && step.section !== null && step.sections !== null
        ? fill(d.sectionOf, { section: String(step.section), total: String(step.sections) })
        : null,
      title: d.steps.report,
    }
  }
  const brought = step.yield
    ? [
      countLabel(step.yield.queries, d.queriesCountOne, d.queriesCount),
      countLabel(step.yield.sources, d.sourcesCountOne, d.sourcesCount),
      countLabel(step.yield.claims, d.claimsCountOne, d.claimsCount),
    ].join(' · ')
    : null
  const confidence = step.confidence === null ? null : `${d.confidence} ${step.confidence}/10`
  return {
    detail: [brought, confidence].filter(Boolean).join(' · ') || null,
    title: fill(d.steps.round, { round: String(step.round) }),
  }
}

/** The steps the run has reached; the one it is on is marked as running. */
export function Course({ steps }: { steps: CourseStep[] }) {
  const { t } = useLocale()
  const d = t.deepResearch
  if (steps.length === 0) return null
  return (
    <section aria-label={d.course} className="flex flex-col gap-2" data-research-course>
      <h2 className="t-section text-foreground">{d.course}</h2>
      <ol className="inqtrix-research-steps">
        {steps.map((step, index) => {
          const words = stepWords(step, t)
          return (
            <li data-course-step={step.kind} data-state={step.state} key={`${step.kind}-${index}`}>
              <span aria-hidden className="inqtrix-research-step-mark" data-state={step.state} />
              {/* The step keeps its name; what it brought wraps beside it in a narrow sheet. */}
              <span className="shrink-0 t-meta text-foreground">{words.title}</span>
              <span className="min-w-0 flex-1 text-end t-meta tabular-nums text-muted-foreground">
                {step.state === 'running' ? words.detail ?? d.stepRunning : words.detail}
              </span>
            </li>
          )
        })}
      </ol>
    </section>
  )
}
