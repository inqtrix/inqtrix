import type { AgentOverrides } from './types'

/** A report profile a Deep Research run asks for. */
export type ReportProfile = NonNullable<AgentOverrides['reportProfile']>

// Every profile once. A record, so that a profile added to the type does not
// compile until it is listed here too.
const REPORT_PROFILES: Record<ReportProfile, true> = { compact: true, deep: true, schnell: true }

/** The report profile a stored or received value names, or null. */
export function reportProfileOf(value: unknown): ReportProfile | null {
  return typeof value === 'string' && Object.hasOwn(REPORT_PROFILES, value) ? value as ReportProfile : null
}
