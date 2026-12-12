export const DOCUMENT_SWITCH_FILE: string
export function recordDocumentSwitch(reportDirectory: string, milliseconds: number, now?: number): void
export function documentSwitches(reportDirectory: string | undefined): {
  count: number
  highest: number | null
  median: number | null
  unreadable: number
} | null
export function documentSwitchLine(reportDirectory: string | undefined): string
