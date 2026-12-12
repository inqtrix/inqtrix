import { useEffect, useRef, type Dispatch } from 'react'

import type { IndexingJobLive } from '@/features/project/types'
import type { ResearchDeskAction } from '../researchDesk/state'

/** How long the simulation takes for one file of an index. */
const FILE_MS = 850

/**
 * Builds an index without a server: steps every job the demo started to its
 * end, one file per tick, as the server's stream does for a real one. It
 * runs for the whole app and not for one page, so that a build goes on while
 * a person is elsewhere, as a server's does. With a knowledge server
 * (`enabled` false) nothing is simulated; its jobs are driven by its stream.
 */
export function useDemoIndexRuns({
  dispatch,
  enabled,
  jobs,
}: {
  dispatch: Dispatch<ResearchDeskAction>
  enabled: boolean
  jobs: Record<string, IndexingJobLive>
}): void {
  const timers = useRef(new Map<string, ReturnType<typeof setInterval>>())

  useEffect(() => {
    const running = timers.current
    return () => {
      running.forEach((timer) => clearInterval(timer))
      running.clear()
    }
  }, [])

  useEffect(() => {
    if (!enabled) return
    const running = timers.current
    for (const [indexId, job] of Object.entries(jobs)) {
      if (job.source !== 'demo' || running.has(indexId)) continue
      const total = Math.max(1, job.totalDocuments)
      // The working set in processing order: one file is confirmed per tick,
      // so the demo shows the same flip per file as the server's path.
      const files = job.runningFileIds ?? []
      let done = job.completedDocuments
      const interval = setInterval(() => {
        const fileId = files[done]
        done += 1
        dispatch({
          completedDocuments: done,
          embedded: true,
          fileId,
          indexId,
          totalDocuments: total,
          type: 'markVectorIndexProgress',
        })
        if (done >= total) {
          dispatch({ indexId, type: 'completeVectorIndexReindex' })
          clearInterval(interval)
          running.delete(indexId)
        }
      }, FILE_MS)
      running.set(indexId, interval)
    }
    // A job that is gone, such as a cancelled one, stops its timer.
    for (const [indexId, timer] of running) {
      if (jobs[indexId]) continue
      clearInterval(timer)
      running.delete(indexId)
    }
  }, [dispatch, enabled, jobs])
}
