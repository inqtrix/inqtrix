import { appendFileSync, mkdirSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

import {
  devices,
  test as base,
  type BrowserContext,
  type Page,
  type TestInfo,
} from '@playwright/test'

import {
  collaborationE2EConfiguration,
  type CollaborationE2EStack,
  type CollaborationTransport,
} from './config'
import { consoleText } from '../tests/verification/fixtures/console-text.mjs'
import { recordDocumentSwitch } from '../tests/verification/fixtures/document-switch.mjs'
import { httpsErrorsIgnored } from '../tests/verification/fixtures/https-errors.mjs'
import {
  LEASE_LEDGER_FILE,
  LEASE_MAX_WAIT_MS,
  leaseWait,
  readLeaseLedger,
} from '../tests/verification/fixtures/lease-peak.mjs'

export type CollaborationHarness = {
  collaboratorContext: BrowserContext
  collaboratorPage: Page
  ownerContext: BrowserContext
  ownerPage: Page
  stack: CollaborationE2EStack
  transport: CollaborationTransport
}

type Fixtures = {
  collaboration: CollaborationHarness | null
  configuredStack: {
    stack: CollaborationE2EStack
    transport: CollaborationTransport
  } | null
}

const reportedConfigurationSkips = new Set<string>()

export const test = base.extend<Fixtures>({
  configuredStack: async ({}, use, testInfo) => {
    const transport = testInfo.project.metadata.transport as CollaborationTransport
    const stack = collaborationE2EConfiguration.stack
    const reasons = [
      ...collaborationE2EConfiguration.reasons,
      ...(stack?.transports[transport]?.reasons ?? []),
    ]
    if (!stack || reasons.length > 0) {
      const reason = `External collaboration stack unavailable for ${transport}: ${reasons.join('; ')}`
      if (!reportedConfigurationSkips.has(testInfo.project.name)) {
        reportedConfigurationSkips.add(testInfo.project.name)
        process.stdout.write(`[SKIP ${testInfo.project.name}] ${reason}\n`)
      }
      testInfo.skip(
        true,
        reason,
      )
      await use(null)
      return
    }
    await use({ stack, transport })
  },
  collaboration: async ({ configuredStack, browser }, use, testInfo) => {
    if (!configuredStack) {
      await use(null)
      return
    }
    const { stack, transport } = configuredStack
    const formFactor = testInfo.project.metadata.formFactor as 'desktop' | 'mobile'

    const endpoint = stack.transports[transport]
    const descriptor = formFactor === 'desktop' ? devices['Desktop Chrome'] : devices['Pixel 7']
    const { defaultBrowserType: _defaultBrowserType, ...deviceOptions } = descriptor
    const ownerContext = await browser.newContext({
      ...deviceOptions,
      baseURL: endpoint.baseURL!,
      ignoreHTTPSErrors: httpsErrorsIgnored(),
      storageState: endpoint.ownerStorageState,
    })
    const collaboratorContext = await browser.newContext({
      ...deviceOptions,
      baseURL: endpoint.baseURL!,
      ignoreHTTPSErrors: httpsErrorsIgnored(),
      storageState: endpoint.collaboratorStorageState,
    })

    // Errors, warnings and uncaught page errors of every page of both
    // accounts, also the pages a case opens itself. A crash of the app is
    // otherwise only a screenshot; its error boundary writes the component
    // stack to the console.
    const consoleLines: string[] = []
    const pendingConsole: Promise<void>[] = []
    const recordConsole = (label: string, context: BrowserContext) => {
      context.on('console', (message) => {
        if (message.type() !== 'error' && message.type() !== 'warning') return
        // The text of a message can be a shortened form of its first
        // arguments; the error boundary passes the component stack as an
        // argument of its own, so every argument's value is read as well.
        const where = message.location()
        const place = where.url ? consoleText(` @ ${where.url}:${where.lineNumber}:${where.columnNumber}`) : ''
        pendingConsole.push(
          Promise.all(message.args().map((argument) => argument
            .jsonValue()
            .then((value) => (typeof value === 'string' ? value : JSON.stringify(value)))
            .catch(() => '[unreadable]')))
            .then((values) => {
              consoleLines.push(
                `[${label}] ${message.type()}${place}: ${consoleText(message.text())}`
                + (values.length > 1 ? `\n  arguments: ${consoleText(values.join(' | '))}` : ''),
              )
            })
            .catch(() => {
              consoleLines.push(`[${label}] ${message.type()}${place}: ${consoleText(message.text())}`)
            }),
        )
      })
      context.on('weberror', (webError) => {
        const error = webError.error()
        consoleLines.push(`[${label}] pageerror: ${consoleText(`${error.message}\n${error.stack ?? ''}`)}`)
      })
    }
    try {
      recordConsole('owner', ownerContext)
      recordConsole('collaborator', collaboratorContext)
      const ledger = join(reportDirectory(testInfo.project.outputDir), LEASE_LEDGER_FILE)
      recordLeases(ledger, 'owner', ownerContext)
      recordLeases(ledger, 'collaborator', collaboratorContext)
      await assertDistinctAuthenticatedActors(
        ownerContext,
        collaboratorContext,
        stack,
      )
      const ownerPage = await ownerContext.newPage()
      const collaboratorPage = await collaboratorContext.newPage()
      // The wait is the run's, not the case's: the timeout grows by the
      // longest wait before it starts and keeps the wait afterwards, so the
      // case keeps its whole timeout, and `setCaseTimeout` adds the wait to a
      // timeout of its own.
      const timeout = testInfo.timeout
      testInfo.setTimeout(timeout + LEASE_MAX_WAIT_MS)
      const paced = await paceLeases(ledger)
      testInfo.setTimeout(timeout + paced)
      if (paced > 0) testInfo.annotations.push({ type: LEASE_PACING_ANNOTATION, description: String(paced) })
      await use({
        collaboratorContext,
        collaboratorPage,
        ownerContext,
        ownerPage,
        stack,
        transport,
      })
    } finally {
      await Promise.allSettled(pendingConsole)
      if (testInfo.status !== testInfo.expectedStatus) {
        // A crash of the app replaces it with its error screen; the failure
        // then names it instead of only the assertion that ran into it.
        for (const [label, context] of [['owner', ownerContext], ['collaborator', collaboratorContext]] as const) {
          for (const page of context.pages()) {
            const screen = await page
              .getByText(/Minified React error #\d+/)
              .first()
              .textContent({ timeout: 1_000 })
              .catch(() => null)
            if (screen) consoleLines.push(`[${label}] app error screen: ${consoleText(screen)}`)
          }
        }
      }
      if (testInfo.status !== testInfo.expectedStatus && consoleLines.length > 0) {
        // As a file in the case's results, whole: a reporter may shorten an
        // attachment it prints.
        const consoleFile = testInfo.outputPath('browser-console.txt')
        writeFileSync(consoleFile, `${consoleLines.join('\n')}\n`)
        await testInfo.attach('browser-console', { contentType: 'text/plain', path: consoleFile })
      }
      await Promise.allSettled([ownerContext.close(), collaboratorContext.close()])
    }
  },
})

export { expect } from '@playwright/test'

/** The session endpoint of the collaboration service; it issues at most 30
 * leases per account and minute, and the pacing keeps the scenarios at a
 * visible distance to that real limit (`lease-peak.mjs`). */
const LEASE_PATH = /\/v1\/editor\/documents\/[^/]+\/collaboration\/session$/
const LEASE_PACING_ANNOTATION = 'lease-pacing'
const DOCUMENT_SWITCH_ANNOTATION = 'document-switch'

/** The report directory of the verification run, shared by every case and
 * every worker; a run of Playwright alone keeps its records in its output. */
function reportDirectory(outputDirectory: string): string {
  const directory = process.env.INQTRIX_VERIFICATION_REPORT_DIR || outputDirectory
  mkdirSync(directory, { recursive: true })
  return directory
}

function recordLeases(ledger: string, account: string, context: BrowserContext): void {
  context.on('response', (response) => {
    const request = response.request()
    if (request.method() !== 'POST' || !LEASE_PATH.test(new URL(response.url()).pathname)) return
    appendFileSync(ledger, `${JSON.stringify({ account, at: Date.now(), status: response.status() })}\n`)
  })
}

/** Waits before a case until no account has more than the pacing's ceiling of
 * leases in the last minute, at most LEASE_MAX_WAIT_MS, and returns the
 * milliseconds waited. A wait is written to the ledger as well, so the run's
 * report can say what the distance cost. */
async function paceLeases(ledger: string): Promise<number> {
  const started = Date.now()
  for (;;) {
    const now = Date.now()
    const wait = leaseWait(readLeaseLedger(ledger).entries, now)
    if (wait <= 0 || now - started >= LEASE_MAX_WAIT_MS) {
      const waited = now - started
      if (waited > 0) appendFileSync(ledger, `${JSON.stringify({ at: now, paced: waited })}\n`)
      return waited
    }
    await new Promise((resolveWait) => setTimeout(resolveWait, Math.min(wait, LEASE_MAX_WAIT_MS - (now - started))))
  }
}

/** Sets the timeout of a case that needs more than the default, keeping the
 * time the run waited for leases before it started. */
export function setCaseTimeout(testInfo: TestInfo, timeout: number): void {
  const paced = Number(
    testInfo.annotations.find((annotation) => annotation.type === LEASE_PACING_ANNOTATION)?.description ?? 0,
  )
  testInfo.setTimeout(timeout + paced)
}

/** Notes how long a switch of the editor to another document took, from the
 * click in the sidebar until the surface names the document: in the case's
 * annotations and in the run's record, whose report line gives the median
 * and the highest (`document-switch.mjs`). */
export function noteDocumentSwitch(testInfo: TestInfo, milliseconds: number): void {
  testInfo.annotations.push({ type: DOCUMENT_SWITCH_ANNOTATION, description: String(milliseconds) })
  recordDocumentSwitch(reportDirectory(testInfo.project.outputDir), milliseconds)
}

async function assertDistinctAuthenticatedActors(
  ownerContext: BrowserContext,
  collaboratorContext: BrowserContext,
  stack: CollaborationE2EStack,
): Promise<void> {
  const [ownerResponse, collaboratorResponse] = await Promise.all([
    ownerContext.request.get('/api/auth/session'),
    collaboratorContext.request.get('/api/auth/session'),
  ])
  if (ownerResponse.status() !== 200 || collaboratorResponse.status() !== 200) {
    throw new Error('Collaboration fixture identities are not authenticated.')
  }
  const [ownerSession, collaboratorSession] = await Promise.all([
    ownerResponse.json() as Promise<{ user?: { id?: unknown } }>,
    collaboratorResponse.json() as Promise<{ user?: { id?: unknown } }>,
  ])
  const ownerId = ownerSession.user?.id
  const collaboratorId = collaboratorSession.user?.id
  if (
    typeof ownerId !== 'string'
    || typeof collaboratorId !== 'string'
    || ownerId !== stack.owner.userId
    || collaboratorId !== stack.collaborator.userId
    || ownerId === collaboratorId
  ) {
    throw new Error(
      'Collaboration fixture storage states do not match two distinct declared identities.',
    )
  }
}
