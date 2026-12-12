import type { ResearchRunStatus } from './types'

const TERMINAL_STATUSES = new Set<ResearchRunStatus>([
  'completed',
  'failed',
  'cancelled',
])

export function isTerminalRunStatus(status: ResearchRunStatus) {
  return TERMINAL_STATUSES.has(status)
}
