import type { JobFilter, ResearchJob } from './types'

/** Whether a job belongs under a filter. An unavailable run's card visibly
 * retracts its last status (calm lock), so it appears, and counts, only
 * under "all" until hydration prunes it. The job list and the selection
 * both ask here, a run record as well as its projected job. */
export function jobMatchesFilter(
  job: Pick<ResearchJob, 'status' | 'unavailable'>,
  filter: JobFilter,
): boolean {
  return filter === 'all' || (job.status === filter && !job.unavailable)
}
