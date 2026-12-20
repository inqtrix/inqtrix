// Fresh local-owner live engine (profile: owner-setup).
//
// Drives exactly one explicitly selected browser against an externally
// prepared empty local-auth stack. The stack lifecycle stays outside this
// engine so raw Compose remains the canonical operator boundary. Evidence is
// limited to masked screenshots and structural request metadata: auth bodies,
// cookies, CSRF values, and passwords are never persisted.

import { chmod, mkdir, rename, writeFile } from 'node:fs/promises'
import { join } from 'node:path'

import { chromium, firefox, webkit } from '@playwright/test'

import { createScenarioBook, writeScenarioSidecar } from '../../tests/verification/fixtures/scenario-sidecar.mjs'
import {
  assertVerificationRunId,
} from '../../tests/verification/fixtures/run-scope.mjs'
import { httpsErrorsIgnored } from '../../tests/verification/fixtures/https-errors.mjs'

const baseURL = process.env.INQTRIX_E2E_BASE_URL ?? 'http://localhost:8080'
const ownerEmail = requiredEnvironment('INQTRIX_E2E_ADMIN_EMAIL')
const ownerPassword = requiredEnvironment('INQTRIX_E2E_ADMIN_PASSWORD')
const userEmail = requiredEnvironment('INQTRIX_E2E_TESTER_EMAIL')
const userPassword = requiredEnvironment('INQTRIX_E2E_USER_PASSWORD')
const browserTarget = requiredBrowserTarget(
  requiredEnvironment('INQTRIX_VERIFICATION_BROWSER_TARGET'),
)
const runId = assertVerificationRunId(
  requiredEnvironment('INQTRIX_VERIFICATION_RUN_ID'),
)
const reportDirectory = requiredEnvironment('INQTRIX_VERIFICATION_REPORT_DIR')
const screenshotDirectory = join(reportDirectory, 'screenshots')
const ignoreHTTPSErrors = httpsErrorsIgnored()

const BROWSER_TYPES = { chromium, firefox, webkit }
const SCENARIOS = [
  'auth.owner-setup-visible',
  'auth.initial-server-mutation',
  'auth.admin-user-create',
  'auth.pointer-logout',
  'auth.console-network-clean',
]
// Same rule as the other engines: an unmeasured scenario is not run. The
// steps run in the order of SCENARIOS, so the step that broke is the first
// that has not passed; the catch below marks it failed with the reason, and
// the steps after it stay not run.
const verdicts = createScenarioBook(SCENARIOS)
const STEPS = SCENARIOS.filter((id) => id !== 'auth.console-network-clean')
const consoleErrors = []
const consoleWarnings = []
const networkFindings = []
const requestFailures = []
const routeSummary = new Map()
const sensitiveValues = [ownerEmail, ownerPassword, userEmail, userPassword]

let browser
let context
let page
let logoutInitiatedByPointer = false
let logoutRequestCount = 0
let exitCode = 1

try {
  progress(`Browser starten: ${browserTarget}`)
  await mkdir(screenshotDirectory, { recursive: true, mode: 0o700 })
  await chmod(screenshotDirectory, 0o700)
  browser = await BROWSER_TYPES[browserTarget].launch({ headless: true })
  context = await browser.newContext({
    ignoreHTTPSErrors,
    locale: 'de-DE',
    viewport: { height: 900, width: 1_440 },
  })
  page = await context.newPage()
  installObservers(page)

  progress('Frische Ersteinrichtung verankern')
  await page.goto(baseURL, { waitUntil: 'domcontentloaded' })
  // Account pages open in English until a language is chosen; the engine
  // chooses German on the setup screen itself.
  const setupDialog = page.getByRole('dialog', {
    name: /^(Owner-Konto anlegen|Create the owner account)$/,
  })
  await setupDialog.waitFor({ state: 'visible', timeout: 30_000 })
  await setupDialog.getByRole('button', { name: 'DE', exact: true }).click()
  await captureScreenshot('01-owner-setup-empty.png')

  await setupDialog.locator('#owner-email').fill(ownerEmail)
  await setupDialog.locator('#owner-display-name').fill('Level 3 Owner')
  await setupDialog.locator('#owner-password').fill(ownerPassword)
  await setupDialog.locator('#owner-confirm').fill(ownerPassword)

  const setupResponsePromise = waitForResponse('POST', '/api/setup/owner', 30_000)
  const initialMutationPromise = waitForResponse(
    'PUT',
    '/v1/assets/default-sections',
    60_000,
  )
  await setupDialog.locator('button[type="submit"]').click()
  const setupResponse = await setupResponsePromise
  assert(
    setupResponse.status() === 201,
    `Owner setup returned HTTP ${setupResponse.status()}.`,
  )

  await setupDialog.waitFor({ state: 'hidden', timeout: 30_000 })
  const accountTrigger = page.locator('[data-account-trigger]:visible')
  await accountTrigger.waitFor({ state: 'visible', timeout: 30_000 })
  verdicts.pass('auth.owner-setup-visible')

  const initialMutation = await initialMutationPromise
  assert(
    initialMutation.status() === 200,
    `Initial project mutation returned HTTP ${initialMutation.status()}.`,
  )
  assert(
    await visibleCount(page.getByText('Server-Synchronisierung fehlgeschlagen')) === 0,
    'The frame reports a failed project synchronization.',
  )
  verdicts.pass('auth.initial-server-mutation')
  await captureScreenshot('02-owner-shell-synchronized.png')

  progress('Echte-Daten- und Benutzerverwaltung pruefen')
  const settingsWindow = await openFromAccountMenu(/^Einstellungen\b/, /^Einstellungen\b/)
  await settingsWindow.locator('[data-settings-entry="general"]').click()
  const demoSwitch = settingsWindow.getByRole('switch', { name: 'Demo-Modus' })
  await demoSwitch.waitFor({ state: 'visible' })
  assert(
    await demoSwitch.getAttribute('aria-checked') === 'false',
    'Demo mode is unexpectedly enabled in the live owner flow.',
  )
  await settingsWindow.locator('[data-settings-data]')
    .getByText('Echte Daten', { exact: true })
    .waitFor({ state: 'visible' })
  await captureScreenshot('03-settings-real-data.png')
  await page.keyboard.press('Escape')
  await settingsWindow.waitFor({ state: 'hidden', timeout: 20_000 })

  const adminWindow = await openFromAccountMenu('Admin', /^Admin\b/)
  await adminWindow.locator('[data-settings-entry="admin-users"]').click()
  await adminWindow.getByRole('heading', { exact: true, level: 2, name: 'Benutzer' })
    .waitFor({ state: 'visible', timeout: 20_000 })
  await page.getByRole('button', { exact: true, name: 'Benutzer anlegen' })
    .click()

  const createDialog = page.getByRole('dialog', {
    name: 'Lokalen Benutzer anlegen',
  })
  await createDialog.waitFor({ state: 'visible' })
  await createDialog.locator('#admin-create-email').fill(userEmail)
  await createDialog.locator('#admin-create-name').fill('Level 3 User')
  await createDialog.locator('#admin-create-password').fill(userPassword)
  const createResponsePromise = waitForResponse('POST', '/v1/admin/users', 30_000)
  await createDialog.getByRole('button', { exact: true, name: 'Anlegen' }).click()
  const createResponse = await createResponsePromise
  assert(
    createResponse.status() === 201,
    `Admin user creation returned HTTP ${createResponse.status()}.`,
  )

  const createdDialog = page.getByRole('dialog', { name: 'Benutzer angelegt' })
  await createdDialog.waitFor({ state: 'visible' })
  await captureScreenshot(
    '04-admin-user-created-masked.png',
    [createdDialog.locator('code')],
  )
  await createdDialog
    .getByRole('button', { exact: true, name: 'Fertig' })
    .filter({ hasText: 'Fertig' })
    .click()
  const createdRow = page.getByRole('row').filter({ hasText: userEmail })
  await createdRow.waitFor({ state: 'visible', timeout: 20_000 })
  await createdRow.getByText('Aktiv', { exact: true }).waitFor({ state: 'visible' })
  verdicts.pass('auth.admin-user-create')
  await captureScreenshot('05-admin-user-table.png')

  progress('Pointer-Logout und Sitzungsende pruefen')
  await page.keyboard.press('Escape')
  await adminWindow.waitFor({ state: 'hidden', timeout: 20_000 })
  await pointerClick(accountTrigger)
  const profileMenu = page.getByRole('menu')
  await profileMenu.waitFor({ state: 'visible' })
  assert(
    await visibleCount(page.getByRole('tooltip')) === 0,
    'A tooltip overlays the open profile menu.',
  )
  const logoutItem = profileMenu.getByRole('menuitem', {
    exact: true,
    name: 'Abmelden',
  })
  await logoutItem.waitFor({ state: 'visible' })
  await captureScreenshot('06-profile-menu-pointer.png')

  const logoutResponsePromise = waitForResponse('POST', '/api/auth/logout', 30_000)
  logoutInitiatedByPointer = true
  await pointerClick(logoutItem)
  const logoutResponse = await logoutResponsePromise
  assert(
    logoutResponse.status() === 200,
    `Logout returned HTTP ${logoutResponse.status()}.`,
  )
  await page.getByRole('heading', { exact: true, name: 'Willkommen bei Inqtrix' })
    .waitFor({ state: 'visible', timeout: 30_000 })
  assert(logoutRequestCount === 1, 'Pointer logout did not send exactly one request.')
  // The signed-out page keeps the frame behind it, inert; what counts is
  // that no account trigger a person can reach remains.
  assert(
    await page.locator('[data-account-trigger]').evaluateAll((triggers) => triggers
      .filter((trigger) => !trigger.closest('[inert], [aria-hidden="true"]')).length) === 0,
    'An account trigger a person can reach remains after logout.',
  )
  assert(
    await page.getByRole('heading', { exact: true, name: 'Owner-Konto anlegen' }).count() === 0,
    'Logout incorrectly returned to first-owner setup.',
  )
  const sessionState = await page.evaluate(async () => {
    const response = await fetch('/api/auth/session')
    if (!response.ok) return { authenticated: null, status: response.status }
    const payload = await response.json()
    return {
      authenticated: payload?.authenticated === true,
      status: response.status,
    }
  })
  assert(
    sessionState.status === 200 && sessionState.authenticated === false,
    'The server still reports an authenticated session after logout.',
  )
  verdicts.pass('auth.pointer-logout')
  await captureScreenshot('07-logout-anonymous.png')

} catch (error) {
  const message = sanitize(error instanceof Error ? error.message : error)
  progress(`Engine-Fehler: ${message}`)
  const broken = STEPS.find((id) => verdicts.status(id) === 'not_run')
  if (broken) verdicts.fail(broken, message)
} finally {
  const classifiedConsole = classifyConsoleErrors()
  const classifiedWarnings = classifyConsoleWarnings()
  const classifiedRequestFailures = classifyRequestFailures()
  const hygieneFindings = [
    ...classifiedConsole.actionable,
    ...classifiedWarnings.actionable,
    ...classifiedRequestFailures.actionable,
    ...networkFindings,
  ]
  if (hygieneFindings.length === 0) verdicts.pass('auth.console-network-clean')
  else verdicts.fail('auth.console-network-clean', `${hygieneFindings.length} console or network findings`)
  if (hygieneFindings.length > 0) {
    progress(`Konsole/Netzwerk nicht sauber (${hygieneFindings.length} Befunde)`)
  }
  await writeStructuralEvidence().catch(() => undefined)
  exitCode = verdicts.allPassed() ? 0 : 1
  try {
    await writeScenarioSidecar(verdicts.entries())
  } catch (error) {
    exitCode = 1
    progress(`Ergebnisdatei nicht geschrieben: ${sanitize(error instanceof Error ? error.message : error)}`)
  }
  await context?.close().catch(() => undefined)
  await browser?.close().catch(() => undefined)
}

process.exit(exitCode)

function installObservers(activePage) {
  activePage.on('console', (message) => {
    if (message.type() === 'error') {
      consoleErrors.push(`console:${sanitize(message.text())}`)
    } else if (message.type() === 'warning') {
      consoleWarnings.push({
        duringPointerLogout: logoutInitiatedByPointer,
        text: sanitize(message.text()),
      })
    }
  })
  activePage.on('pageerror', (error) => {
    consoleErrors.push(`pageerror:${sanitize(error.message)}`)
  })
  activePage.on('requestfailed', (request) => {
    const failure = request.failure()?.errorText ?? 'failed'
    const path = safePath(request.url())
    requestFailures.push({
      failure: sanitize(failure),
      method: request.method(),
      path,
    })
  })
  activePage.on('response', (response) => {
    const request = response.request()
    const path = safePath(response.url())
    const key = `${request.method()} ${path} ${response.status()}`
    if (isEvidenceRoute(path)) {
      routeSummary.set(key, (routeSummary.get(key) ?? 0) + 1)
    }
    if (request.method() === 'POST' && path === '/api/auth/logout') {
      logoutRequestCount += 1
    }
    const expectedPreferenceAbsence = (
      request.method() === 'GET'
      && path === '/v1/account/preferences'
      && response.status() === 404
    )
    if (response.status() >= 400 && !expectedPreferenceAbsence) {
      networkFindings.push(`http:${response.status()}:${request.method()}:${path}`)
    }
  })
}

function waitForResponse(method, path, timeout) {
  return page.waitForResponse(
    (response) => {
      const request = response.request()
      return request.method() === method && safePath(response.url()) === path
    },
    { timeout },
  )
}

async function pointerClick(locator) {
  await locator.scrollIntoViewIfNeeded()
  const box = await locator.boundingBox()
  assert(box && box.width > 0 && box.height > 0, 'Pointer target has no visible box.')
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.click(box.x + box.width / 2, box.y + box.height / 2)
}

/** Opens a window from the account menu: the trigger, the entry, and the
 * window named, once the menu has gone. */
async function openFromAccountMenu(entry, windowName) {
  await pointerClick(page.locator('[data-account-trigger]:visible'))
  const menu = page.getByRole('menu')
  await menu.waitFor({ state: 'visible' })
  await menu.getByRole('menuitem', typeof entry === 'string'
    ? { exact: true, name: entry }
    : { name: entry }).click()
  await menu.waitFor({ state: 'hidden' })
  const opened = page.getByRole('dialog', { name: windowName })
  await opened.waitFor({ state: 'visible', timeout: 20_000 })
  return opened
}

async function visibleCount(locator) {
  let count = 0
  for (const candidate of await locator.all()) {
    if (await candidate.isVisible()) count += 1
  }
  return count
}

async function captureScreenshot(name, additionalMasks = []) {
  const path = join(screenshotDirectory, name)
  const masks = [
    page.getByText(ownerEmail, { exact: true }),
    page.getByText(userEmail, { exact: true }),
    ...additionalMasks,
  ]
  await page.screenshot({
    animations: 'disabled',
    fullPage: true,
    mask: masks,
    maskColor: '#20242b',
    path,
  })
  await chmod(path, 0o600)
}

async function writeStructuralEvidence() {
  const classifiedConsole = classifyConsoleErrors()
  const classifiedWarnings = classifyConsoleWarnings()
  const classifiedRequestFailures = classifyRequestFailures()
  const path = join(reportDirectory, 'owner-setup-evidence.json')
  const temporaryPath = `${path}.tmp`
  const payload = `${JSON.stringify({
    browser: browserTarget,
    consoleErrors: classifiedConsole.actionable.map(sanitize),
    consoleWarnings: classifiedWarnings.actionable.map(sanitize),
    explainedConsoleErrors: classifiedConsole.explained,
    explainedConsoleWarnings: classifiedWarnings.explained,
    explainedNetworkFailures: classifiedRequestFailures.explained,
    logoutRequestCount,
    networkFindings: [
      ...networkFindings,
      ...classifiedRequestFailures.actionable,
    ].map(sanitize),
    routes: Object.fromEntries([...routeSummary.entries()].sort()),
    runId,
    schemaVersion: 1,
  }, null, 2)}\n`
  await writeFile(temporaryPath, payload, { encoding: 'utf8', mode: 0o600 })
  await rename(temporaryPath, path)
  await chmod(path, 0o600)
}

function isEvidenceRoute(path) {
  return [
    '/api/auth/config',
    '/api/auth/logout',
    '/api/auth/session',
    '/api/setup/owner',
    '/v1/account/preferences',
    '/v1/admin/users',
    '/v1/assets/default-sections',
    '/v1/user/events',
  ].includes(path)
}

function classifyConsoleErrors() {
  let expectedPreferenceAbsence = routeSummary.get(
    'GET /v1/account/preferences 404',
  ) ?? 0
  let explained = 0
  const actionable = []
  for (const finding of consoleErrors) {
    if (
      expectedPreferenceAbsence > 0
      && finding === 'console:Failed to load resource: the server responded with a status of 404 (Not Found)'
    ) {
      expectedPreferenceAbsence -= 1
      explained += 1
    } else {
      actionable.push(finding)
    }
  }
  return { actionable, explained }
}

function classifyConsoleWarnings() {
  const logoutStreamTerminationIsAnchored = (
    verdicts.status('auth.pointer-logout') === 'passed'
    && logoutRequestCount === 1
    && (routeSummary.get('POST /api/auth/logout 200') ?? 0) === 1
    && (routeSummary.get('GET /v1/user/events 200') ?? 0) >= 1
  )
  let expectedLogoutStreamWarning = logoutStreamTerminationIsAnchored ? 1 : 0
  let explained = 0
  const actionable = []
  for (const warning of consoleWarnings) {
    if (
      expectedLogoutStreamWarning > 0
      && warning.duringPointerLogout
      && warning.text.startsWith('User invalidation stream failed; reconnecting.')
    ) {
      expectedLogoutStreamWarning -= 1
      explained += 1
    } else {
      actionable.push(warning.text)
    }
  }
  return { actionable, explained }
}

function classifyRequestFailures() {
  let explained = 0
  const actionable = []
  for (const failure of requestFailures) {
    const normalized = failure.failure.toLowerCase()
    const expectedReadCancellation = (
      failure.method === 'GET'
      && (normalized.includes('aborted') || normalized.includes('cancelled'))
    )
    if (expectedReadCancellation) {
      explained += 1
    } else {
      actionable.push(
        `requestfailed:${failure.failure}:${failure.method}:${failure.path}`,
      )
    }
  }
  return { actionable, explained }
}

function safePath(value) {
  try {
    return new URL(value).pathname
  } catch {
    return '[invalid-path]'
  }
}

function requiredEnvironment(name) {
  const value = process.env[name]?.trim()
  if (!value) throw new Error(`${name} is required.`)
  return value
}

function requiredBrowserTarget(value) {
  if (value !== 'chromium' && value !== 'firefox' && value !== 'webkit') {
    throw new Error('The browser target must be chromium, firefox, or webkit.')
  }
  return value
}

function assert(condition, message) {
  if (!condition) throw new Error(message)
}

function progress(message) {
  console.log(`[owner-setup-live] ${sanitize(message)}`)
}

function sanitize(value) {
  let output = String(value)
    .replaceAll(/https?:\/\/\S+/g, '[url]')
    .replaceAll(/[A-Z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Z0-9-]+(?:\.[A-Z0-9-]+)+/gi, '[email]')
    .replaceAll(/\b[0-9a-f]{8}-[0-9a-f-]{27,}\b/gi, '[id]')
  for (const sensitive of sensitiveValues) {
    output = output.replaceAll(sensitive, '[redacted]')
  }
  return output.slice(0, 400)
}
