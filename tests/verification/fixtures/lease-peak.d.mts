export interface LeaseLedgerEntry {
  account?: string
  at: number
  paced?: number
  status?: number
}

export const LEASE_LEDGER_FILE: string
export const LEASE_SERVICE_LIMIT: number
export const LEASE_WINDOW_MS: number
export const LEASE_TARGET_PER_MINUTE: number
export const LEASE_CASE_HEADROOM: number
export const LEASE_START_CEILING: number
export const LEASE_MAX_WAIT_MS: number

export function readLeaseLedger(ledger: string): { entries: LeaseLedgerEntry[], unreadable: number }
export function leaseWait(entries: readonly LeaseLedgerEntry[], now: number): number
export function leasePeaks(reportDirectory: string | undefined): {
  paced: { cases: number, ms: number }
  peaks: Record<string, number>
  refused: number
  unreadable: number
} | null
export function leasePeakLine(reportDirectory: string | undefined): string
