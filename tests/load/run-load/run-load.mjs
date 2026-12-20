/**
 * The run-load engine: many signed-in users against a running stack whose models
 * are the provider stand-in, driven the way the surface drives the API.
 *
 * One Node process, plain fetch, no browser. The stack's lifecycle belongs to the
 * caller; this engine starts nothing. It proves first that the target is wired to
 * the stand-in, because a mistaken target would send the whole load to paid
 * providers. Started by the verification orchestrator as profile `run-load`.
 *
 * Logs and the report carry counts, durations and route names. A question, an
 * answer, an address or a request text never leaves this process.
 */

import { spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { setMaxListeners } from 'node:events'
import { chmod, readFile, readdir, rename, writeFile } from 'node:fs/promises'
import { networkInterfaces } from 'node:os'
import { resolve } from 'node:path'
import { monitorEventLoopDelay, performance } from 'node:perf_hooks'
import process from 'node:process'
import { createInterface } from 'node:readline'
import { setTimeout as delay } from 'node:timers/promises'
import { fileURLToPath } from 'node:url'

import { eraseTemporaryUser } from '../../verification/fixtures/accounts.mjs'
import { fetchActorJson } from '../../verification/fixtures/api.mjs'
import { attemptCleanup } from '../../verification/fixtures/cleanup-step.mjs'
import { runContainerControlCommand } from '../../verification/fixtures/container-control.mjs'
import { VerificationLifecycleClient } from '../../verification/fixtures/lifecycle-client.mjs'
import { normalizeLoadSmokeBaseURL } from '../../verification/fixtures/load-smoke.mjs'
import { assertVerificationRunId } from '../../verification/fixtures/run-scope.mjs'
import { writeScenarioSidecar } from '../../verification/fixtures/scenario-sidecar.mjs'
import {
  HELD_RUNS_POLL_SECONDS,
  HELD_RUNS_WAIT_BEYOND_SECONDS,
  LIVE_WAKES_BACK,
  LIVE_WAKES_LOST,
  NOT_MEASURED,
  POSTGRES_CHECKPOINT_BLOBS_SQL,
  POSTGRES_CHECKPOINT_TABLES_SQL,
  POSTGRES_CHECKPOINT_WRITES_SQL,
  POSTGRES_RUN_EVENTS_SQL,
  POSTGRES_SAMPLE_SQL,
  RESIDUE_TABLES,
  REVOCATION_PROBE,
  SCENARIO,
  STAGE_NAMES,
  STREAM_LIVE_MARKER,
  TERMINAL_EVENT_TYPES,
  WAKE_STREAM,
  createBundledSubscriptions,
  createMetrics,
  hasLivePromises,
  judgeLivePromises,
  liveReadReadings,
  loadPicture,
  parseWakeStreamLength,
  planRevocationProbe,
  readyToRevoke,
  revocationReading,
  runViewerPlan,
  setupFingerprint,
  stageAccounts,
  reloadWaveWidth,
  accountBelongsToPrefix,
  accountEmail,
  applyRunEvent,
  buildDirectChatRequest,
  buildMixTable,
  buildReport,
  buildRunRequest,
  cancelSpread,
  clarificationAnswerBody,
  createCountGauge,
  createPhaseGauges,
  createPhasedMetrics,
  createRng,
  createRunState,
  createSerialQueue,
  createSseParser,
  cutRunRecord,
  deliveryAccount,
  describeFailure,
  desiredActiveRoots,
  combinedCoverage,
  fairnessPlan,
  fairnessWindow,
  judgeFairness,
  faultNamed,
  frameKind,
  findForbiddenContent,
  foldWorkerLog,
  formatSummaryLine,
  heldRunsOutcomeSql,
  heldRunsSql,
  isLocalHostname,
  judgeBaseline,
  judgeLoadApplied,
  judgeValkeyLossWorkerStop,
  judgeValkeyRestart,
  judgeWorkerStop,
  judgeResidue,
  leaseRenewalReadings,
  lostRuns,
  judgeConnectionBudget,
  judgeScenarios,
  eventFlushReadings,
  answerForwardingReadings,
  liveWakesHeard,
  loopReadings,
  mapLimit,
  networkAddresses,
  nextArrivalSeconds,
  normalizeBaseline,
  normalizeEndpoint,
  numberedQuestion,
  numericSettingsScript,
  parseCgroupStats,
  parseNumericSettings,
  parseSetCookie,
  phaseOverruns,
  parseValkeyCommands,
  planNextRun,
  portOfUrl,
  projectContainers,
  refreshPaths,
  residueSql,
  runDataSql,
  sessionIdFor,
  standInCoverage,
  statementsPerService,
  stillHeldSql,
  streamDropsOf,
  takeoverSummary,
  thinkSeconds,
  unknownDegradedMessages,
  validateConfig,
  VALKEY_LOSS_WORKER_STOP,
  VALKEY_RESTART,
  WORKER_LOG,
  WORKER_STOP,
  wiringCheckScript,
} from './run-load-lib.mjs'

const PHASES = ['provision', 'rest', 'idle', 'ramp', 'plateau', 'decay', 'cancel_probe', 'cleanup']
const REPOSITORY_ROOT = fileURLToPath(new URL('../../..', import.meta.url))
const SCENARIOS_PATH = fileURLToPath(new URL('./scenarios.json', import.meta.url))
const WINDOW_POST = [
  'import os,sys,urllib.request',
  'path=sys.argv[1]',
  'port=os.environ.get("INQTRIX_MOCK_PORT","9300") if path.startswith("/admin/") else "9400"',
  'req=urllib.request.Request("http://127.0.0.1:"+port+path,sys.argv[2].encode(),{"Content-Type":"application/json"})',
  'print(urllib.request.urlopen(req,timeout=5).read().decode())',
].join(';')
const STAND_IN_GET = "import os,sys,urllib.request;print(urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('INQTRIX_MOCK_PORT','9300')+sys.argv[1],timeout=5).read().decode())"
const PROBE_GET = "import urllib.request;print(urllib.request.urlopen('http://127.0.0.1:9400/probes',timeout=3).read().decode())"
const CGROUP_READ = "grep -E '^anon ' /sys/fs/cgroup/memory.stat; cat /sys/fs/cgroup/pids.current; grep usage_usec /sys/fs/cgroup/cpu.stat"
// The broker's command count and the length of the wake stream; the password stays in the container's shell.
const VALKEY_READ = [
  'cli="$(command -v valkey-cli || command -v redis-cli)"',
  'export REDISCLI_AUTH="$INQTRIX_VALKEY_PASSWORD"',
  '"$cli" INFO stats',
  `printf 'live_wakes_length:%s\\n' "$("$cli" XLEN ${WAKE_STREAM})"`,
].join('; ')
const PSQL_START = 'psql -X -q -At -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
const PSQL_OPTIONS = 'PGOPTIONS=-c default_transaction_read_only=on -c statement_timeout=120000 -c application_name=run-load-sampler'
const EXEC_TIMEOUT_MS = 15_000
const PSQL_TIMEOUT_MS = 150_000
const INDEXING_POLL_MS = 1_000
const DELETION_TIMEOUT_MS = 120_000
const DELETION_POLL_MS = 500
const LOOP_RESOLUTION_MS = 20

/** A reason to stop that is safe to write down, because this module spelled it. */
class RunLoadStop extends Error {
  constructor(reason) {
    super(reason)
    this.name = 'RunLoadStop'
    this.reason = reason
  }
}

function requiredEnvironment(name) {
  const value = process.env[name]?.trim()
  if (!value) throw new Error(`${name} is required.`)
  return value
}

function progress(message) {
  process.stderr.write(`[run-load] ${message}\n`)
}

function failureKind(error) {
  return typeof error?.cause?.code === 'string'
    ? error.cause.code
    : typeof error?.name === 'string'
      ? error.name
      : 'Error'
}

function parseJson(text) {
  try {
    return JSON.parse(text)
  } catch {
    return null
  }
}

// ------------------------------------------------------------------ HTTP session

/** One browser's cookies and identity, and the headers its page would send. */
class HttpSession {
  #cookies = new Map()

  constructor({ baseURL, label, metrics, requestTimeoutMs }) {
    this.baseURL = baseURL
    this.csrf = null
    this.hostname = new URL(baseURL).hostname
    this.label = label
    this.metrics = metrics
    this.requestTimeoutMs = requestTimeoutMs
    this.user = null
    this.workspaceId = null
  }

  #remember(response) {
    for (const header of response.headers.getSetCookie()) {
      const cookie = parseSetCookie(header, this.hostname)
      if (!cookie) continue
      if (cookie.deleted) this.#cookies.delete(cookie.name)
      else this.#cookies.set(cookie.name, cookie)
    }
  }

  pageHeaders(method, options = {}) {
    const headers = { accept: options.accept ?? 'application/json' }
    if (this.user?.id) headers['X-Inqtrix-Expected-User-Id'] = this.user.id
    const workspace = options.workspaceHeader ?? this.workspaceId
    if (workspace) headers['X-Inqtrix-Workspace-Id'] = workspace
    if (!['GET', 'HEAD'].includes(method) && this.csrf) headers['X-CSRF-Token'] = this.csrf
    if (options.lastEventId) headers['Last-Event-ID'] = options.lastEventId
    return headers
  }

  async rawFetch(method, path, { body, headers, signal }) {
    const sent = { ...headers }
    if (this.#cookies.size > 0) {
      sent.cookie = [...this.#cookies.values()]
        .map((cookie) => `${cookie.name}=${cookie.value}`)
        .join('; ')
    }
    if (body !== undefined) sent['content-type'] = 'application/json'
    const response = await fetch(`${this.baseURL}${path}`, {
      body: body === undefined ? undefined : JSON.stringify(body),
      headers: sent,
      method,
      redirect: 'manual',
      signal,
    })
    this.#remember(response)
    return response
  }

  /** A request measured until its whole body has arrived. */
  async request(method, path, options = {}) {
    const key = normalizeEndpoint(method, path)
    const started = performance.now()
    const signals = [AbortSignal.timeout(this.requestTimeoutMs)]
    if (options.signal) signals.push(options.signal)
    try {
      const response = await this.rawFetch(method, path, {
        body: options.body,
        headers: this.pageHeaders(method, options),
        signal: AbortSignal.any(signals),
      })
      const text = await response.text()
      const elapsed = performance.now() - started
      this.metrics.recordRequest(key, elapsed, response.status)
      if (options.group) this.metrics.recordGroup(options.group, elapsed)
      return { bytes: Buffer.byteLength(text), json: () => parseJson(text), ok: response.ok, status: response.status }
    } catch (error) {
      if (!options.signal?.aborted) this.metrics.recordRequestError(key, failureKind(error))
      throw error
    }
  }

  /** A stream measured up to its headers; the caller reads the body. */
  async openStream(method, path, options = {}) {
    const key = normalizeEndpoint(method, path)
    const started = performance.now()
    try {
      const response = await this.rawFetch(method, path, {
        body: options.body,
        headers: this.pageHeaders(method, { ...options, accept: 'text/event-stream' }),
        signal: options.signal,
      })
      const elapsed = performance.now() - started
      this.metrics.recordRequest(key, elapsed, response.status)
      if (options.group) this.metrics.recordGroup(options.group, elapsed)
      return response
    } catch (error) {
      if (!options.signal?.aborted) this.metrics.recordRequestError(key, failureKind(error))
      throw error
    }
  }

  /** The stored-session form the orchestrator signs out with after an interruption. */
  async storageState({ path }) {
    await writeFile(path, `${JSON.stringify({
      cookies: [...this.#cookies.values()].map(({ deleted: _deleted, ...cookie }) => cookie),
      origins: [],
    })}\n`, { encoding: 'utf8', mode: 0o600 })
  }

  /** Sign in as the surface does; a new account adopts a workspace on its first read. */
  async signIn({ email, password, runId }) {
    const login = await this.request('POST', '/api/auth/login/local', { body: { email, password } })
    if (login.status !== 200) throw new Error(`${this.label} login returned HTTP ${login.status}.`)
    let answer = await this.request('GET', '/api/auth/session')
    if (answer.status !== 200) {
      throw new Error(`${this.label} session lookup returned HTTP ${answer.status}.`)
    }
    let session = answer.json()
    if (!session?.project_namespace) {
      const candidate = `e2e-${runId}-${this.label}`
        .toLowerCase()
        .replaceAll(/[^a-z0-9_-]+/g, '-')
        .slice(0, 80)
      answer = await this.request('GET', '/api/auth/session', { workspaceHeader: candidate })
      if (answer.status !== 200) {
        throw new Error(`${this.label} workspace adoption returned HTTP ${answer.status}.`)
      }
      session = answer.json()
    }
    if (
      typeof session?.csrf_token !== 'string'
      || !session.csrf_token
      || typeof session?.user?.id !== 'string'
      || typeof session?.project_namespace !== 'string'
      || !session.project_namespace
    ) throw new Error(`${this.label} session is incomplete.`)
    this.csrf = session.csrf_token
    this.user = { id: session.user.id }
    this.workspaceId = session.project_namespace
  }
}

/** The actor the shared fixtures expect, over this session and its measurements. */
function actorOf(session, email) {
  return {
    context: {
      request: {
        fetch: async (path, options) => {
          const key = normalizeEndpoint(options.method, path)
          const started = performance.now()
          try {
            const response = await session.rawFetch(options.method, path, {
              body: options.data,
              headers: options.headers,
              signal: AbortSignal.timeout(session.requestTimeoutMs),
            })
            const text = await response.text()
            session.metrics.recordRequest(key, performance.now() - started, response.status)
            return { status: () => response.status, text: async () => text }
          } catch (error) {
            session.metrics.recordRequestError(key, failureKind(error))
            throw error
          }
        },
      },
    },
    csrf: session.csrf,
    email,
    label: session.label,
    user: session.user,
    workspaceId: session.workspaceId,
  }
}

/**
 * The orchestrator's ledger rewrites one file per call and takes one call at a
 * time, while the accounts and collections are provisioned side by side.
 */
function oneLifecycleCallAtATime(lifecycle) {
  const inTurn = createSerialQueue()
  return {
    close: () => lifecycle.close(),
    complete: (handle) => inTurn(() => lifecycle.complete(handle)),
    completeSession: (session) => inTurn(() => lifecycle.completeSession(session)),
    register: (resource) => inTurn(() => lifecycle.register(resource)),
    registerSession: (context, label) => inTurn(() => lifecycle.registerSession(context, label)),
  }
}

// ------------------------------------------------------------------ database session

/** One long-lived read-only psql session: a sampler opens no connection per reading. */
class PsqlSession {
  #child = null
  #onLine = null
  #sequence = 0
  #tail = Promise.resolve()

  constructor({ command, container }) {
    this.command = command
    this.container = container
    this.restarts = 0
    this.started = false
  }

  #start() {
    if (this.started) this.restarts += 1
    this.started = true
    const child = spawn(this.command, [
      'exec',
      '--interactive',
      '--env',
      PSQL_OPTIONS,
      this.container.id,
      'sh',
      '-c',
      PSQL_START,
    ], {
      cwd: REPOSITORY_ROOT,
      env: process.env,
      shell: false,
      stdio: ['pipe', 'pipe', 'ignore'],
    })
    child.stdin.on('error', () => undefined)
    child.once('error', () => undefined)
    child.once('close', () => {
      if (this.#child === child) this.#child = null
      this.#onLine?.(null)
    })
    createInterface({ input: child.stdout, crlfDelay: Number.POSITIVE_INFINITY })
      .on('line', (line) => this.#onLine?.(line))
    this.#child = child
  }

  /** The lines of one statement, or null when the session could not answer. */
  query(sql) {
    const run = this.#tail.then(() => this.#run(sql))
    this.#tail = run.catch(() => undefined)
    return run
  }

  #run(sql) {
    if (!this.#child) this.#start()
    this.#sequence += 1
    const sentinel = `__run_load_${this.#sequence}__`
    const lines = []
    return new Promise((resolvePromise) => {
      const settle = (value) => {
        clearTimeout(timer)
        this.#onLine = null
        resolvePromise(value)
      }
      const timer = setTimeout(() => {
        this.#child?.kill('SIGKILL')
        settle(null)
      }, PSQL_TIMEOUT_MS)
      this.#onLine = (line) => {
        if (line === null) settle(null)
        else if (line === sentinel) settle(lines)
        else lines.push(line)
      }
      this.#child.stdin.write(`${sql};\n\\echo ${sentinel}\n`)
    })
  }

  async queryJson(sql) {
    const lines = await this.query(sql)
    return lines?.length ? parseJson(lines.join('\n')) : null
  }

  async queryNumber(sql) {
    const lines = await this.query(sql)
    if (!lines?.length) return null
    const value = Number(lines[0])
    return Number.isFinite(value) ? value : null
  }

  close() {
    this.#child?.stdin.end()
    this.#child = null
  }
}

// ------------------------------------------------------------------ samplers

/**
 * Counters from outside the application: Postgres, the container cgroups, the
 * broker, the stand-in and the optional probes. A value that cannot be read stays
 * `not_measured`; it never reads as zero.
 */
class Sampling {
  #errors = new Map()
  #owners = new Map()
  #stopped = false
  #timers = new Map()

  constructor({ command, config, onStandIn, project }) {
    this.command = command
    this.config = config
    this.containers = []
    this.gauges = new Map(PHASES.map((phase) => [phase, createPhaseGauges()]))
    this.onStandIn = onStandIn
    this.phase = PHASES[0]
    this.project = project
    this.psql = null
    this.replacedContainers = 0
    this.rssMax = 0
    this.seenContainers = new Map()
    this.stoppedContainers = new Set()
  }

  #countError(name) {
    this.#errors.set(name, (this.#errors.get(name) ?? 0) + 1)
  }

  #exec(container, args, timeoutMs = EXEC_TIMEOUT_MS) {
    return runContainerControlCommand(
      this.command,
      ['exec', container.id, ...args],
      REPOSITORY_ROOT,
      null,
      timeoutMs,
    )
  }

  service(name) {
    return this.containers.filter((container) => container.service === name && container.running)
  }

  async refreshContainers() {
    const inventory = await runContainerControlCommand(
      this.command,
      ['ps', '--all', '--format', 'json'],
      REPOSITORY_ROOT,
      null,
      EXEC_TIMEOUT_MS,
    ).catch(() => null)
    if (inventory?.exitCode !== 0) throw new RunLoadStop('container_inventory_unavailable')
    const rows = parseJson(inventory.stdout)
    if (!Array.isArray(rows)) throw new RunLoadStop('container_inventory_invalid')
    this.containers = projectContainers(rows, this.project)
    const fresh = []
    for (const container of this.containers) {
      const known = this.seenContainers.get(container.name)
      if (known && known !== container.id) this.replacedContainers += 1
      if (known !== container.id) fresh.push(container)
      this.seenContainers.set(container.name, container.id)
      if (!container.running) this.stoppedContainers.add(container.name)
    }
    await mapLimit(fresh, this.config.sampling.exec_concurrency, async (container) => {
      // Only the network section: the rest of an inspect holds the environment.
      const inspected = await runContainerControlCommand(
        this.command,
        ['inspect', '--format', '{{json .NetworkSettings.Networks}}', container.id],
        REPOSITORY_ROOT,
        null,
        EXEC_TIMEOUT_MS,
      ).catch(() => null)
      if (inspected?.exitCode !== 0) return
      for (const address of networkAddresses(parseJson(inspected.stdout))) {
        this.#owners.set(address, { name: container.name, service: container.service })
      }
    })
  }

  ownerOfAddress = (address) => {
    if (address === 'local') return { name: 'local', service: 'local' }
    return this.#owners.get(address) ?? { name: 'unknown', service: 'unknown' }
  }

  async wiredToStandIn(container) {
    const result = await this.#exec(
      container,
      ['sh', '-c', wiringCheckScript(this.config.stand_in)],
    ).catch(() => null)
    return result?.exitCode === 0 && result.stdout.trim() === '1'
  }

  /** The limits this stack runs under, read from the first replica of each service. */
  async numericSettings(settings) {
    const result = {}
    for (const [service, variables] of Object.entries(settings ?? {})) {
      const [container] = this.service(service)
      const read = container
        ? await this.#exec(container, ['sh', '-c', numericSettingsScript(variables)]).catch(() => null)
        : null
      result[service] = parseNumericSettings(read?.exitCode === 0 ? read.stdout : '', variables)
    }
    return result
  }

  async windowControl(path, profile = {}) {
    const provider = path === '/admin/window'
    const targets = this.service(provider ? this.config.stand_in.service : 'worker')
    if (targets.length !== (provider ? 1 : 3)) throw new RunLoadStop('unexpected_window_topology')
    return Promise.all(targets.map(async (container) => {
      const result = await this.#exec(container, ['python', '-c', WINDOW_POST, path, JSON.stringify(profile)])
      const reading = result.exitCode === 0 && parseJson(result.stdout)
      if (!reading) throw new RunLoadStop('window_control_failed')
      return reading
    }))
  }

  async standIn(path) {
    const [container] = this.service(this.config.stand_in.service)
    if (!container) return null
    const result = await this.#exec(container, ['python', '-c', STAND_IN_GET, path]).catch(() => null)
    return result?.exitCode === 0 ? parseJson(result.stdout) : null
  }

  /** The broker's command count and the length of the wake stream, or null without a reading. */
  async valkeyReading() {
    const [container] = this.service('valkey')
    if (!container) return null
    const result = await this.#exec(container, ['sh', '-c', VALKEY_READ]).catch(() => null)
    const commands = result?.exitCode === 0 ? parseValkeyCommands(result.stdout) : null
    return commands === null ? null : { commands, wake_stream_length: parseWakeStreamLength(result.stdout) }
  }

  async containerStats(container) {
    const result = await this.#exec(container, ['sh', '-c', CGROUP_READ]).catch(() => null)
    return result?.exitCode === 0 ? parseCgroupStats(result.stdout) : null
  }

  /** The probes of the API and the workers; a process without them is `not_measured`. */
  async readProbes() {
    const targets = [...this.service('api'), ...this.service('worker')]
    const readings = await mapLimit(targets, this.config.sampling.exec_concurrency, async (container) => {
      const result = await this.#exec(container, ['python', '-c', PROBE_GET]).catch(() => null)
      const values = result?.exitCode === 0 ? parseJson(result.stdout) : null
      return [container.name, { service: container.service, values: values ?? null }]
    })
    return Object.fromEntries(readings)
  }

  async startPostgres() {
    const [container] = this.service('postgres')
    if (!container) throw new RunLoadStop('postgres_not_running')
    this.psql = new PsqlSession({ command: this.command, container })
    return await this.psql.queryJson(POSTGRES_SAMPLE_SQL)
  }

  /** The counters at a phase boundary, read now instead of at the last interval. */
  async snapshot() {
    const at = Date.now() / 1000
    const [pg, runEvents, valkey, standIn, probes] = await Promise.all([
      this.psql?.queryJson(POSTGRES_SAMPLE_SQL) ?? null,
      this.psql?.queryNumber(POSTGRES_RUN_EVENTS_SQL) ?? null,
      this.valkeyReading(),
      this.standIn('/admin/stats'),
      this.readProbes(),
    ])
    return {
      at,
      answer_forwarding: answerForwardingReadings(probes),
      event_flush: eventFlushReadings(probes),
      lease_renewal: leaseRenewalReadings(probes),
      live_reads: liveReadReadings(probes),
      loop: loopReadings(probes),
      pg,
      run_events: runEvents,
      stand_in: standIn,
      statements: statementsPerService(probes),
      valkey: valkey?.commands ?? null,
      wake_stream_length: valkey?.wake_stream_length ?? null,
    }
  }

  setPhase(name) {
    this.phase = name
  }

  #gauges() {
    return this.gauges.get(this.phase)
  }

  #every(name, seconds, task) {
    const tick = async () => {
      if (this.#stopped) return
      const started = performance.now()
      try {
        await task()
      } catch {
        this.#countError(name)
      }
      if (this.#stopped) return
      const wait = Math.max(0, seconds * 1000 - (performance.now() - started))
      this.#timers.set(name, setTimeout(tick, wait))
    }
    this.#timers.set(name, setTimeout(tick, seconds * 1000))
  }

  start() {
    const { sampling } = this.config
    this.#every('postgres', sampling.postgres_seconds, async () => {
      const sample = await this.psql?.queryJson(POSTGRES_SAMPLE_SQL)
      if (!sample) throw new Error('no reading')
      this.#gauges().recordPostgres(sample, this.ownerOfAddress)
    })
    this.#every('postgres_tables', sampling.postgres_table_seconds, async () => {
      if (await this.psql?.queryNumber(POSTGRES_CHECKPOINT_TABLES_SQL) !== 2) return
      const [blobs, writes] = await Promise.all([
        this.psql?.queryNumber(POSTGRES_CHECKPOINT_BLOBS_SQL),
        this.psql?.queryNumber(POSTGRES_CHECKPOINT_WRITES_SQL),
      ])
      if (Number.isFinite(blobs) || Number.isFinite(writes)) this.#gauges().recordCheckpoint(blobs, writes)
    })
    this.#every('containers', sampling.containers_seconds, async () => {
      await this.refreshContainers()
      await mapLimit(
        this.containers.filter((container) => container.running),
        sampling.exec_concurrency,
        async (container) => {
          const stats = await this.containerStats(container)
          this.#gauges().recordContainer(container, stats, Date.now() / 1000)
        },
      )
    })
    this.#every('stand_in', sampling.stand_in_seconds, async () => {
      this.rssMax = Math.max(this.rssMax, process.memoryUsage().rss)
      const stats = await this.standIn('/admin/stats')
      if (!stats) throw new Error('no reading')
      this.#gauges().recordStandIn(stats)
      this.onStandIn?.(stats)
    })
  }

  /** Stop reading; the psql session stays open for the final counts. */
  stop() {
    this.#stopped = true
    for (const timer of this.#timers.values()) clearTimeout(timer)
  }

  facts() {
    return {
      errors: Object.fromEntries(this.#errors),
      postgres_restarts: this.psql?.restarts ?? 0,
      replaced_containers: this.replacedContainers,
      stopped_containers: [...this.stoppedContainers].sort(),
    }
  }
}

// ------------------------------------------------------------------ one tab

/**
 * One signed-in page: its first load, its user stream and the background reads. The pages of one
 * account share its browser session, its active root run and its collection.
 */
class Tab {
  constructor(engine, account) {
    this.account = account
    this.collection = null
    this.controller = new AbortController()
    setMaxListeners(0, this.controller.signal)
    this.engine = engine
    this.lastEventId = undefined
    this.open = false
    this.pendingWake = { all: false, scopes: new Set() }
    this.ready = false
    this.reconnects = 0
    this.session = account.session
    this.wakeTimer = null
  }

  get busy() {
    return this.account.busy
  }

  set busy(value) {
    this.account.busy = value
  }

  get collectionId() {
    return this.account.collectionId
  }

  get signal() {
    return this.controller.signal
  }

  /** A failed background read is counted where it happened and changes nothing here. */
  async #read(method, path) {
    const isList = this.engine.config.tab.desk_switch.includes(path)
    try {
      const answer = await this.session.request(method, path, {
        group: isList ? 'lists' : undefined,
        signal: this.signal,
      })
      if (method === 'GET' && path === '/v1/runs') this.engine.metrics.recordBytes('runs_list', answer.bytes)
    } catch {
      if (!this.signal.aborted) this.engine.metrics.count('tab_read_failures')
    }
  }

  async #loadPage(group) {
    const { config, metrics } = this.engine
    const started = performance.now()
    await mapLimit(config.page_load, config.tab.page_load_parallel, async (entry) => {
      const [method, path] = entry.split(' ')
      await this.#read(method, path)
    })
    metrics.recordGroup(group, performance.now() - started)
  }

  /** The same requests again; the stream and the timers of the open tab go on. */
  reloadPage() {
    return this.#loadPage('page_reload')
  }

  async openPage() {
    await this.#loadPage('page_load')
    this.open = true
    this.#runBackground()
  }

  #runBackground() {
    const { config, jitterRng } = this.engine
    // With bundling the account's one stream carries the user's invalidations to every page.
    if (this.account.bundle) this.account.bundle.start()
    else void this.#userStream()
    const quotaMs = config.tab.quota_poll_seconds * 1000
    void this.#every(jitterRng.between(0, quotaMs), () => quotaMs, async () => {
      await this.#read('GET', '/v1/quota/usage')
    })
    const switchMs = config.tab.desk_switch_seconds * 1000
    const jitter = config.tab.desk_switch_jitter_share
    void this.#every(
      jitterRng.between(0, switchMs),
      () => jitterRng.between(switchMs * (1 - jitter), switchMs * (1 + jitter)),
      async () => {
        await Promise.all(config.tab.desk_switch.map((path) => this.#read('GET', path)))
        this.engine.metrics.count('desk_switches')
      },
    )
  }

  async #every(firstMs, nextMs, task) {
    try {
      await delay(firstMs, undefined, { signal: this.signal })
      while (!this.signal.aborted) {
        await task()
        await delay(nextMs(), undefined, { signal: this.signal })
      }
    } catch (error) {
      if (!this.signal.aborted) {
        this.engine.metrics.count('tab_background_failures')
        progress(`A tab background task stopped: ${describeFailure(error)}`)
      }
    }
  }

  async #userStream() {
    const { config, metrics } = this.engine
    while (!this.signal.aborted) {
      try {
        const response = await this.session.openStream('GET', '/v1/user/events', {
          lastEventId: this.lastEventId,
          signal: this.signal,
        })
        if (!response.ok) {
          await response.body?.cancel()
          metrics.streamDrop('user_events', `http_${response.status}`)
          if (response.status === 401 || response.status === 403) {
            metrics.count('tabs_signed_out')
            return
          }
        } else {
          const parser = createSseParser(
            (frame) => this.onUserFrame(frame),
            { onOverflow: () => metrics.count('sse_frames_oversized') },
          )
          for await (const chunk of response.body) parser.push(chunk)
          parser.end()
          if (!this.signal.aborted) metrics.streamDrop('user_events', 'ended')
        }
      } catch (error) {
        if (this.signal.aborted) return
        metrics.streamDrop('user_events', failureKind(error))
      }
      const waitMs = Math.min(
        config.user_events.reconnect_max_seconds * 1000,
        1_000 * 2 ** Math.min(this.reconnects, 5),
      )
      this.reconnects += 1
      try {
        await delay(waitMs, undefined, { signal: this.signal })
      } catch {
        return
      }
    }
  }

  /** A frame of the user's invalidations, from this page's user stream or its account's bundled stream. */
  onUserFrame(frame) {
    const { config, metrics } = this.engine
    const { user_events: userEvents } = config
    if (!frame.event) return
    metrics.count(`user_events_${frame.event}`)
    if (frame.event === 'ready') {
      this.ready = true
      this.reconnects = 0
      this.lastEventId = frame.id ?? parseJson(frame.data)?.cursor
      if (userEvents.enabled) this.#noteWake(null)
    } else if (frame.event === 'invalidate') {
      this.lastEventId = frame.id ?? this.lastEventId
      const scope = parseJson(frame.data)?.scope
      if (!userEvents.enabled || userEvents.consumed_scopes.includes(scope)) return
      // The page confirms who it is before any list is read again.
      void this.#read('GET', userEvents.identity_probe).then(() => this.#noteWake(scope ?? null))
    } else if (frame.event === 'reset') {
      this.lastEventId = undefined
      if (!userEvents.enabled) return
      void this.#read('GET', userEvents.identity_probe).then(() => this.#noteWake(null))
    }
  }

  /** Events close together are folded into one refresh, as the page folds them. */
  #noteWake(scope) {
    if (this.signal.aborted) return
    if (scope === null) this.pendingWake.all = true
    else this.pendingWake.scopes.add(scope)
    clearTimeout(this.wakeTimer)
    this.wakeTimer = setTimeout(() => {
      const wake = this.pendingWake
      this.pendingWake = { all: false, scopes: new Set() }
      const paths = refreshPaths(wake, this.engine.config.user_events)
      void Promise.all(paths.map((path) => this.#read('GET', path)))
    }, this.engine.config.user_events.wake_debounce_ms)
  }

  close() {
    this.open = false
    clearTimeout(this.wakeTimer)
    this.controller.abort()
  }
}

// ------------------------------------------------------------------ one bundled stream per account

/**
 * With bundling, the one stream of an account for all its pages (`GET /v1/events/stream`), as the
 * desk's control tab holds it: the user's invalidations, which reach every page, and the account's
 * active runs. When its runs change it ends its connection and opens the next from the cursors, so
 * no two are ever open; a connection that dropped opens again after a pause, as the user stream does.
 */
class BundledStream {
  constructor(engine, account) {
    this.account = account
    this.attempt = null
    this.changed = false
    this.controller = new AbortController()
    setMaxListeners(0, this.controller.signal)
    this.engine = engine
    this.open = false
    this.ready = false
    this.reconnects = 0
    this.started = false
    this.subscriptions = createBundledSubscriptions()
  }

  start() {
    if (this.started) return
    this.started = true
    void this.#run()
  }

  addRun(runId) {
    if (this.subscriptions.add(runId)) this.#change()
  }

  removeRun(runId) {
    if (this.subscriptions.remove(runId)) this.#change()
  }

  /** The runs an open connection follows, each one viewer of its run. */
  get openRuns() {
    return this.open ? this.subscriptions.runs : 0
  }

  #change() {
    this.changed = true
    this.attempt?.abort()
  }

  async #run() {
    const { config, metrics } = this.engine
    while (!this.controller.signal.aborted) {
      // After a change every cursor is current: the pages missed nothing and read no list for it.
      const resumed = this.changed && this.ready
      this.changed = false
      const outcome = await this.#connect(resumed)
      if (this.controller.signal.aborted) return
      if (this.changed) continue
      metrics.streamDrop('bundled', outcome)
      if (outcome === 'http_401' || outcome === 'http_403') {
        metrics.count('tabs_signed_out', this.account.tabs.length)
        return
      }
      const waitMs = Math.min(config.user_events.reconnect_max_seconds * 1000, 1_000 * 2 ** Math.min(this.reconnects, 5))
      this.reconnects += 1
      try {
        await delay(waitMs, undefined, { signal: this.controller.signal })
      } catch {
        return
      }
    }
  }

  async #connect(resumed) {
    const { metrics } = this.engine
    const attempt = new AbortController()
    this.attempt = attempt
    try {
      const response = await this.account.session.openStream('GET', this.subscriptions.path(), {
        signal: AbortSignal.any([this.controller.signal, attempt.signal]),
      })
      if (!response.ok) {
        await response.body?.cancel()
        return `http_${response.status}`
      }
      this.account.bundledOpen += 1
      this.open = true
      metrics.recordLevel('bundled_streams_per_account', this.account.bundledOpen)
      try {
        const parser = createSseParser(
          (frame) => this.#onFrame(frame, resumed),
          { onOverflow: () => metrics.count('sse_frames_oversized') },
        )
        for await (const chunk of response.body) parser.push(chunk)
        parser.end()
        return 'ended'
      } finally {
        this.open = false
        this.account.bundledOpen -= 1
      }
    } catch (error) {
      return attempt.signal.aborted ? 'changed' : failureKind(error)
    } finally {
      this.attempt = null
    }
  }

  #onFrame(frame, resumed) {
    const stream = this.subscriptions.note(frame)
    if (!stream) return
    this.engine.metrics.count('stream_frames')
    if (stream !== 'user') return
    if (frame.event === 'ready') {
      this.reconnects = 0
      const first = !this.ready
      this.ready = true
      if (resumed && !first) return
    }
    for (const tab of this.account.tabs) tab.onUserFrame(frame)
  }

  close() {
    this.controller.abort()
  }
}

/**
 * A stream of the revocation probe whose data frames are timed on arrival. `opened` says whether it
 * got its headers, `endedAt` when it ended, and `done` resolves then.
 */
function timedStream(session, path, signal, keep = () => true) {
  const stream = { endedAt: null, frames: [], opened: false }
  stream.done = (async () => {
    try {
      const response = await session.openStream('GET', path, { signal })
      if (!response.ok) {
        await response.body?.cancel()
        return
      }
      stream.opened = true
      const parser = createSseParser((frame) => {
        if (frame.data && keep(frame)) stream.frames.push(performance.now())
      })
      for await (const chunk of response.body) parser.push(chunk)
      parser.end()
    } catch {
      // Ended by the probe or the network; the time below says when.
    } finally {
      stream.endedAt = performance.now()
    }
  })()
  return stream
}

// ------------------------------------------------------------------ one root run

/** One root run from its submit to its result, answered and followed like the surface. */
class RootRun {
  constructor(engine, tab, entry, number) {
    this.answered = new Set()
    this.childTasks = new Set()
    this.controller = new AbortController()
    this.engine = engine
    this.entry = entry
    this.firstEventSeen = false
    this.lastEventAt = 0
    this.number = number
    this.started = false
    this.state = null
    this.stopped = false
    this.submittedAt = 0
    this.tab = tab
    this.unfinished = false
    this.viewers = []
  }

  get signal() {
    return this.controller.signal
  }

  async #sleep(ms) {
    try {
      await delay(ms, undefined, { signal: this.signal })
    } catch {
      // Stopped: the caller checks the state it is waiting on.
    }
  }

  async drive() {
    const { engine, entry, tab } = this
    const { config, metrics, mix } = engine
    try {
      const keys = entry.questions
      const text = config.questions[keys[engine.questionRng.int(keys.length)]]
      const body = buildRunRequest({
        collectionId: tab.collectionId,
        question: numberedQuestion(text, this.number),
        scenario: entry,
        sessionId: sessionIdFor(entry.mode, randomUUID()),
        workspaceId: tab.session.workspaceId,
      })
      this.submittedAt = performance.now()
      engine.noteSubmit()
      const answer = await tab.session.request('POST', '/v1/runs', {
        body,
        group: 'submit',
        signal: this.signal,
      })
      if (answer.status !== 202) {
        if (this.offer) {
          const reason = answer.json()?.error?.reason
          this.offer.refusal = answer.status === 429 && reason === 'per_user_limit'
            ? (this.offer.concentratedFifth ? 'concentrated_limit' : 'per_user_limit')
            : reason === 'queue_full' ? 'queue_full' : String(answer.status)
        }
        metrics.count('runs_rejected')
        mix.rejected[entry.id] = (mix.rejected[entry.id] ?? 0) + 1
        progress(`Run refused, ${entry.id}: ${answer.status} ${answer.json()?.error?.type ?? 'without a reason'}.`)
        return
      }
      const runId = answer.json()?.run_id
      if (typeof runId !== 'string' || !runId) {
        metrics.count('runs_rejected')
        return
      }
      if (this.offer) this.offer.digest = createHash('sha256').update(runId).digest('hex')
      this.state = createRunState(runId)
      this.started = true
      metrics.count('runs_started')
      mix.started[entry.id] = (mix.started[entry.id] ?? 0) + 1
      for (const kind of runViewerPlan(engine.picture)) {
        if (kind === 'viewer') this.viewers.push(this.#view(runId))
        else if (kind === 'bundled') tab.account.bundle?.addRun(runId)
      }
      await this.#follow()
    } catch (error) {
      if (!this.signal.aborted) {
        metrics.count('run_driver_failures')
        progress(`A run driver stopped: ${describeFailure(error)}`)
      }
    } finally {
      if (this.started) await this.#finish()
      this.controller.abort()
      if (this.state) tab.account.bundle?.removeRun(this.state.runId)
      await Promise.allSettled([...this.childTasks, ...this.viewers])
      tab.busy = false
      engine.rootEnded(this)
    }
  }

  async #follow() {
    const { state } = this
    const { metrics } = this.engine
    while (!state.terminal && !this.stopped) {
      const outcome = await this.#stream()
      if (state.terminal || this.stopped || this.signal.aborted) return
      if (outcome === 'parked') {
        if (state.parked) await this.#parked()
        continue
      }
      metrics.streamDrop('run_events', outcome)
      await this.#outagePolls()
    }
  }

  /** The surface's watchdog times: a stream that stays silent is opened again. */
  async #stream() {
    const { state } = this
    const { config, metrics } = this.engine
    const { first_activity_seconds: firstSeconds, inactivity_seconds: quietSeconds } = config.transport
    const attempt = new AbortController()
    let reason = null
    let live = false
    let watchdog = null
    const arm = (seconds) => {
      clearTimeout(watchdog)
      watchdog = setTimeout(() => {
        reason = 'inactive'
        attempt.abort()
      }, seconds * 1000)
    }
    const close = (why) => {
      reason ??= why
      attempt.abort()
    }
    arm(firstSeconds)
    try {
      const query = state.lastSequence === null ? '' : `?after=${state.lastSequence}`
      metrics.count('run_streams_opened')
      const response = await this.tab.session.openStream('GET', `/v1/runs/${state.runId}/events${query}`, {
        signal: AbortSignal.any([this.signal, attempt.signal]),
      })
      if (response.status === 401 || response.status === 404) {
        await response.body?.cancel()
        state.terminal = 'unavailable'
        return 'terminal'
      }
      if (!response.ok) {
        await response.body?.cancel()
        return `http_${response.status}`
      }
      this.engine.openRunStreams += 1
      const parser = createSseParser((frame) => {
        arm(quietSeconds)
        if (frame.data) metrics.count('stream_frames')
        if (!frame.data || reason) return
        const event = parseJson(frame.data)
        if (!event) {
          metrics.count('sse_frames_unparseable')
          return
        }
        if (event.type === STREAM_LIVE_MARKER) {
          live = true
          if (state.parked) close('parked')
          return
        }
        this.#onEvent(event, live ? 'live' : 'replayed')
        if (state.terminal) close('terminal')
        else if (live && state.parked) close('parked')
      }, { onOverflow: () => metrics.count('sse_frames_oversized') })
      try {
        for await (const chunk of response.body) {
          arm(quietSeconds)
          parser.push(chunk)
        }
      } finally {
        this.engine.openRunStreams -= 1
      }
      parser.end()
      return reason ?? (state.terminal ? 'terminal' : 'ended')
    } catch (error) {
      return reason ?? (this.signal.aborted ? 'stopped' : failureKind(error))
    } finally {
      clearTimeout(watchdog)
    }
  }

  /**
   * One further viewer of this run over the same endpoint and account, as another window of its
   * owner would hold it: it reads every frame until the run ends and opens again after a drop.
   */
  async #view(runId) {
    const { metrics } = this.engine
    let after = null
    while (!this.signal.aborted) {
      let ended = false
      try {
        const query = after === null ? '' : `?after=${after}`
        const response = await this.tab.session.openStream('GET', `/v1/runs/${runId}/events${query}`, { signal: this.signal })
        if (!response.ok) {
          await response.body?.cancel()
          metrics.streamDrop('run_viewers', `http_${response.status}`)
          if (response.status === 401 || response.status === 404) return
        } else {
          this.engine.openRunStreams += 1
          const parser = createSseParser((frame) => {
            const event = frame.data ? parseJson(frame.data) : null
            if (!event) return
            metrics.count('stream_frames')
            if (typeof event.sequence === 'number') after = Math.max(after ?? 0, event.sequence)
            if (event.run_id === runId && TERMINAL_EVENT_TYPES.has(event.type)) ended = true
          }, { onOverflow: () => metrics.count('sse_frames_oversized') })
          try {
            for await (const chunk of response.body) parser.push(chunk)
            parser.end()
          } finally {
            this.engine.openRunStreams -= 1
          }
          if (ended) return
          metrics.streamDrop('run_viewers', 'ended')
        }
      } catch (error) {
        if (this.signal.aborted) return
        metrics.streamDrop('run_viewers', failureKind(error))
      }
      await this.#sleep(1_000)
    }
  }

  #onEvent(event, delivery) {
    const { metrics } = this.engine
    // The live answer is counted apart from the run's events: a sign of life, not an event of the run.
    const kind = frameKind(event)
    if (kind !== 'event') {
      if (kind === 'answer') {
        metrics.count('answer_frames')
        metrics.count('answer_bytes', typeof event.data?.delta === 'string' ? Buffer.byteLength(event.data.delta, 'utf8') : 0)
      } else {
        metrics.count(kind === 'live_gap' ? 'answer_live_gaps' : 'answer_degraded')
      }
      this.lastEventAt = performance.now()
      return
    }
    if (typeof event.sequence === 'number' && !this.firstEventSeen) {
      this.firstEventSeen = true
      metrics.recordGroup('first_event', performance.now() - this.submittedAt)
    }
    metrics.count(`events_${delivery}`)
    if (delivery === 'live' && Number.isFinite(event.created_at)) {
      const lagMs = Date.now() - event.created_at * 1000
      if (lagMs < 0) metrics.count('sse_lag_negative')
      metrics.recordLag(lagMs)
    }
    this.lastEventAt = performance.now()
    for (const gate of applyRunEvent(this.state, event)) this.#openChildGate(gate)
  }

  /** While a transport is down the surface polls the same events, then tries again. */
  async #outagePolls() {
    const { outage_poll_seconds: seconds, outage_polls_per_retry: polls } = this.engine.config.transport
    for (let poll = 0; poll < polls; poll += 1) {
      await this.#pollEvents()
      if (this.state.terminal || this.state.parked || this.stopped || this.signal.aborted) return
      await this.#sleep(seconds * 1000)
    }
  }

  async #pollEvents() {
    const { state, tab } = this
    const after = state.lastSequence === null ? '' : `&after=${state.lastSequence}`
    try {
      const answer = await tab.session.request(
        'GET',
        `/v1/runs/${state.runId}/events?format=json${after}`,
        { signal: this.signal },
      )
      if (answer.status === 401 || answer.status === 404) {
        state.terminal = 'unavailable'
        return
      }
      if (answer.status !== 200) return
      for (const event of answer.json()?.data ?? []) this.#onEvent(event, 'polled')
    } catch {
      this.engine.metrics.count('run_poll_failures')
    }
  }

  /**
   * A parked run sends nothing, so the surface closes its stream and polls until
   * the person has decided; it reads the gate at once and the person takes their
   * time. Then the stream opens again.
   */
  async #parked() {
    const { engine, state } = this
    const { config, metrics, thinkRng } = engine
    const status = state.parked
    const seconds = thinkSeconds(thinkRng, config.think)
    const decideAt = performance.now() + seconds * 1000
    metrics.count(status === 'waiting_for_approval' ? 'gates_approval' : 'gates_input')
    if (seconds >= config.think.late_seconds) metrics.count('gates_left_parked')
    await this.#readGate(state.runId, status)
    const pollMs = config.transport.parked_poll_seconds * 1000
    for (;;) {
      await this.#pollEvents()
      if (state.terminal || !state.parked || this.stopped || this.signal.aborted) return
      const remaining = decideAt - performance.now()
      if (remaining <= 0) break
      await this.#sleep(Math.min(remaining, pollMs))
      if (this.stopped || this.signal.aborted) return
    }
    const decided = await this.#decide(state.runId, status)
    if (decided) {
      state.parked = null
      return
    }
    metrics.count('gates_without_row')
    await this.#sleep(pollMs)
    await this.#pollEvents()
  }

  async #readGate(runId, status) {
    const path = status === 'waiting_for_approval' ? 'approvals' : 'clarifications'
    try {
      return await this.tab.session.request('GET', `/v1/runs/${runId}/${path}`, { signal: this.signal })
    } catch {
      this.engine.metrics.count('run_poll_failures')
      return null
    }
  }

  /** Answer every open row of this gate; true when one was answered. */
  async #decide(runId, status) {
    const { config, metrics } = this.engine
    const { session } = this.tab
    const approval = status === 'waiting_for_approval'
    const rows = await this.#readGate(runId, status)
    if (!rows || rows.status !== 200) return false
    let decided = false
    for (const row of rows.json()?.data ?? []) {
      if (row?.status !== 'pending') continue
      const id = approval ? row.approval_id : row.clarification_id
      const key = `${runId}:${id}`
      if (this.answered.has(key)) continue
      try {
        const answer = await session.request(
          'POST',
          `/v1/runs/${runId}/${approval ? 'approvals' : 'clarifications'}/${id}`,
          {
            body: approval
              ? { decision: 'approve' }
              : clarificationAnswerBody(row, config.clarification_answer),
            signal: this.signal,
          },
        )
        // A refusal stays a refusal; only a request that got nowhere is tried again.
        this.answered.add(key)
        if (answer.ok) decided = true
        else metrics.count('gate_answers_refused')
      } catch {
        metrics.count('gate_answers_failed')
      }
    }
    return decided
  }

  /** A child's gate blocks the delegation; the parent's stream stays open meanwhile. */
  #openChildGate({ childRunId, status }) {
    const { config, metrics, thinkRng } = this.engine
    const task = (async () => {
      metrics.count('gates_child')
      const seconds = thinkSeconds(thinkRng, config.think)
      if (seconds >= config.think.late_seconds) metrics.count('gates_left_parked')
      await Promise.all([
        this.#readGate(childRunId, 'waiting_for_approval'),
        this.#readGate(childRunId, 'waiting_for_input'),
      ])
      await this.#sleep(seconds * 1000)
      if (this.signal.aborted || this.stopped) return
      const decided = await this.#decide(childRunId, status)
      if (!decided) metrics.count('gates_without_row')
    })().catch(() => metrics.count('gate_answers_failed'))
    this.childTasks.add(task)
    void task.finally(() => this.childTasks.delete(task))
  }

  async #finish() {
    const { metrics } = this.engine
    const { state } = this
    const { duplicated, lost } = deliveryAccount(state)
    metrics.count('events_duplicated', duplicated)
    if (lost !== null) {
      metrics.count('events_lost', lost)
      metrics.count('runs_with_full_account')
    }
    if (state.terminal === 'inqtrix.run.completed') {
      if (this.offer) this.offer.completed = true
      metrics.count('runs_completed')
      try {
        const answer = await this.tab.session.request('GET', `/v1/runs/${state.runId}/result`, { group: 'result' })
        if (answer.status !== 200) metrics.count('results_unreadable')
      } catch {
        metrics.count('results_unreadable')
      }
    } else if (state.terminal === 'inqtrix.run.failed') {
      metrics.count('runs_failed')
    } else if (state.terminal === 'inqtrix.run.cancelled' && !this.unfinished) {
      metrics.count('runs_cancelled')
    } else if (state.terminal === 'unavailable') {
      metrics.count('runs_unavailable')
      metrics.count('runs_failed')
    } else {
      metrics.count('runs_unfinished')
    }
  }

  /**
   * End of the decay: note what the run was doing, then stop it and count it as not finished. Its id
   * goes to the progress lines, never into the report.
   */
  async cancelAsUnfinished() {
    this.unfinished = true
    if (!this.state) return
    let status = null
    try {
      const answer = await this.tab.session.request('GET', `/v1/runs/${this.state.runId}`)
      if (answer.status === 200) status = answer.json()?.status ?? null
    } catch {
      // No status: the silence alone decides.
    }
    const cut = cutRunRecord({
      quietMs: performance.now() - Math.max(this.lastEventAt, this.submittedAt),
      state: this.state,
      status,
    })
    progress(
      `Run ${this.state.runId} still active after the decay: status ${cut.status}, `
      + `${cut.quiet_seconds} s without an event, waiting for its person: ${cut.waiting_for_person ? 'yes' : 'no'}.`,
    )
    this.engine.cutRuns.push(cut)
    try {
      await this.tab.session.request('POST', `/v1/runs/${this.state.runId}/cancel`, { body: {} })
    } catch {
      this.engine.metrics.count('run_cancel_failures')
    }
  }

  abandon() {
    this.stopped = true
    this.controller.abort()
  }
}

// ------------------------------------------------------------------ the engine

class Engine {
  constructor({ adminEmail, adminPassword, baseURL, baselinePath, command, config, fault, reloadWave, configDigest, lifecycle, project, prefix, reportDirectory, runId, stageName, userPassword, viewerReferencePath }) {
    this.picture = loadPicture(config.stages[stageName])
    this.openRunStreams = 0
    this.probeAccount = null
    this.revocationRecord = null
    this.viewerReferencePath = viewerReferencePath
    this.fault = fault
    this.faultRecord = null
    // The runs a stopped worker held, by id with their holders, and how they ended; never in the report.
    this.heldRuns = null
    this.heldRunsOutcome = null
    // What the runs the end of the decay stopped were doing, without their ids.
    this.cutRuns = []
    this.reloadWave = reloadWave
    this.reloadWaveRecord = null
    this.accepting = false
    this.configDigest = configDigest
    this.accountPrefix = prefix
    this.accounts = []
    this.activeRootGauge = createCountGauge()
    this.activeRoots = new Set()
    this.adminActor = null
    this.adminEmail = adminEmail
    this.adminPassword = adminPassword
    this.adminSession = null
    this.adminLifecycleSession = null
    this.baseURL = baseURL
    this.baselinePath = baselinePath
    this.cancelProbeResult = null
    this.config = config
    this.directInFlight = new Set()
    this.firstSubmitAt = null
    this.lifecycle = lifecycle
    this.metrics = createPhasedMetrics(PHASES)
    this.pendingStarts = 0
    this.phases = {}
    this.probes = {}
    this.provisioning = {
      accounts_created: 0,
      accounts_wanted: stageAccounts(config.stages[stageName]),
      collections_ready: 0,
      collections_wanted: config.stages[stageName].collection_users,
      failures: [],
      owner_created: false,
      preflight_passed: false,
      samplers_running: false,
      tabs_open: 0,
      tabs_signed_in: 0,
      tabs_wanted: config.stages[stageName].tabs,
    }
    this.questionNumber = 0
    this.reportDirectory = reportDirectory
    this.rootPromises = new Set()
    this.runData = null
    this.runId = runId
    this.sampling = new Sampling({
      command,
      config,
      onStandIn: (stats) => this.#watchStandIn(stats),
      project,
    })
    this.startTimers = new Set()
    this.jitterRng = createRng(config.seed + 1)
    this.mixRng = createRng(config.seed)
    this.questionRng = createRng(config.seed + 2)
    this.startRng = createRng(config.seed + 3)
    this.thinkRng = createRng(config.seed + 5)
    this.directRng = createRng(config.seed + 6)
    this.silentReadings = 0
    this.stack = { project, stand_in: null }
    this.stage = config.stages[stageName]
    this.stageName = stageName
    this.standInBefore = null
    this.standInAfter = null
    this.standInSeen = false
    this.watchFrom = null
    this.stopController = new AbortController()
    setMaxListeners(0, this.stopController.signal)
    this.stopReason = null
    this.table = buildMixTable(config)
    this.tabs = []
    this.userPassword = userPassword
    this.workloadRan = false
    this.mix = {
      planned: Object.fromEntries(
        this.table.map((entry) => [entry.id, Math.round(entry.planned_share * 10_000) / 10_000]),
      ),
      redraws: 0,
      rejected: {},
      seed: config.seed,
      skipped: 0,
      started: {},
    }
  }

  get stopped() {
    return this.stopController.signal.aborted
  }

  requestStop(reason) {
    if (this.stopped) return
    this.stopReason = reason
    progress(`Stopping: ${reason}`)
    for (const timer of this.startTimers) clearTimeout(timer)
    this.startTimers.clear()
    this.stopController.abort()
  }

  nextQuestionNumber() {
    this.questionNumber += 1
    return this.questionNumber
  }

  async sleep(ms) {
    try {
      await delay(ms, undefined, { signal: this.stopController.signal })
    } catch {
      // Stopped: the caller checks.
    }
  }

  enterPhase(name) {
    this.metrics.setPhase(name)
    this.sampling.setPhase(name)
    progress(`Phase ${name}.`)
  }

  noteSubmit() {
    this.firstSubmitAt ??= performance.now()
  }

  /**
   * The stand-in must see the work. A run that finishes while it stays silent was
   * answered by something else, so the load stops before that gets expensive.
   */
  #watchStandIn(stats) {
    if (this.standInSeen || this.firstSubmitAt === null || !this.watchFrom) return
    if ((stats.total_calls ?? 0) > (this.watchFrom.total_calls ?? 0)) {
      this.standInSeen = true
      return
    }
    const finished = this.metrics.counter('runs_completed') + this.metrics.counter('direct_completed')
    const silentForMs = performance.now() - this.firstSubmitAt
    if (finished > 0 || silentForMs > this.config.stand_in.silent_after_seconds * 1000) {
      this.silentReadings += 1
      if (this.silentReadings >= 2) this.requestStop('stand_in_saw_no_call')
    }
  }

  // ---------------------------------------------------------------- step 1

  async proveStack() {
    const { config, provisioning, sampling } = this
    const failures = provisioning.failures
    await sampling.refreshContainers()
    if (sampling.containers.length === 0) {
      failures.push('no_container_of_project')
      throw new RunLoadStop('preflight_failed')
    }
    const { hostname } = new URL(this.baseURL)
    const own = Object.values(networkInterfaces()).flat().map((row) => row?.address).filter(Boolean)
    if (!isLocalHostname(hostname, own)) failures.push('base_url_is_not_this_machine')
    const port = portOfUrl(this.baseURL)
    if (!sampling.containers.some((container) => container.running && container.ports.includes(port))) {
      failures.push('base_url_port_is_not_published_by_the_project')
    }
    for (const service of config.stand_in.required_wired_services) {
      if (sampling.service(service).length === 0) failures.push(`service_not_running:${service}`)
    }
    if (sampling.service(config.stand_in.service).length === 0) {
      failures.push('stand_in_not_running')
      throw new RunLoadStop('preflight_failed')
    }
    const wired = config.stand_in.wired_services.flatMap((service) => sampling.service(service))
    const wiring = await mapLimit(wired, config.sampling.exec_concurrency, async (container) => (
      await sampling.wiredToStandIn(container) ? null : `not_wired_to_stand_in:${container.service}`
    ))
    failures.push(...new Set(wiring.filter(Boolean)))
    const health = await sampling.standIn('/healthz')
    if (!health) {
      failures.push('stand_in_health_unreadable')
    } else {
      const unknown = unknownDegradedMessages(health, config.stand_in.known_degraded)
      if (unknown.length > 0) failures.push(`stand_in_degraded:${unknown.length}`)
      this.stack.stand_in = {
        conversations: health.conversations,
        degraded_known: (health.degraded?.length ?? 0) - unknown.length,
        degraded_unknown: unknown.map((message) => message.slice(0, 160)),
        embedding_dim: health.embedding_dim,
        latency_scale: health.latency_scale,
        operations: health.operations,
        responses: health.responses,
        selection: typeof health.selection === 'string'
          ? health.selection
          : Object.keys(health.selection ?? {}).sort(),
        signatures: health.signatures,
        status: health.status,
      }
      if (health.latency_scale !== 1) {
        progress('The stand-in runs at a scaled latency: a rehearsal, no capacity result.')
      }
    }
    this.standInBefore = await sampling.standIn('/admin/stats')
    if (!this.standInBefore) failures.push('stand_in_stats_unreadable')
    // A sampler that does not read can only report silence, so it stops the run here.
    const firstSample = await sampling.startPostgres().catch(() => null)
    if (!firstSample) failures.push('postgres_sampler_not_reading')
    const statsRead = await sampling.containerStats(sampling.service('postgres')[0] ?? sampling.containers[0])
    if (!statsRead) failures.push('container_sampler_not_reading')
    if (sampling.service('valkey').length > 0 && (await sampling.valkeyReading()) === null) {
      failures.push('valkey_sampler_not_reading')
    }
    const stopsAWorker = [WORKER_STOP, VALKEY_LOSS_WORKER_STOP].includes(this.fault)
    const restartsValkey = [VALKEY_RESTART, VALKEY_LOSS_WORKER_STOP].includes(this.fault)
    if (stopsAWorker && sampling.service('worker').length < 2) failures.push('worker_stop_needs_two_workers')
    if (restartsValkey && sampling.service('valkey').length === 0) failures.push('valkey_restart_needs_valkey')
    if (this.stageName === 'fairness' && (sampling.service('worker').length !== 3
      || sampling.service('api').length !== 2 || health?.latency_scale !== 1)) failures.push('fairness_topology_or_scale')
    if (this.stageName !== 'fairness' && this.standInBefore?.throttled) failures.push('provider_pressure_still_enabled')
    if (failures.length > 0) throw new RunLoadStop('preflight_failed')
    this.stack.settings = await sampling.numericSettings(config.setup_settings)
    this.stack.containers_by_service = {}
    for (const container of sampling.containers) {
      if (!container.running) continue
      this.stack.containers_by_service[container.service] = (
        this.stack.containers_by_service[container.service] ?? 0
      ) + 1
    }
    provisioning.preflight_passed = true
    provisioning.samplers_running = true
    sampling.start()
    progress('The stack is proven to answer from the stand-in; samplers are reading.')
  }

  /** Only after the proof: a first owner on an empty stack costs no provider call. */
  async ensureOwner() {
    const session = this.#newAdminSession()
    const status = await session.request('GET', '/api/setup/status').catch(() => null)
    if (status?.status !== 200 || status.json()?.needs_owner !== true) return
    const created = await session.request('POST', '/api/setup/owner', {
      body: {
        display_name: 'Run load owner',
        email: this.adminEmail,
        password: this.adminPassword,
      },
    })
    if (created.status !== 201) throw new RunLoadStop('owner_setup_failed')
    this.provisioning.owner_created = true
    progress('Created the first owner of the empty stack.')
  }

  #newAdminSession() {
    return new HttpSession({
      baseURL: this.baseURL,
      label: 'rl-owner',
      metrics: this.metrics,
      requestTimeoutMs: this.config.transport.request_timeout_seconds * 1000,
    })
  }

  // ---------------------------------------------------------------- step 2 to 4

  async signInAdmin() {
    const session = this.#newAdminSession()
    await session.signIn({
      email: this.adminEmail,
      password: this.adminPassword,
      runId: this.runId,
    })
    this.adminSession = session
    this.adminLifecycleSession = await this.lifecycle.registerSession(session, 'run-load owner')
    this.adminActor = actorOf(session, this.adminEmail)
    const capabilities = await session.request('GET', '/v1/capabilities')
    if (capabilities.json()?.features?.agent_kernel !== true) {
      this.provisioning.failures.push('agent_kernel_not_available')
      throw new RunLoadStop('agent_kernel_not_available')
    }
  }

  #createAccount(number) {
    const email = accountEmail(this.accountPrefix, number)
    return fetchActorJson(this.adminActor, 'POST', '/v1/admin/users', {
      data: {
        display_name: `Run load ${number}`,
        email,
        instance_role: 'user',
        password: this.userPassword,
      },
      expected: [201],
    }).then((created) => ({ cleanupHandle: null, email, id: created.id, number }))
  }

  #browserSession(label, metrics = this.metrics) {
    return new HttpSession({
      baseURL: this.baseURL,
      label,
      metrics,
      requestTimeoutMs: this.config.transport.request_timeout_seconds * 1000,
    })
  }

  /** One browser per account: its pages share the session, and with bundling one stream. */
  async provisionAccounts() {
    const { config, picture, provisioning } = this
    progress(`Creating and signing in ${provisioning.accounts_wanted} temporary accounts for ${provisioning.tabs_wanted} tabs.`)
    const numbers = Array.from({ length: provisioning.accounts_wanted }, (_, index) => index + 1)
    await mapLimit(numbers, config.provisioning.concurrency, async (number) => {
      if (this.stopped) return
      try {
        const account = await this.#createAccount(number)
        Object.assign(account, {
          bundle: null,
          bundledOpen: 0,
          busy: false,
          collectionId: null,
          session: this.#browserSession(`rl-${number}`),
          tabs: [],
        })
        this.accounts.push(account)
        provisioning.accounts_created += 1
        await account.session.signIn({ email: account.email, password: this.userPassword, runId: this.runId })
        if (picture.bundled) account.bundle = new BundledStream(this, account)
        for (let page = 0; page < picture.tabs_per_user; page += 1) account.tabs.push(new Tab(this, account))
        provisioning.tabs_signed_in += account.tabs.length
        this.tabs.push(...account.tabs)
      } catch (error) {
        this.metrics.count('provisioning_failures')
        progress(`A temporary account was not provisioned: ${describeFailure(error)}`)
      }
    })
    if (this.tabs.length === 0) throw new RunLoadStop('no_account_provisioned')
    // The revocation probe's account counts in no load number: it holds no page and no run of the mix.
    if (picture.revocation_probe && !this.stopped) {
      this.probeAccount = await this.#createAccount(provisioning.accounts_wanted + 1).catch((error) => {
        progress(`The probe account was not provisioned: ${describeFailure(error)}`)
        return null
      })
    }
  }

  async openTabs() {
    const { config, provisioning } = this
    progress(`Opening ${this.tabs.length} tabs.`)
    await mapLimit(this.tabs, config.provisioning.concurrency, async (tab) => {
      if (this.stopped) return
      try {
        await tab.openPage()
        provisioning.tabs_open += 1
      } catch (error) {
        this.metrics.count('tab_open_failures')
        progress(`A tab did not open: ${describeFailure(error)}`)
      }
    })
    if (provisioning.tabs_open === 0) throw new RunLoadStop('no_tab_open')
  }

  async provisionCollections() {
    const { config, provisioning, stage } = this
    const directory = resolve(REPOSITORY_ROOT, config.provisioning.collection_corpus)
    const names = (await readdir(directory)).filter((name) => name.endsWith('.md')).sort()
    const files = await Promise.all(names.map(async (name) => ({
      name,
      text: await readFile(resolve(directory, name), 'utf8'),
    })))
    // One collection per account, created from its first page; all its pages see it.
    const owners = [...new Set(this.tabs.map((tab) => tab.account))]
      .slice(0, stage.collection_users)
      .map((account) => account.tabs[0])
    progress(`Creating ${owners.length} collections of ${files.length} documents.`)
    const provision = async (tab, index) => {
      if (this.stopped) return
      try {
        await this.#createCollection(tab, index + 1, files)
        provisioning.collections_ready += 1
      } catch (error) {
        this.metrics.count('collection_failures')
        progress(`A collection was not provisioned: ${describeFailure(error)}`)
      }
    }
    await mapLimit(owners, config.provisioning.concurrency, provision)
  }

  async #createCollection(tab, number, files) {
    const { session } = tab
    const name = `${this.runId} Richtlinien ${number}`
    const created = await session.request('POST', '/v1/knowledge/collections', { body: { name } })
    if (created.status !== 201) throw new Error(`Collection creation returned HTTP ${created.status}.`)
    const id = created.json()?.id
    if (typeof id !== 'string' || !id) throw new Error('Collection creation returned no identifier.')
    const handle = await this.lifecycle.register({
      credential: 'user',
      id,
      kind: 'knowledge_collection',
      name,
      ownerEmail: tab.account.email,
    })
    tab.collection = { handle, id }
    for (const file of files) {
      const job = await session.request('POST', `/v1/knowledge/collections/${id}/document-revisions`, {
        body: {
          metadata: { run_id: this.runId, source: 'verification' },
          text: file.text,
          title: `${this.runId} ${file.name}`,
          workspace_id: session.workspaceId,
        },
      })
      if (job.status !== 202) throw new Error(`Document submission returned HTTP ${job.status}.`)
      await this.#waitForIndexing(session, job.json()?.job_id)
    }
    tab.account.collectionId = id
  }

  async #waitForIndexing(session, jobId) {
    if (typeof jobId !== 'string' || !jobId) throw new Error('Document submission returned no job.')
    const deadline = performance.now() + this.config.provisioning.indexing_timeout_seconds * 1000
    while (performance.now() < deadline && !this.stopped) {
      const answer = await session.request('GET', `/v1/knowledge/indexing-jobs/${jobId}`)
      const status = answer.json()?.status
      if (status === 'completed') return
      if (status === 'failed' || status === 'cancelled') throw new Error('Indexing did not complete.')
      await this.sleep(INDEXING_POLL_MS)
    }
    throw new Error('Indexing did not finish in time.')
  }

  // ---------------------------------------------------------------- steps 5 to 7

  /** Accounts signed in, no page open: what the idle phase is compared with per tab. */
  async runRest() {
    const start = await this.sampling.snapshot()
    this.enterPhase('rest')
    await this.sleep(this.stage.rest_seconds * 1000)
    this.phases.rest = { end: await this.sampling.snapshot(), start }
    this.enterPhase('provision')
  }

  async runIdle() {
    const start = await this.sampling.snapshot()
    this.enterPhase('idle')
    await this.sleep(this.stage.idle_seconds * 1000)
    const end = await this.sampling.snapshot()
    this.probes.idle_end = await this.sampling.readProbes()
    this.phases.idle = { end, start }
    return end
  }

  #startRoot() {
    this.pendingStarts -= 1
    if (!this.accepting || this.stopped) return
    const plan = planNextRun({ rng: this.mixRng, table: this.table, tabs: this.tabs })
    if (!plan) {
      this.mix.skipped += 1
      return
    }
    this.mix.redraws += plan.redraws
    plan.tab.busy = true
    this.#launch(plan.tab, plan.entry)
  }

  #launch(tab, entry, offer) {
    const run = new RootRun(this, tab, entry, this.nextQuestionNumber())
    run.offer = offer
    this.activeRoots.add(run)
    const driven = run.drive()
    this.rootPromises.add(driven)
    void driven.finally(() => this.rootPromises.delete(driven))
  }

  rootEnded(run) {
    this.activeRoots.delete(run)
  }

  /** The run streams and bundled run subscriptions the load holds open now, each a viewer of its run. */
  #runViewers() {
    return this.accounts.reduce((sum, account) => sum + (account.bundle?.openRuns ?? 0), this.openRunStreams)
  }

  /**
   * A probe account outside the load holds a flowing stream, the run stream of a run of its own, and a
   * quiet one, its bundled stream with only the user's invalidations; a second session of the same
   * account follows the run as well. Once the run flows and the quiet stream was silent for a
   * keepalive, the first session signs out, as a user ends the access of one browser: the live check
   * of every stream resolves that session again. Each stream's end is timed from the answer to the
   * sign-out; the second session shows whether the run still flowed after it.
   */
  async #revocationProbe(waitSeconds) {
    const record = { revoked_by: 'sign_out', scenario: REVOCATION_PROBE.scenario, status: NOT_MEASURED }
    this.revocationRecord = record
    if (!this.probeAccount) {
      record.reason = 'no_probe_account'
      return
    }
    // Its requests count in no number of the load.
    const metrics = createMetrics()
    const revoked = this.#browserSession('rl-probe', metrics)
    const control = this.#browserSession('rl-probe', metrics)
    const streams = new AbortController()
    const signal = AbortSignal.any([streams.signal, this.stopController.signal])
    let runId = null
    try {
      const credentials = { email: this.probeAccount.email, password: this.userPassword, runId: this.runId }
      await revoked.signIn(credentials)
      await control.signIn(credentials)
      const entry = this.table.find((row) => row.id === REVOCATION_PROBE.scenario)
      const answer = await revoked.request('POST', '/v1/runs', {
        body: buildRunRequest({
          collectionId: null,
          question: numberedQuestion(this.config.questions[entry.questions[0]], this.nextQuestionNumber()),
          scenario: entry,
          sessionId: sessionIdFor(entry.mode, randomUUID()),
          workspaceId: revoked.workspaceId,
        }),
      })
      runId = answer.status === 202 ? answer.json()?.run_id ?? null : null
      if (typeof runId !== 'string') {
        record.reason = 'run_refused'
        return
      }
      const isRunFrame = (frame) => parseJson(frame.data)?.type !== STREAM_LIVE_MARKER
      const quiet = timedStream(revoked, '/v1/events/stream?user_after=', signal)
      const flowing = timedStream(revoked, `/v1/runs/${runId}/events`, signal, isRunFrame)
      const watch = timedStream(control, `/v1/runs/${runId}/events`, signal, isRunFrame)
      const flowWait = performance.now() + waitSeconds * 1000
      const ready = () => readyToRevoke({ controlFrames: watch.frames, now: performance.now(), quietFrames: quiet.frames })
      while (!this.stopped && performance.now() < flowWait && !ready()) await delay(100)
      if (this.stopped) {
        record.reason = 'stopped'
        return
      }
      record.flowing_when_revoked = ready()
      const sentAt = performance.now()
      const signedOut = await revoked.request('POST', '/api/auth/logout', { body: {} })
      const revokedAt = performance.now()
      record.sign_out_status = signedOut.status
      if (signedOut.status !== 200) {
        record.reason = 'sign_out_refused'
        return
      }
      if (!flowing.opened || !quiet.opened) {
        record.reason = 'stream_not_opened'
        return
      }
      await Promise.race([Promise.all([flowing.done, quiet.done]), delay(REVOCATION_PROBE.endWaitSeconds * 1000)])
      await delay(Math.max(0, revokedAt + REVOCATION_PROBE.windowAfterSeconds * 1000 - performance.now()))
      Object.assign(record, revocationReading({
        controlFrames: watch.frames,
        flowingEndedAt: flowing.endedAt,
        quietEndedAt: quiet.endedAt,
        quietFrames: quiet.frames,
        revokedAt,
        sentAt,
      }))
    } catch (error) {
      record.reason = describeFailure(error)
    } finally {
      streams.abort()
      if (runId) await control.request('POST', `/v1/runs/${runId}/cancel`, { body: {} }).catch(() => null)
      await control.request('POST', '/api/auth/logout', { body: {} }).catch(() => null)
    }
  }

  async #directChat() {
    const { config, metrics } = this
    const open = this.tabs.filter((tab) => tab.open)
    if (open.length === 0) return
    const tab = open[this.directRng.int(open.length)]
    const keys = config.direct.questions
    const question = numberedQuestion(
      config.questions[keys[this.questionRng.int(keys.length)]],
      this.nextQuestionNumber(),
    )
    const started = performance.now()
    this.noteSubmit()
    metrics.count('direct_started')
    try {
      const response = await tab.session.openStream('POST', '/v1/chat/completions', {
        body: buildDirectChatRequest(question),
        signal: tab.signal,
      })
      if (!response.ok) {
        await response.body?.cancel()
        metrics.count('direct_rejected')
        return
      }
      let first = true
      let done = false
      const parser = createSseParser((frame) => {
        if (!frame.data) return
        if (first) {
          first = false
          metrics.recordGroup('chat_first_chunk', performance.now() - started)
        }
        if (frame.data === '[DONE]') done = true
      })
      for await (const chunk of response.body) parser.push(chunk)
      parser.end()
      if (done) {
        metrics.count('direct_completed')
      } else {
        metrics.streamDrop('direct_chat', 'ended')
        metrics.count('direct_incomplete')
      }
    } catch (error) {
      if (tab.signal.aborted) return
      metrics.streamDrop('direct_chat', failureKind(error))
      metrics.count('direct_incomplete')
    }
  }

  /** The open stream of direct chats: the rate follows the ramp and counts no root. */
  async #directChatLoop(startedAt) {
    const { config, stage } = this
    while (this.accepting && !this.stopped) {
      const elapsed = (performance.now() - startedAt) / 1000
      const fraction = Math.min(1, elapsed / stage.ramp_seconds)
      const open = this.tabs.filter((tab) => tab.open).length
      const wait = nextArrivalSeconds(this.directRng, config.direct.rate_per_user_hour, open * fraction)
      // Arrivals have no memory, so a long draw can be drawn again at the new rate.
      if (wait === null || wait > 5) {
        await this.sleep(5_000)
        continue
      }
      await this.sleep(wait * 1000)
      if (!this.accepting || this.stopped) return
      const chat = this.#directChat()
      this.directInFlight.add(chat)
      void chat.finally(() => this.directInFlight.delete(chat))
    }
  }

  /** Keep the sender schedule independent of completions, including refusals. */
  async #pressureWindow(plan, group, phase) {
    const { sampling, stage } = this
    const [before] = await sampling.windowControl('/admin/window', stage.provider)
    await sampling.windowControl('/capacity/start')
    this.watchFrom = before
    this.standInSeen = false
    this.firstSubmitAt = null
    this.silentReadings = 0
    this.questionNumber = 0
    this.questionRng = createRng(this.config.seed + 2)
    this.thinkRng = createRng(this.config.seed + 5)
    this.enterPhase(phase)
    const start = await sampling.snapshot()
    const offers = []
    const began = performance.now()
    const peak = { open: 0, fifth: 0, running: 0, fifth_running: 0, queued: 0, parked: 0, lag_ms: 0 }
    for (const step of plan) {
      await this.sleep(Math.max(0, began + step.at - performance.now()))
      if (this.stopped) break
      const entry = this.table.find((row) => row.id === step.id)
      const offer = { peer: step.peer, concentratedFifth: !step.peer && group === 'concentrated', mode: entry.mode, tier: entry.tier }
      peak.lag_ms = Math.max(peak.lag_ms, performance.now() - began - step.at)
      offers.push(offer)
      this.#launch(this.tabs[step[group]], entry, offer)
      const open = [...this.activeRoots].filter((run) => run.started && !run.state.terminal)
      peak.open = Math.max(peak.open, open.length)
      peak.fifth = Math.max(peak.fifth, open.filter((run) => !run.offer.peer).length)
      const running = open.filter((run) => run.state.execution === 'running')
      peak.running = Math.max(peak.running, running.length)
      peak.fifth_running = Math.max(peak.fifth_running, running.filter((run) => !run.offer.peer).length)
      peak.queued = Math.max(peak.queued, open.filter((run) => run.state.execution === 'queued').length)
      peak.parked = Math.max(peak.parked, open.filter((run) => run.state.execution?.startsWith('waiting_')).length)
      this.activeRootGauge.record(open.length)
    }
    const end = await sampling.snapshot()
    this.phases[phase] = { start, end }
    if (phase === 'plateau') this.probes.plateau_end = await sampling.readProbes()
    this.enterPhase('decay')
    await this.runDecay(end)
    const readings = await sampling.windowControl('/capacity/end')
    const after = this.phases.decay.end.stand_in
    if (!after?.throttled || this.activeRoots.size || this.stopped) throw new RunLoadStop('pressure_window_incomplete')
    return { ...fairnessWindow(offers, readings, before, after), peak }
  }

  async runFairness() {
    const plan = fairnessPlan(this.config)
    this.workloadRan = true
    this.mix.planned = {}
    for (const { id } of plan) this.mix.planned[id] = (this.mix.planned[id] ?? 0) + 1
    for (const id of Object.keys(this.mix.planned)) this.mix.planned[id] /= plan.length
    try {
      const control = await this.#pressureWindow(plan, 'control', 'ramp')
      const concentrated = await this.#pressureWindow(plan, 'concentrated', 'plateau')
      this.fairness = judgeFairness(control, concentrated, plan.length, this.stage.provider.places)
      this.fairness.profile = this.stage.provider
    } finally {
      this.watchFrom = null
      await this.sampling.windowControl('/admin/window')
    }
  }

  async runRampAndPlateau(rampStart) {
    const { config, stage } = this
    this.enterPhase('ramp')
    // Indexing the collections reached the stand-in too; only runs count from here.
    this.watchFrom = rampStart.stand_in ?? this.standInBefore
    this.workloadRan = true
    this.accepting = true
    const startedAt = performance.now()
    const stopAt = startedAt + (stage.ramp_seconds + stage.plateau_seconds) * 1000
    const directLoop = this.#directChatLoop(startedAt)
    let rampEnd = null
    let lastReport = startedAt
    let disturbance = null
    let reloadWave = null
    let revocation = null
    const probePlan = planRevocationProbe(stage)
    while (!this.stopped && performance.now() < stopAt) {
      const elapsed = (performance.now() - startedAt) / 1000
      if (rampEnd === null && elapsed >= stage.ramp_seconds) {
        this.enterPhase('plateau')
        rampEnd = this.sampling.snapshot()
      }
      if (rampEnd !== null) this.activeRootGauge.record(this.activeRoots.size)
      this.metrics.recordLevel('run_viewers', this.#runViewers())
      if (this.picture.revocation_probe && !revocation && elapsed >= probePlan.start_seconds) {
        revocation = this.#revocationProbe(probePlan.wait_seconds)
      }
      if (this.fault && !disturbance && elapsed >= stage.ramp_seconds + stage.plateau_seconds / 2) {
        disturbance = this.fault === VALKEY_RESTART
          ? this.#restartValkey()
          : this.fault === VALKEY_LOSS_WORKER_STOP ? this.#loseValkeyThenStopAWorker() : this.#stopOneWorker()
      }
      if (this.reloadWave && !reloadWave && elapsed >= stage.ramp_seconds + stage.plateau_seconds / 2) {
        reloadWave = this.#reloadOpenTabs()
      }
      const desired = desiredActiveRoots(elapsed, stage.ramp_seconds, stage.roots)
      while (this.activeRoots.size + this.pendingStarts < desired) {
        this.pendingStarts += 1
        const waitMs = this.startRng.between(
          config.between_runs_seconds.min,
          config.between_runs_seconds.max,
        ) * 1000
        const timer = setTimeout(() => {
          this.startTimers.delete(timer)
          this.#startRoot()
        }, waitMs)
        this.startTimers.add(timer)
      }
      if (performance.now() - lastReport >= 60_000) {
        lastReport = performance.now()
        progress(
          `active=${this.activeRoots.size} started=${this.metrics.counter('runs_started')} `
          + `completed=${this.metrics.counter('runs_completed')} failed=${this.metrics.counter('runs_failed')}`,
        )
      }
      await this.sleep(500)
    }
    this.accepting = false
    this.enterPhase('decay')
    const plateauEnd = this.sampling.snapshot()
    const plateauProbes = this.sampling.readProbes()
    await directLoop
    await disturbance
    await reloadWave
    await revocation
    const rampEndValue = rampEnd === null ? await plateauEnd : await rampEnd
    this.phases.ramp = { end: rampEndValue, start: rampStart }
    if (rampEnd !== null) this.phases.plateau = { end: await plateauEnd, start: rampEndValue }
    this.probes.plateau_end = await plateauProbes
    return await plateauEnd
  }

  async runDecay(decayStart) {
    const { config, stage } = this
    const deadline = performance.now() + stage.decay_max_seconds * 1000
    while (this.activeRoots.size > 0 && performance.now() < deadline && !this.stopped) {
      await this.sleep(1_000)
    }
    const remaining = [...this.activeRoots]
    if (remaining.length > 0) {
      progress(`Cancelling ${remaining.length} runs still active after the decay.`)
      await mapLimit(remaining, config.provisioning.concurrency, (run) => run.cancelAsUnfinished())
      const settleUntil = performance.now() + config.decay_cancel_settle_seconds * 1000
      while (this.activeRoots.size > 0 && performance.now() < settleUntil) {
        await delay(500)
      }
      for (const run of this.activeRoots) run.abandon()
    }
    // A chat that hangs ends with its tab; it must not hold up the measurement.
    await Promise.race([
      Promise.allSettled([...this.rootPromises, ...this.directInFlight]),
      delay(config.decay_cancel_settle_seconds * 1000),
    ])
    this.phases.decay = { end: await this.sampling.snapshot(), start: decayStart }
  }

  // ---------------------------------------------------------------- step 8

  /**
   * How long cancelled runs hold their provider calls, with nothing else running.
   * Several runs at once give a spread instead of one number: what counts is how
   * soon the calls in flight at the moment of the cancel are gone. It waits for the
   * searches, because those are what a run holds longest.
   */
  async runCancelProbe() {
    const { cancel_probe: probe } = this.config
    const { sampling } = this
    // One page per account, as each account runs one root at a time.
    const tabs = [...new Map(this.tabs.filter((candidate) => candidate.open).map((tab) => [tab.account, tab])).values()]
      .slice(0, probe.runs)
    if (tabs.length === 0) return { reason: 'no_open_tab', status: NOT_MEASURED }
    const quietUntil = performance.now() + probe.quiet_wait_seconds * 1000
    for (;;) {
      const stats = await sampling.standIn('/admin/stats')
      if (stats?.in_flight === 0) break
      if (performance.now() >= quietUntil || this.stopped) return { reason: 'stand_in_never_quiet', status: NOT_MEASURED }
      await this.sleep(probe.poll_ms)
    }
    const entry = this.table.find((row) => row.id === probe.scenario)
    const submitted = await Promise.all(tabs.map(async (tab) => {
      const answer = await tab.session.request('POST', '/v1/runs', {
        body: buildRunRequest({
          collectionId: tab.collectionId,
          question: numberedQuestion(this.config.questions[entry.questions[0]], this.nextQuestionNumber()),
          scenario: entry,
          sessionId: sessionIdFor(entry.mode, randomUUID()),
          workspaceId: tab.session.workspaceId,
        }),
      })
      const runId = answer.json()?.run_id
      return answer.status === 202 && typeof runId === 'string' ? { runId, tab } : null
    }))
    const runs = submitted.filter(Boolean)
    if (runs.length === 0) return { reason: 'no_run_accepted', status: NOT_MEASURED }
    const wanted = runs.length * probe.min_searches_per_run
    const callUntil = performance.now() + probe.provider_call_wait_seconds * 1000
    let before = null
    while (performance.now() < callUntil && !this.stopped) {
      before = await sampling.standIn('/admin/stats')
      if ((before?.in_flight_per_operation?.[probe.operation] ?? 0) >= wanted) break
      await this.sleep(probe.poll_ms)
    }
    const cancelledAt = performance.now()
    await Promise.all(runs.map(({ runId, tab }) => (
      tab.session.request('POST', `/v1/runs/${runId}/cancel`, { body: {} })
    )))
    if (!(before?.in_flight > 0)) return { reason: 'no_provider_call_seen', status: NOT_MEASURED }
    const drainUntil = cancelledAt + probe.drain_wait_seconds * 1000
    const readings = []
    let after = null
    while (performance.now() < drainUntil) {
      after = await sampling.standIn('/admin/stats')
      if (Number.isFinite(after?.in_flight)) {
        readings.push({ in_flight: after.in_flight, seconds: (performance.now() - cancelledAt) / 1000 })
        if (after.in_flight === 0) break
      }
      await delay(probe.poll_ms)
    }
    // The accounts cannot be erased cleanly while these runs still wind down.
    const statuses = {}
    await Promise.all(runs.map(async ({ runId, tab }) => {
      let status = 'unknown'
      while (performance.now() < drainUntil) {
        const summary = await tab.session.request('GET', `/v1/runs/${runId}`)
        status = summary.json()?.status ?? status
        if (['cancelled', 'completed', 'failed'].includes(status)) break
        await delay(probe.poll_ms)
      }
      statuses[status] = (statuses[status] ?? 0) + 1
    }))
    return {
      disconnected: (after?.disconnected ?? 0) - (before.disconnected ?? 0),
      in_flight_at_cancel: before.in_flight,
      run_statuses: statuses,
      runs: runs.length,
      scenario: probe.scenario,
      searches_at_cancel: before.in_flight_per_operation?.[probe.operation] ?? 0,
      ...cancelSpread(readings, before.in_flight),
    }
  }

  // ---------------------------------------------------------------- step 9

  async harvestRunData() {
    if (this.accounts.length === 0 || !this.sampling.psql) return
    try {
      const ids = this.accounts.map((account) => account.id).filter(Boolean)
      this.runData = await this.sampling.psql.queryJson(runDataSql(ids))
    } catch (error) {
      progress(`The run data could not be read: ${describeFailure(error)}`)
    }
    // Before the cleanup, which erases the accounts with their runs.
    if (!this.heldRuns) return
    try {
      this.heldRunsOutcome = await this.sampling.psql.queryJson(heldRunsOutcomeSql(this.heldRuns.runs))
    } catch (error) {
      progress(`The runs of the stopped worker could not be read: ${describeFailure(error)}`)
    }
  }

  /** Close every tab, delete what was created, erase the accounts, count what remains. */
  async cleanUp() {
    this.enterPhase('cleanup')
    this.sampling.stop()
    for (const tab of this.tabs) tab.close()
    for (const account of this.accounts) account.bundle?.close()
    let failures = 0
    const { concurrency } = this.config.provisioning
    const withCollections = this.tabs.filter((tab) => tab.collection)
    await mapLimit(withCollections, concurrency, async (tab) => {
      const cleaned = await attemptCleanup('collection', () => this.#deleteCollection(tab))
      if (!cleaned) failures += 1
    })
    if (this.adminActor) {
      await mapLimit(this.#everyAccount(), concurrency, async (account) => {
        const erased = await attemptCleanup(
          'temporary account',
          () => eraseTemporaryUser(this.adminActor, account, this.lifecycle),
        )
        if (!erased) failures += 1
      })
    }
    // Before the owner signed in nothing could be created, and nothing can be counted.
    const residue = this.adminSession ? await this.#countResidue(failures) : null
    if (this.adminSession) {
      await attemptCleanup('admin logout', async () => {
        const answer = await this.adminSession.request('POST', '/api/auth/logout')
        if (![200, 401].includes(answer.status)) {
          throw new Error(`Admin logout returned HTTP ${answer.status}.`)
        }
        await this.lifecycle.completeSession(this.adminLifecycleSession)
      })
    }
    return residue
  }

  /** The load's accounts and the revocation probe's: cleanup erases and counts them all. */
  #everyAccount() {
    return this.probeAccount ? [...this.accounts, this.probeAccount] : this.accounts
  }

  async #deleteCollection(tab) {
    const { session } = tab
    const { handle, id } = tab.collection
    const answer = await session.request('DELETE', `/v1/knowledge/collections/${id}`)
    if (![202, 204, 404].includes(answer.status)) {
      throw new Error(`Collection deletion returned HTTP ${answer.status}.`)
    }
    if (answer.status === 202) {
      const operationId = answer.json()?.operation_id
      if (typeof operationId !== 'string') throw new Error('Accepted deletion carries no operation.')
      const deadline = performance.now() + DELETION_TIMEOUT_MS
      for (;;) {
        const current = await session.request('GET', `/v1/deletion-operations/${operationId}`)
        const status = current.json()?.status
        if (current.status === 404 || status === 'deleted') break
        if (status === 'delete_failed') throw new Error('Collection deletion failed.')
        if (performance.now() >= deadline) throw new Error('Collection deletion did not finish in time.')
        await delay(DELETION_POLL_MS)
      }
    }
    await this.lifecycle.complete(handle)
    tab.collection = null
  }

  async #countResidue(cleanupFailures) {
    let accounts = null
    try {
      const listed = await this.adminSession.request('GET', '/v1/admin/users')
      const users = listed.status === 200 ? listed.json()?.users : null
      if (Array.isArray(users)) {
        accounts = users.filter((user) => accountBelongsToPrefix(user?.email, this.accountPrefix)).length
      }
    } catch (error) {
      progress(`The remaining accounts could not be counted: ${describeFailure(error)}`)
    }
    const ids = this.#everyAccount().map((account) => account.id).filter(Boolean)
    const tables = {}
    if (ids.length > 0 && this.sampling.psql) {
      try {
        for (const [table, column] of RESIDUE_TABLES) {
          tables[table] = await this.sampling.psql.queryNumber(residueSql(table, column, ids))
        }
      } catch (error) {
        progress(`The remaining rows could not be counted: ${describeFailure(error)}`)
      }
    }
    return judgeResidue({ accounts, cleanupFailures, tables })
  }

  /**
   * Half way through the plateau the open tabs load their page again in a wave, as
   * after a deployment or at the start of a working day, while the runs go on.
   */
  async #reloadOpenTabs() {
    const tabs = this.tabs.filter((tab) => tab.open)
    const failedBefore = this.metrics.counter('tab_read_failures')
    const startedAt = performance.now()
    progress(`Reloading ${tabs.length} tabs, ${this.reloadWave} at a time.`)
    await mapLimit(tabs, this.reloadWave, (tab) => tab.reloadPage())
    this.reloadWaveRecord = {
      failed_reads: this.metrics.counter('tab_read_failures') - failedBefore,
      seconds: Math.round((performance.now() - startedAt) / 100) / 10,
      tabs: tabs.length,
      width: this.reloadWave,
    }
    progress(`Reload wave done in ${this.reloadWaveRecord.seconds} s.`)
  }

  /**
   * Half way through the plateau one worker gets SIGTERM, is killed after the grace
   * time and comes back. Each run it held has to reach another worker through heartbeat
   * silence; what that takes is read when the decay has ended.
   */
  async #stopOneWorker() {
    const record = {
      active_roots_at_stop: this.activeRoots.size,
      kind: WORKER_STOP.name,
      runs_failed_at_stop: this.metrics.counter('runs_failed'),
      since: new Date().toISOString(),
    }
    this.faultRecord = record
    Object.assign(record, await this.#stopWorkerAndFollowItsRuns())
  }

  /**
   * Half way through the plateau the Valkey of the job queue stops and comes back empty, and a
   * while after it is back one worker stops as in `worker-stop`. The runs that worker held at the
   * restart lost their entries with it: only their lease brings them back, through the reconcile.
   */
  async #loseValkeyThenStopAWorker() {
    const [valkey] = this.sampling.service('valkey')
    const record = {
      active_roots_at_stop: this.activeRoots.size,
      kind: VALKEY_LOSS_WORKER_STOP.name,
      runs_failed_at_stop: this.metrics.counter('runs_failed'),
      since: new Date().toISOString(),
      valkey: valkey?.name ?? null,
      valkey_restarted: false,
      valkey_stopped: false,
    }
    this.faultRecord = record
    if (!valkey) return
    progress(`Stopping ${valkey.name} with ${record.active_roots_at_stop} active root runs.`)
    record.valkey_stopped = await this.#control(
      ['stop', '--time', String(VALKEY_RESTART.graceSeconds), valkey.id],
      VALKEY_RESTART.graceSeconds + 30,
    )
    await delay(VALKEY_RESTART.downSeconds * 1000)
    record.valkey_restarted = await this.#control(['start', valkey.id], 60)
    progress(`${valkey.name} stopped: ${record.valkey_stopped}, back: ${record.valkey_restarted}.`)
    await delay(VALKEY_LOSS_WORKER_STOP.workerAfterSeconds * 1000)
    const worker = await this.#stopWorkerAndFollowItsRuns()
    Object.assign(record, {
      held_at_stop: worker.held_at_stop,
      takeover_seconds: worker.takeover_seconds,
      worker: worker.worker,
      worker_restarted: worker.restarted,
      worker_stopped: worker.stopped,
    })
  }

  /**
   * Stops the first worker as `worker-stop` does, notes the runs it held as running once it is down,
   * and follows them: how many seconds after the stop no running row is left to it. It comes back
   * after its down time meanwhile.
   */
  async #stopWorkerAndFollowItsRuns() {
    const [worker] = this.sampling.service('worker')
    const outcome = {
      held_at_stop: NOT_MEASURED,
      restarted: false,
      stopped: false,
      takeover_seconds: NOT_MEASURED,
      worker: worker?.name ?? null,
    }
    if (!worker) return outcome
    const hostName = await this.#hostName(worker)
    progress(`Stopping ${worker.name} with ${this.activeRoots.size} active root runs.`)
    outcome.stopped = await this.#control(
      ['stop', '--time', String(WORKER_STOP.graceSeconds), worker.id],
      WORKER_STOP.graceSeconds + 30,
    )
    const stoppedAt = performance.now()
    this.heldRuns = await this.#runsHeldOn(hostName)
    const following = this.heldRuns
      ? this.#followHeldRuns(this.heldRuns.holders, stoppedAt)
      : Promise.resolve(NOT_MEASURED)
    if (this.heldRuns) outcome.held_at_stop = this.heldRuns.runs.length
    await delay(WORKER_STOP.downSeconds * 1000)
    outcome.restarted = await this.#control(['start', worker.id], 60)
    outcome.takeover_seconds = await following
    progress(
      `${worker.name} stopped: ${outcome.stopped}, back: ${outcome.restarted}, `
      + `held ${outcome.held_at_stop} runs, none left after ${outcome.takeover_seconds} s.`,
    )
    return outcome
  }

  /** The runs the workers of a host hold as running, and those workers' ids; null where that cannot be read. */
  async #runsHeldOn(hostName) {
    try {
      const held = await this.sampling.psql.queryJson(heldRunsSql(hostName))
      return Array.isArray(held?.holders) && Array.isArray(held?.runs) ? held : null
    } catch {
      return null
    }
  }

  /** Seconds from the stop until these workers hold no running row any more; `not_measured` past the wait. */
  async #followHeldRuns(holders, stoppedAt) {
    let sql
    try {
      sql = stillHeldSql(holders)
    } catch {
      return NOT_MEASURED
    }
    const until = stoppedAt + (VALKEY_LOSS_WORKER_STOP.takeoverLimitSeconds + HELD_RUNS_WAIT_BEYOND_SECONDS) * 1000
    while (performance.now() < until && !this.stopped) {
      const still = await this.sampling.psql.queryNumber(sql).catch(() => null)
      if (still === 0) return Math.round((performance.now() - stoppedAt) / 100) / 10
      await delay(HELD_RUNS_POLL_SECONDS * 1000)
    }
    return NOT_MEASURED
  }

  /** The host name inside a container, which begins the ids of its workers; the inspect reads that field alone. */
  async #hostName(container) {
    const inspected = await runContainerControlCommand(
      this.sampling.command,
      ['inspect', '--format', '{{.Config.Hostname}}', container.id],
      REPOSITORY_ROOT,
      null,
      EXEC_TIMEOUT_MS,
    ).catch(() => null)
    return inspected?.exitCode === 0 ? inspected.stdout.trim() : null
  }

  /**
   * Half way through the plateau the Valkey of the job queue stops and comes back. It carries
   * the live wakes too: while it is down the tails of the API read every 0.3 s and no run
   * stream may end, and once it is back the wakes come over it again. What the API processes
   * logged meanwhile is read when the decay has ended.
   */
  async #restartValkey() {
    const [valkey] = this.sampling.service('valkey')
    const record = {
      active_roots_at_stop: this.activeRoots.size,
      api_processes: this.sampling.service('api').length,
      kind: VALKEY_RESTART.name,
      restarted: false,
      runs_failed_at_stop: this.metrics.counter('runs_failed'),
      since: new Date().toISOString(),
      stopped: false,
      valkey: valkey?.name ?? null,
    }
    this.faultRecord = record
    if (!valkey) return
    const runStreamDrops = () => streamDropsOf(this.metrics.totalSummary().stream_drops, 'run_events')
    const dropsBefore = runStreamDrops()
    progress(`Stopping ${valkey.name} with ${record.active_roots_at_stop} active root runs.`)
    record.stopped = await this.#control(
      ['stop', '--time', String(VALKEY_RESTART.graceSeconds), valkey.id],
      VALKEY_RESTART.graceSeconds + 30,
    )
    const liveAtStop = this.metrics.counter('events_live')
    await delay(VALKEY_RESTART.downSeconds * 1000)
    record.live_events_while_down = this.metrics.counter('events_live') - liveAtStop
    record.restarted = await this.#control(['start', valkey.id], 60)
    const back = await this.sampling.readProbes()
    await delay(VALKEY_RESTART.settleSeconds * 1000)
    record.wakes_heard_after = liveWakesHeard(back, await this.sampling.readProbes())
    record.run_stream_drops = runStreamDrops() - dropsBefore
    progress(`${valkey.name} stopped: ${record.stopped}, back: ${record.restarted}.`)
  }

  /** One container command of a disturbance: whether it succeeded in time. */
  async #control(args, timeoutSeconds) {
    const result = await runContainerControlCommand(
      this.sampling.command,
      args,
      REPOSITORY_ROOT,
      null,
      timeoutSeconds * 1000,
    ).catch(() => null)
    return result?.exitCode === 0
  }

  /** The lines of one container's log since a moment that *keep* keeps, read as a stream; null when unreadable. */
  #logLines(container, since, keep) {
    return new Promise((resolvePromise) => {
      const child = spawn(this.sampling.command, ['logs', '--since', since, container.id], {
        cwd: REPOSITORY_ROOT,
        env: process.env,
        shell: false,
        stdio: ['ignore', 'pipe', 'pipe'],
      })
      const kept = []
      const read = (stream) => createInterface({ input: stream }).on('line', (line) => {
        if (keep(line)) kept.push(line)
      })
      read(child.stdout)
      read(child.stderr)
      child.once('error', () => resolvePromise(null))
      child.once('close', (exitCode) => resolvePromise(exitCode === 0 ? kept : null))
    })
  }

  /** The lines the containers of one service logged since a moment that hold a text; counts only. */
  async #linesOfService(service, since, text) {
    const containers = this.sampling.containers.filter((row) => row.service === service)
    const lines = await Promise.all(containers.map((container) => this.#logLines(container, since, (line) => line.includes(text))))
    return lines.includes(null) ? NOT_MEASURED : lines.reduce((sum, kept) => sum + kept.length, 0)
  }

  /** What the workers logged about their job streams since a moment, counted; null where a log could not be read. */
  async #workerLog(since) {
    const workers = this.sampling.containers.filter((row) => row.service === 'worker')
    const texts = Object.values(WORKER_LOG)
    const lines = await Promise.all(
      workers.map((container) => this.#logLines(container, since, (line) => texts.some((text) => line.includes(text)))),
    )
    return workers.length > 0 && !lines.includes(null) ? foldWorkerLog(lines.flat()) : null
  }

  /**
   * What the disturbance left behind, from the client's counters, the services' own lines and the
   * database: how often each run was taken over, and how the runs a stopped worker held ended.
   */
  async #judgeFault() {
    if (!this.faultRecord) return null
    const record = this.faultRecord
    // Every run the end of the decay stopped is unfinished; only one that waited for nobody and fell silent is lost.
    const lost = lostRuns(this.cutRuns)
    const failedAfterStop = this.metrics.counter('runs_failed') - record.runs_failed_at_stop
    const workerLog = await this.#workerLog(record.since)
    const takeovers = takeoverSummary(this.runData)
    const heldRuns = this.heldRunsOutcome
    const facts = {
      ...record,
      cut_runs: this.cutRuns,
      failed_after_stop: failedAfterStop,
      lost,
      takeovers,
      unfinished: this.metrics.counter('runs_unfinished'),
      worker_log: workerLog ?? NOT_MEASURED,
    }
    if (record.kind === VALKEY_RESTART.name) {
      const [outageWarnings, returnLines] = await Promise.all(
        [LIVE_WAKES_LOST, LIVE_WAKES_BACK].map((text) => this.#linesOfService('api', record.since, text)),
      )
      return {
        ...facts,
        outage_warnings: outageWarnings,
        return_lines: returnLines,
        ...judgeValkeyRestart({
          apiProcesses: record.api_processes,
          failedAfterStop,
          liveEventsWhileDown: record.live_events_while_down,
          lost,
          outageWarnings,
          restarted: record.restarted,
          returnLines,
          runStreamDrops: record.run_stream_drops,
          stopped: record.stopped,
          takeovers,
          wakesHeardAfter: record.wakes_heard_after,
          workerLog,
        }),
      }
    }
    // The runs the stopped worker held: how many, and how they ended.
    facts.held_runs = heldRuns ?? NOT_MEASURED
    if (record.kind === VALKEY_LOSS_WORKER_STOP.name) {
      return {
        ...facts,
        ...judgeValkeyLossWorkerStop({
          failedAfterStop,
          heldAtStop: record.held_at_stop,
          heldRuns,
          lost,
          takeoverSeconds: record.takeover_seconds,
          takeovers,
          valkeyRestarted: record.valkey_restarted,
          valkeyStopped: record.valkey_stopped,
          workerLog,
          workerRestarted: record.worker_restarted,
          workerStopped: record.worker_stopped,
        }),
      }
    }
    return {
      ...facts,
      ...judgeWorkerStop({
        activeRootsAtStop: record.active_roots_at_stop,
        failedAfterStop,
        heldAtStop: record.held_at_stop,
        heldRuns,
        lost,
        restarted: record.restarted,
        stopped: record.stopped,
        takeovers,
        workerLog,
      }),
    }
  }

  async #judgeBaseline(report) {
    if (!this.baselinePath) return null
    try {
      const document = JSON.parse(await readFile(resolve(REPOSITORY_ROOT, this.baselinePath), 'utf8'))
      return judgeBaseline(report.comparison, normalizeBaseline(document))
    } catch {
      return { rules: [{ id: 'baseline_readable', status: 'failed' }], status: 'failed' }
    }
  }

  /**
   * The promises of the live channel, held against a report at one viewer per run where one is
   * named. A named report that cannot be read, was stopped early or has a red scenario is red: the
   * rule would otherwise stand as unjudged.
   */
  async #judgeLivePromises(report) {
    let references = []
    let usable = true
    if (this.viewerReferencePath) {
      try {
        references = normalizeBaseline(JSON.parse(await readFile(resolve(REPOSITORY_ROOT, this.viewerReferencePath), 'utf8')))
      } catch {
        usable = false
      }
    }
    const judgement = judgeLivePromises({
      bundledStreamsPerAccount: report.bundled_streams_per_account_max,
      comparison: report.comparison,
      picture: this.picture,
      references,
      revocation: report.revocation_probe,
    })
    if (usable) return judgement
    return { ...judgement, rules: [{ id: 'viewer_reference_usable', status: 'failed' }, ...judgement.rules], status: 'failed' }
  }

  async finishReport(residue, clientLoop, startedAt) {
    const { provisioning } = this
    const complete = provisioning.preflight_passed
      && provisioning.samplers_running
      && provisioning.accounts_created === provisioning.accounts_wanted
      && provisioning.tabs_open === provisioning.tabs_wanted
      && provisioning.collections_ready === provisioning.collections_wanted
    // From the first run on: what indexing the collections cost says nothing about runs.
    const coverage = this.fairness
      ? combinedCoverage(this.fairness.control.coverage, this.fairness.concentrated.coverage)
      : this.workloadRan ? standInCoverage(this.watchFrom, this.standInAfter) : null
    const input = {
      cancelProbe: this.cancelProbeResult,
      clientLoop,
      clientRssMax: this.sampling.rssMax,
      coverage,
      finishedAt: new Date().toISOString(),
      metrics: this.metrics,
      mix: this.mix,
      phases: Object.fromEntries(['rest', 'idle', 'ramp', 'plateau', 'decay'].map((name) => [name, {
        ...this.phases[name],
        gauges: this.sampling.gauges.get(name).summary(),
      }])),
      activeRoots: this.activeRootGauge.n > 0
        ? { max: this.activeRootGauge.max, median: this.activeRootGauge.median(), target: this.stage.roots }
        : null,
      limits: this.config.limits,
      loadMatrix: this.config.load_matrix,
      loadPicture: { ...this.picture, accounts: provisioning.accounts_wanted, tabs: provisioning.tabs_wanted },
      revocationProbe: this.revocationRecord ?? undefined,
      setup: {
        config_digest: this.configDigest,
        containers_by_service: this.stack.containers_by_service,
        latency_scale: this.stack.stand_in?.latency_scale,
        selection: this.stack.stand_in?.selection,
        settings: this.stack.settings,
        ...(this.fault ? { fault: this.fault.name } : {}),
        ...(this.reloadWave ? { reload_wave: this.reloadWave } : {}),
      },
      probes: this.probes,
      provisioning: { ...provisioning, complete },
      residue,
      runData: this.runData,
      runId: this.runId,
      samplers: this.sampling.facts(),
      stack: this.stack,
      stage: this.stageName,
      startedAt,
      stopReason: this.stopReason,
    }
    const report = buildReport(input)
    const baseline = await this.#judgeBaseline(report)
    if (baseline) report.baseline = baseline
    if (this.reloadWaveRecord) report.reload_wave = this.reloadWaveRecord
    const fault = await this.#judgeFault()
    if (fault) report.fault = fault
    const ratio = report.runs.success_ratio
    const counter = (name) => this.metrics.counter(name)
    const dropsOf = (stream) => streamDropsOf(report.client.total.stream_drops, stream)
    report.load_applied = judgeLoadApplied({
      activeRootsMedian: report.active_roots?.median,
      directFailures: counter('direct_rejected') + counter('direct_incomplete'),
      directStarted: counter('direct_started'),
      httpFailures: report.http.failures,
      phaseOverruns: phaseOverruns(report, this.stage),
      rejected: report.runs.rejected - (this.fairness?.concentrated.rejected.concentrated_limit ?? 0),
      offered: this.fairness ? this.fairness.control.offered + this.fairness.concentrated.offered : undefined,
      expectedOffers: this.fairness?.expected_offers,
      requests: report.http.requests,
      resultsUnreadable: counter('results_unreadable'),
      runStreamDrops: dropsOf('run_events'),
      runStreams: counter('run_streams_opened'),
      started: report.runs.started,
      stopReason: this.stopReason,
      strayFailures: counter('engine_stray_failures'),
      tabsOpen: provisioning.tabs_open,
      tabsSignedOut: counter('tabs_signed_out'),
      tabsWithStream: this.tabs.filter((tab) => tab.ready).length,
      targetRoots: this.stage.roots,
      userStreamDrops: dropsOf('user_events') + dropsOf('bundled'),
    }, this.config.load_applied, this.stage.min_active_root_share)
    for (const check of report.load_applied.checks) {
      if (!check.passed) progress(`Load not applied: ${check.id} ${check.value}, limit ${check.limit}.`)
    }
    for (const limit of report.limits) {
      if (limit.exceeded === true) progress(`Above a starting limit: ${limit.id} ${limit.value}, limit ${limit.limit}.`)
    }
    for (const rule of baseline?.warnings ?? []) progress(`Slower than the base, not red: ${rule}.`)
    const connectionBudget = this.workloadRan ? judgeConnectionBudget(report) : null
    report.connection_budget = connectionBudget ?? { status: 'not_run' }
    for (const rule of connectionBudget?.rules ?? []) {
      if (rule.status !== 'passed') progress(`Connection budget, ${rule.status}: ${rule.id} ${rule.current ?? rule.reason}, limit ${rule.limit}.`)
    }
    const livePromises = hasLivePromises(this.picture) ? await this.#judgeLivePromises(report) : null
    if (livePromises) report.live_promises = livePromises
    for (const rule of livePromises?.rules ?? []) {
      if (rule.status !== 'passed') progress(`Live channel, ${rule.status}: ${rule.id} ${rule.current ?? rule.reason}, limit ${rule.limit}.`)
    }
    const scenarios = judgeScenarios({
      baseline,
      connectionBudget,
      coverage,
      events: report.events_delivery,
      fault,
      livePromises,
      loadApplied: report.load_applied,
      provisioned: complete,
      residue,
      successRatioValue: ratio,
      workloadRan: this.workloadRan,
    })
    if (this.stageName === 'fairness') {
      report.fairness = this.fairness ?? { passed: false }
      scenarios.push({ id: SCENARIO.fairness, status: this.fairness?.passed ? 'passed' : 'failed' })
    }
    const written = { id: SCENARIO.report, status: 'passed' }
    report.scenarios = [...scenarios, written]
    try {
      const text = `${JSON.stringify(report, null, 2)}\n`
      const needles = {
        'administrator password': this.adminPassword,
        'clarification answer': this.config.clarification_answer,
        'temporary password': this.userPassword,
      }
      for (const [key, question] of Object.entries(this.config.questions)) {
        needles[`question ${key}`] = question
      }
      const forbidden = findForbiddenContent(text, needles)
      if (forbidden.length > 0) {
        throw new RunLoadStop(`The report holds forbidden content: ${forbidden.join(', ')}.`)
      }
      const path = resolve(this.reportDirectory, 'run-load-report.json')
      const temporary = `${path}.tmp`
      await writeFile(temporary, text, { encoding: 'utf8', mode: 0o600 })
      await rename(temporary, path)
      await chmod(path, 0o600)
      if (parseJson(await readFile(path, 'utf8'))?.run_id !== this.runId) {
        throw new RunLoadStop('The report did not read back.')
      }
    } catch (error) {
      written.status = 'failed'
      progress(`The report was not written: ${error instanceof RunLoadStop ? error.reason : describeFailure(error)}`)
    }
    await writeScenarioSidecar(report.scenarios, process.env)
    for (const scenario of report.scenarios) progress(`${scenario.id}: ${scenario.status}`)
    process.stdout.write(`${formatSummaryLine(report)}\n`)
    return report.scenarios.every((scenario) => scenario.status === 'passed')
  }
}

// ------------------------------------------------------------------ entry point

async function main() {
  const stageName = requiredEnvironment('INQTRIX_RUN_LOAD_STAGE')
  if (!STAGE_NAMES.includes(stageName)) throw new Error('INQTRIX_RUN_LOAD_STAGE is unknown.')
  const runId = assertVerificationRunId(requiredEnvironment('INQTRIX_VERIFICATION_RUN_ID'))
  const prefix = requiredEnvironment('INQTRIX_RUN_LOAD_ACCOUNT_PREFIX')
  if (!/^inqv-rl-[a-z0-9-]+-[0-9a-f]{16}-u$/.test(prefix)) {
    throw new Error('INQTRIX_RUN_LOAD_ACCOUNT_PREFIX is not bound to a run.')
  }
  const configText = await readFile(SCENARIOS_PATH, 'utf8')
  const config = validateConfig(JSON.parse(configText))
  const reportDirectory = requiredEnvironment('INQTRIX_VERIFICATION_REPORT_DIR')
  const lifecycle = oneLifecycleCallAtATime(
    new VerificationLifecycleClient({ reportDirectory, runId }),
  )
  const engine = new Engine({
    adminEmail: requiredEnvironment('INQTRIX_E2E_ADMIN_EMAIL'),
    adminPassword: requiredEnvironment('INQTRIX_E2E_ADMIN_PASSWORD'),
    baseURL: normalizeLoadSmokeBaseURL(process.env.INQTRIX_E2E_BASE_URL),
    baselinePath: process.env.INQTRIX_RUN_LOAD_BASELINE?.trim() || null,
    fault: faultNamed(process.env.INQTRIX_RUN_LOAD_FAULT),
    reloadWave: reloadWaveWidth(process.env.INQTRIX_RUN_LOAD_RELOAD_WAVE),
    command: process.env.INQTRIX_RUN_LOAD_ENGINE?.trim() || 'podman',
    config,
    configDigest: createHash('sha256').update(setupFingerprint(config, stageName)).digest('hex').slice(0, 16),
    lifecycle,
    prefix,
    project: process.env.INQTRIX_RUN_LOAD_PROJECT?.trim() || 'inqtrix-loadtest',
    reportDirectory,
    runId,
    stageName,
    userPassword: requiredEnvironment('INQTRIX_E2E_USER_PASSWORD'),
    viewerReferencePath: process.env.INQTRIX_RUN_LOAD_VIEWER_REFERENCE?.trim() || null,
  })
  const startedAt = new Date().toISOString()
  const loop = monitorEventLoopDelay({ resolution: LOOP_RESOLUTION_MS })
  loop.enable()
  const interrupt = () => engine.requestStop('interrupted')
  process.once('SIGINT', interrupt)
  process.once('SIGTERM', interrupt)
  // One tab's stray failure is a count in the report, not the end of the run.
  const survive = (error) => {
    engine.metrics.count('engine_stray_failures')
    progress(`A stray failure: ${describeFailure(error)}`)
  }
  process.on('uncaughtException', survive)
  process.on('unhandledRejection', survive)

  let residue = null
  let passed = false
  try {
    try {
      await engine.proveStack()
      await engine.ensureOwner()
      await engine.signInAdmin()
      await engine.provisionAccounts()
      await engine.provisionCollections()
      await engine.runRest()
      await engine.openTabs()
      const idleEnd = await engine.runIdle()
      if (!engine.stopped && stageName === 'fairness') {
        await engine.runFairness()
      } else if (!engine.stopped) {
        const plateauEnd = await engine.runRampAndPlateau(idleEnd)
        await engine.runDecay(plateauEnd)
      }
      if (!engine.stopped) {
        engine.enterPhase('cancel_probe')
        engine.cancelProbeResult = await engine.runCancelProbe().catch((error) => ({
          reason: describeFailure(error),
          status: NOT_MEASURED,
        }))
      }
    } catch (error) {
      const reason = error instanceof RunLoadStop ? error.reason : describeFailure(error)
      engine.stopReason ??= reason
      progress(`Stopped early: ${reason}`)
    }
    engine.probes.final = await engine.sampling.readProbes()
    engine.standInAfter = await engine.sampling.standIn('/admin/stats')
    await engine.harvestRunData()
    residue = await engine.cleanUp()
  } finally {
    loop.disable()
    // The monitor's own timer interval is in every value it records.
    const stall = (nanoseconds) => Math.max(0, Math.round(nanoseconds / 1e5 - LOOP_RESOLUTION_MS * 10) / 10)
    const clientLoop = {
      max: stall(loop.max),
      p50: stall(loop.percentile(50)),
      p99: stall(loop.percentile(99)),
    }
    try {
      passed = await engine.finishReport(residue, clientLoop, startedAt)
    } finally {
      engine.sampling.psql?.close()
      lifecycle.close()
    }
  }
  process.exitCode = passed ? 0 : 1
  // A socket or timer left behind must not keep the orchestrator waiting.
  setTimeout(() => process.exit(process.exitCode), 5_000).unref()
}

main().catch((error) => {
  process.stderr.write(`[run-load] The engine failed: ${describeFailure(error)}\n`)
  process.exitCode = 1
  setTimeout(() => process.exit(1), 1_000).unref()
})

