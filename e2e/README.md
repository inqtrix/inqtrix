# Verification profiles for browser and system testing

Browser, live-system, fault, collaboration-load, and web-edge checks share one
orchestrator:

```bash
node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON \
  --experimental-strip-types \
  tests/verification/cli.ts \
  --profile ui-fixture
```

External profiles do not start the product stack. When no external fixture is
supplied, `system-smoke` and `fault-injection` provision Run-ID-bound browser
accounts and documents against the already running active gateway;
`fault-injection` additionally starts a loopback-only controller for the exact
Compose services selected through `--container-engine`. The collaboration
service must have been explicitly recreated with
`INQTRIX_COLLABORATION_VERIFICATION_FAULTS=1`; the default is disabled and the
service must be recreated without that variable after the fault run.
`load-smoke` creates
four Run-ID-bound temporary
accounts, one collaboration document, shares, and 20 short-lived leases
through the public product APIs. `load-soak` creates 24 temporary accounts plus
the owner, runs a 30-minute mixed workload with scoped Podman network shaping,
and verifies real feature activity and resource recovery. The isolated
`edge-conformance` profile builds
both real web targets and starts only run-labelled synthetic local containers.

This harness supplies reusable release evidence; it is not by itself an
Enterprise-ready claim. A real Safari smoke run, production-scale external
capacity, supported network-shaping profiles, and any unavailable live
security/recovery matrix remain visible external gates.

## Profiles and engines

The scenario inventory in
[`tests/verification/scenario-inventory.ts`](../tests/verification/scenario-inventory.ts)
is the single source for profile membership and required Playwright tags.

| Profile | Engine adapters | Purpose |
| --- | --- | --- |
| `ui-fixture` | `ui-fixture-playwright` | Deterministic browser fixtures without an external product stack |
| `system-smoke` | `collaboration-playwright`, `editor-system-live` | Visible multiuser browser paths, role matrix, comments, navigation, and layout |
| `agent-desk` | `agent-desk-live` | Real research conversation: follow-ups, synthesis with web disabled, a subsequent Canvas report, tool activity, clickable citations, browser hygiene and scoped cleanup |
| `agent-recovery` | `agent-desk-live` | Scoped SDK faults, real model correction/projection, typed failures, cancellation, and restored runtime configuration |
| `fault-injection` | `collaboration-playwright` | Revocation, permission downgrade, lost acknowledgement, sidecar restart, outages, private anchors, and protocol rejection |
| `load-smoke` | `collaboration-load` | Run-ID-bound 20-socket/five-writer workload with automatic temporary-resource provisioning |
| `load-soak` | `collaboration-load` | Resource-guarded 30-minute, 25-identity mixed workload with scoped network phases and real product APIs |
| `load-capacity` | `collaboration-load` | Fixed high-capacity, latency, lease-rotation, restart, and reconstruction workload |
| `edge-conformance` | `web-edge-containers` | Black-box parity of the packaged Python and nginx web edges |

The six engines remain focused adapters. Profiles own selection, preflight,
run identity, reporting, and cleanup instead of each engine claiming an
independent completion status.

The live browser engines look for German labels. Account pages show the
account's saved interface language or English, never the browser language.
The engines therefore save German on the temporary accounts they create and
require it of the admin and tester accounts, whose preferences they only read
because a save replaces the whole preference row: a borrowed account without
German as its saved interface language stops the run right after login,
before any paid step.

One choice does stick to a borrowed account. The research composer and the
Agent Desk start with the report profile and the Stufe the user picked last,
and the desk saves that pick to the account like any other preference. The
`agent-desk` engine chooses Stufen in the visible run setup, so it reads the
tester account's last choices at its start and chooses the noted Stufe again
through the Agent Desk at its end, waiting for the save that carries it. An
account that had no saved Stufe keeps the published default afterwards,
because the interface cannot store "no choice". The opening turn chooses the
review tier `gruendlich` explicitly, so the conversation does not depend on what an
earlier run or the account owner picked last. The engine never chooses a
report profile and never writes one.

## npm integration contract

The root `package.json` exposes these stable integration points:

```text
npm run verify:list
npm run verify:tooling
npm run verify:ui-fixture
npm run verify:system-smoke
npm run verify:agent-desk
npm run verify:agent-recovery
npm run verify:fault-injection -- --container-engine podman
npm run verify:load-smoke
npm run verify:load-soak
npm run verify:load-capacity -- --fixture /protected/load-fixture.json
npm run verify:edge -- --container-engine podman
# or: npm run verify:edge -- --container-engine docker
```

Each entry calls the one orchestrator (`tests/verification/cli.ts`) with its
profile; `verify:tooling` runs the offline tests of the tooling itself. The
exact commands stand in the `scripts` block of the root `package.json` and
are not repeated here; `npm run verify:list` prints every profile with its
scenarios.

To repeat the collaboration scenarios of `system-smoke` or `fault-injection`
in one browser project, set `INQTRIX_E2E_PLAYWRIGHT_PROJECT` to its name, for
example `python-gateway-webkit-desktop`; the scenarios of that project still
run in their order. Such a run does not cover the other projects, so its report
does not count as a pass of the profile. When a collaboration scenario fails,
its result carries a `browser-console.txt` attachment with the errors, warnings
and page errors of every page of both accounts and the values of all their
arguments, such as the component stack of the app's error screen; the values
of authorization headers, bearer credentials, cookies, and of URL parameters
and JSON keys named for a token, secret, password, code or state are replaced,
and each line is cut at 20 000 characters. Before each scenario the run waits
until no account has more than 16 collaboration session leases in the last
minute, so it stays near 20 against the service's limit of 30; the scenario's
timeout grows by the wait, so the wait does not shorten it. The run's log ends
with a line on the highest leases per account and minute and the time waited,
and with a line on the document switches: how many, and the median and highest
time from the click on a document in the sidebar until the editor names it.

For diagnostics, the same orchestrator can be invoked directly:

```bash
node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON \
  --experimental-strip-types \
  tests/verification/cli.ts \
  --list

node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON \
  --experimental-strip-types \
  tests/verification/cli.ts \
  --profile system-smoke \
  --fixture /protected/e2e-fixture.json
```

Supported orchestrator controls are `--profile`, `--fixture`,
`--container-engine`, `--run-id`, `--preflight-only`, `--list`, and `--json`.
`--fixture` is rejected for `load-smoke` and `load-soak`; their private session
fixtures are generated inside the run directory and removed before completion.
`--container-engine` accepts only an explicit `podman` or `docker`; there is no
automatic selection or fallback. It is mandatory for generated
`fault-injection`, `load-soak`, and `edge-conformance`; load-soak specifically
requires Podman with a Podman machine for namespace-scoped shaping. Every shaping
step runs `tc` in the collaboration container's network namespace through
`podman machine ssh sudo nsenter`, so the machine needs `tc`, `nsenter` and the
kernel's `prio`, `netem` and `flower` traffic-control support. On a host that
runs Podman without a machine, as Linux usually does, the run stops at its first
shaping step, before the mixed workload starts; the temporary accounts, the
document, the shares and the leases created before it are removed by the run's
cleanup. Playwright grep, project, reporter, worker,
and file overrides are intentionally not accepted by this entrypoint.

## Log inspection

A run started with `--container-engine` ends by reading the logs of the `api`,
`worker`, `web` and `collaboration` containers of the canonical stack in the time
window of the run, stopped containers included. The binding to the run is that
window: other activity on the stack during the run counts as well. The result
stands under `logInspection` in `report.json`: lines, levels, lines that are not
JSON, missing required fields, and masked message templates of warnings and
errors. It never stores a log line.

`system-smoke`, `load-smoke` and `agent-desk` fail on a line at
`ERROR` or above, on a broken log contract and on a service that stopped during
the run. `fault-injection`, `load-soak`, `load-ramp` and `load-capacity` provoke
failures on purpose and check the contract only. `agent-recovery` is not inspected,
because it recreates `api` and `worker` while cleaning up. The block Hocuspocus
prints when a hook rejects an update is counted as library text, not as a broken
contract; any other text line is one.

The inspection reports `not_run` with a reason when it has no foundation: no
`--container-engine`, no `api` or `web` container, an empty log, a log that starts
later than the run because it was rotated or the clocks differ, or logs in text
format. A run that selected a container engine then ends as `blocked`, never as
`passed`. The npm scripts of the four profiles above select Podman; with Docker,
pass `-- --container-engine docker`.

Two of these conditions are known before anything runs, so the preflight asks
them first (check `log-inspection`): more than one Compose project on the stack
file, stopped containers included, and a missing `api` or `web` container. Such a
run is `blocked` before its first scenario instead of after its last one. Stopped
containers of a second project on the same stack file, a measurement stack for
example, have to be removed first; `--preflight-only` shows the check without
running a scenario.

## Run lifecycle

The `agent-recovery` profile requires a healthy, idle canonical local Podman
stack and the normal protected tester credentials. Supply its original stack
environment-file paths through `INQTRIX_E2E_STACK_SECRETS_FILE` and
`INQTRIX_E2E_STACK_CONFIG_FILE`. These files are passed unchanged to Compose;
the verifier does not read their contents. A stack started with more than the
stack file and these two files (an overlay, Compose profiles, a Compose
provider) names its own Compose call instead: `INQTRIX_E2E_STACK_COMPOSE` is
the path of an executable that runs Compose for that stack and takes only the
Compose arguments; the verifier then passes the fixture's overlay and the
`up` command through it, and the two environment-file variables are not
needed. The profile temporarily mounts a
Run-ID-scoped SDK fault fixture into the existing API and worker, and the
shared cleanup ledger restores their normal commands. Other requests continue
through the original SDK method. No alternative application stack is created.
The temporary seam controls both APIs of the OpenAI SDK client that the Azure
adapter builds: `responses`, which every model with an OpenAI card uses, and
`chat.completions`, which a model without a card uses.
The conversation-originals scenario stores four visible turns, placing the
initial requirements beyond the history preview. The preview links to the
original question. The model must read that question in full, with no open
continuation, and recover all three values. A search alone cannot establish
that the model read the original.
The bulk-handover scenario uses one explicitly enabled, synthetic search result
longer than 60,000 characters; the real answer model must see its late fact.
The fixture intercepts only that exact Run-ID-scoped synthetic search; all other
searches keep their configured provider. Together with the projection scenario,
these cases distinguish full transfers from budget-driven reductions.
The ordinary memo scenario carries no fault marker recognized by the SDK seam.
Set `INQTRIX_E2E_MANUAL_NORMAL_CASE=1` to submit that request through the in-app
browser: the same engine publishes its owned session and prompt in
`manual-normal-case.json`, waits for the matching native run, and registers it
in the existing cleanup ledger. Its memo needs both factual and visual review.
Set `INQTRIX_E2E_MANUAL_SOURCE_CASES=1` to submit the conversation-originals
and bulk-handover requests through that same in-app handover. Existing seeded
turns cannot satisfy the wait: it matches the current reviewed prompt marker.
Unexpected failures retain their owned session during the same bounded visual
review hold; `browser-failure.json` names the affected case and session for
live inspection before the common cleanup runs.
The manual submission wait polls once per second within the same bounded
deadline; a human review must not produce a continuous burst of history reads.
Runtime logs are retained before restoring the fixture containers so a
navigation failure can be correlated with the backend that actually served it.

Argument repair and context projection include real calls to the configured
model after fault injection. Other responses are explicitly synthetic protocol
fixtures: their reported tokens and calculated trace prices are not performance
or real-cost measurements. SDK call counts and request fingerprints are saved
alongside the ordinary report and screenshots.

Archive scenarios prepare captured text through the real store and direct the
first reads through the scoped SDK seam. The tail fact is absent from the first
window and from the request; only a later version-bound read makes it available
to the real answer generation. Catalogue continuation similarly reaches a source
beyond the first page. These scenarios establish storage and read integration,
not autonomous retrieval strategy quality. Inspect their actual tool content and
visible answers together before accepting them.

The cancellation case waits for the visible provider capacity status after
a throttled request and presses Stop before a second attempt starts. It
checks the SDK call count and records the time to terminal state and visible
feedback using a monotonic clock.
Firefox and WebKit then read the same persisted recovery answer, typed failure,
and cancelled run through their own authenticated browser sessions. These are
cross-browser rendering checks, not additional provider fault executions.
The long failure message is also measured at an actual 390-pixel viewport in
Firefox and WebKit, with visible bounds and keyboard-operated step details.

The `agent-desk` profile uses real providers for an entire saved conversation:
three research questions, a corrected planning constraint followed by a synthesis
with web disabled, and a subsequent Canvas report from those earlier exchanges.
The first two questions ask for research in so many words and must start new
research. The third asks to check the current official guidance; it must
consult a source in that turn, either new research or a re-read of what the
conversation already researched (`read_evidence`/`read_context`), and both
follow-up answers must render at least one citation. An answer from the
model's memory alone meets neither.
Set `INQTRIX_E2E_MANUAL_CONVERSATION=1` to submit each question in the in-app
browser. The engine publishes its session, exact prompt and intended web control
state in `manual-conversation-turn.json`, for the opening and the tenth turn also
the Stufe to choose, and registers the resulting native run with the shared
ledger. Each submission has a bounded five-minute wait.
`conversation-runs.json` and the per-turn event files retain the native run IDs,
artifact details and trace correlations for content review. Structural scenario
passes establish execution, source-tool use and persistence; they do not establish
factual correctness. Review the visible conversation and Canvas together with
the actual prompts, source results and writer output in Langfuse. In particular,
check that earlier conditions and evidence survive, and the corrected constraint
supersedes the original without changing unrelated facts.
Two further turns read an owned, indexed Knowledge document and a selected
Editor target. The originals are longer than ordinary text windows and contain
different final approvals. They are registered through the same resource ledger.
`document-originals.json` preserves the complete fictional material, identifiers
and hashes for same-run content review. The manual handover names the collection
or editor target to select through the native context menu. Questions contain no
round markers; the verifier keeps its own case identifiers outside the prompt.
Successful calls alone do not prove complete reading: inspect actual returned
ranges, subsequent model inputs and quoted content in the trace. The engine
additionally reads the run's published source coverage
(`snapshot.execution.source_coverage`) and requires the selected knowledge
original (R6) to be read completely with no open continuation or analysed
completely by the server (`snapshot.execution.document_analyses`), the editor
working version (R7) to be read completely with no open continuation, and the
anchor search to have scanned the whole working version. These are
expectations of the two questions, not product rules.
An eighth turn then asks, without any document pin, for a verbatim passage of
the approved guide's archiving section that no published answer quotes (its
review steps and who names a deputy) and where in the conversation it came
from. Only the saved originals of the document turns hold that text (their
kernel transcripts and the archives of their offloaded tool results), and a
search excerpt is too short for a verbatim quote, so the engine requires that
this turn searched and read such an original (`search_context`/`read_context`
with a `transcript` or `archive` source of the knowledge or editor turn in the
published coverage) and opened no document again: the materials a run
transferred are part of the conversation, re-authorized against current
rights on every read. Both documents share the archiving section word for
word, so which of the two turns the answer names belongs to the content
review.
A question the published answers already cover would be answered from those
answers first (conversation originals precede transcripts in the search
order) and would not exercise this contract.
A ninth turn selects the collection again and asks for a page-by-page summary
of an uploaded PDF. The fixture brings that file in the way the product does:
default library section, upload reservation, bound multipart upload, durable
upload operation; the worker's canonical parse is the only producer of its
text, and knowledge ingestion reserves that text by `asset_id`. The fixture
requires the asset to name the parser revision that prepared it and the
knowledge document to carry the same extraction facts (three pages, page two
without text). The PDF's second page is a scan-like page without a text layer
and the pages do not number themselves, so only the extraction facts the
reader shows can reveal the gap. The engine requires the attachment to be read
completely; whether the answer names the unread page instead of inventing its
content is part of the content review. The library asset is a registered
resource of its own: its deletion removes the original file and the derived
knowledge document, and review retention keeps it with the conversation.
A tenth turn runs in the tier `tief` (the manual handover names the tier; in
the in-app browser it is chosen under "Arbeitsweise" in the run setup). Deep
ends with the review role — a bounded child run of the kernel under the work
profile `review`. The engine requires exactly one such child (`work_profile`,
origin key `role-review`), a stored typed verdict (`work_result`) with a
non-empty read basis that includes a document of the turn, no answer artifact
and no answer event on the role run, only profile tools in its tool events, one
`review_role` delegation row on the parent (and no role child where the
material fit one review call), an outcome record whose `review` is
`completed` with its `summary`, and no research in a turn whose documents are
both in the selected collection. The tenth question asks for the guide and the
attachment in full, and the engine requires each of them to be read or
analysed completely, as for the sixth turn. A read the role's handover refuses
is the contract working, since the refusal tells the role to name the gap
instead: it fails the turn only when a refused knowledge-document read
(`read_project_document`) stands beside a document of the turn the role never
re-read, because the events of a document read do not name its target; every
other refusal is logged as a warning line. A progress line says whether the role re-read a document the turn took
in by analysis alone, which shows that analysed documents are released to the
role. The events of the role run are saved as
`events-R10-review-role.json`. Whether the verdict is right, what the role
re-read and what the revision changed belong to the content and trace review.

Every completed turn records the review its Stufe owes in the outcome record:
`completed` where the level owes one, with a known `basis` and its reader
text, `waived` where the Stufe skips it. A review that was owed and gave no
usable verdict (`unavailable`) fails `agent.review-matches-tier` with the turn
named; it does not stop the conversation, so the turns after it are still
measured. Two reasons are a warning instead, because nothing is broken when
they occur: a verdict that negates a flag and names no reason for it
(`inconsistent`), and a review role that reaches its tool budget before it
judges (`budget_exhausted`). The warning holds only while the record carries
the reason (for `inconsistent` also the flags in `unexplained`) and the reader
text names it, and for at most two turns of one conversation; a third fails
the scenario. A scenario that passed inside this band says so in its reason
in the report, with the ceiling and the turns counted, and the run summary
prints that note. A turn's review is judged before the turn's other
expectations, so a turn that fails one of those still counts here and in the
band. For every review the surface shows, the answer block of its turn must
state the record's summary; every deviation stands as a line of its own in
the run's progress, because the scenario's reason in the report is one
bounded line whose cut says how much it left out. The rule lives in
`tests/verification/fixtures/review-outcome.mjs` and is tested without a stack.

Three scenarios cover the controls of the session itself. A researching turn
is stopped through the visible Stop control; it must end cancelled, and so
must the delegated work that was still running when the Stop arrived (work
that had finished before keeps its outcome); the conversation must show that
it was stopped, and
the next turn must complete in the same session
(`agent.conversation-stop-continue`). A session renamed by hand in the session
list keeps that title through the next turn, on the server and on the page
(`agent.conversation-manual-title`). The Canvas report copies as Markdown that
is the stored report unchanged, followed by the AI notice
(`agent.conversation-canvas-copy`).

A turn that cannot be submitted or never ends stops the conversation. A
turn that completes but misses one of its expectations fails its scenario
(and with it the run) and is logged, while the later turns still run and are
judged on their own, so one early miss does not hide everything after it.

Firefox and WebKit then open the same persisted conversation and its
Canvas report through their own authenticated browser sessions. They verify the
revised planning facts and source-policy display without additional provider
calls. Review their saved screenshots together with the in-app live inspection.

Set `INQTRIX_E2E_RETAIN_REVIEW_DATA=1` for an explicitly requested handover of
the Agent-Desk conversation to its owner. Marked conversations, their runs and
associated review documents, knowledge collections or library assets remain
accessible after verification. Active runs still settle through the normal
cancellation path.
Authentication sessions, credentials, processes and unmarked technical fixtures
are cleaned normally. The cleanup ledger records `retained`, and the report
publishes its retained-resource count and status separately from `clean`.
The report schema is version 6. Without this opt-in, normal cleanup applies;
retention is not supported by the controlled recovery profile.

Set `INQTRIX_E2E_HEADED=1` to watch the primary Chromium window during
`agent-recovery` on a desktop with a display. The default is headless.
The Firefox and WebKit checks of persisted results remain headless.

For in-app visual inspection before cleanup in either agent profile, set
`INQTRIX_E2E_VISUAL_REVIEW_SECONDS` to at most 600. Creating `visual-review.done`
inside that run's report directory releases the bounded hold early. It does not
mark any scenario as passed; UI content and traces still require review.

Every execution has a machine-readable `inqv-…` Run ID. The orchestrator:

1. validates the selected profile and scenario inventory;
2. runs every selected adapter preflight before starting any engine;
3. records child processes or exact run-labelled container resources
   immediately in a cleanup ledger;
4. executes adapters in the profile's declared order; a red adapter does not
   stop the later ones, and before each later adapter the ledger cleans what
   the earlier ones left open, ending the run as `cleanup_failed` instead of
   starting the next adapter when that cleanup fails;
5. accepts product-resource registrations from a live child over a private IPC
   channel and acknowledges them only after the ledger has been flushed;
6. terminates registered processes on interruption or failure;
7. runs cleanup in reverse registration order;
8. writes the final report and cleanup state.

Reports live under:

```text
e2e/.results/verification/<run-id>/report.json
e2e/.results/verification/<run-id>/cleanup-ledger.json
```

Both files use mode `0600`. The report schema is version 6 and records the
Inqtrix version read from `src/inqtrix/version.py`, the profile, selected
engines, scenario records, source revision and dirty-state flag, explicit
status values, preflight results, adapter exit metadata, and cleanup state.
The CLI summary prints the same Inqtrix version and lists every skipped
scenario with its reason. Scenario records use exactly:

- `passed`: the selected engine explicitly reported that scenario as passed;
- `failed`: that scenario ran and failed, or stands on a step of the same run
  that failed; the engine gives the reason;
- `skipped`: the engine left the scenario out for the reason it gives (today
  only the guest-link matrix of `system-smoke` without HTTPS or enabled guest
  links); it never counts as covered, and `INQTRIX_E2E_REQUIRE_GUEST_LINKS=1`
  turns it into a failure;
- `blocked`: the owning engine failed preflight and never started;
- `not_run`: the profile selected the scenario, but it was not measured: the
  run ended before it, or a browser it needs did not measure it. An engine that
  ends early leaves these `not_run`; no other scenario is marked failed in their
  place, and the engine's own status keeps the run red;
- `not_applicable`: the scenario belongs to another profile.

Engines report through one writer, `tests/verification/fixtures/scenario-sidecar.mjs`,
which also keeps an engine's verdicts (`createScenarioBook`): a failure keeps its
first reason and is never replaced by a later pass.

An exit code of zero without complete explicit scenario results is converted to
an execution failure. Missing results are never inferred as passed, and
scenarios after an early failure inside an adapter remain `not_run`; the later
adapters of the profile still run.

Reports never contain
environment dumps, command arguments, fixtures, browser storage state,
credentials, account emails, user/owner/recipient identifiers, cookies, CSRF
values, leases, or tokens. Cleanup-ledger labels describe only the resource
kind and current-run scope, never its product identifier. Sensitive keys,
bearer values, guest-link values, URL secrets, and sensitive environment values
are redacted before persistence. Child stdout and stderr also pass through the
same bounded line redactor before reaching the operator terminal.

Final statuses are unambiguous:

- `preflight_passed`: `--preflight-only` completed and no engine ran;
- `blocked`: a prerequisite failed before execution;
- `passed`: every selected adapter passed and cleanup completed;
- `failed`: an adapter failed, also when the run was interrupted afterwards;
- `cleanup_failed`: cleanup failed, regardless of the engine result;
- `interrupted`: the run received an interrupt or termination signal before
  any adapter failed.

Exit codes are `0` for `passed`/`preflight_passed`, `2` for `blocked`, `3` for
`cleanup_failed`, `130` for `interrupted`, and `1` for execution failure.

## Web-edge container engine

The opt-in edge profile builds `web-python` and `web-nginx` from the same
`deploy/docker/Dockerfile.web`, starts a synthetic private backend and one
isolated network, and exercises both adapters through random loopback ports.
It covers SPA/static cache behavior, SSE, duplicate cookies, hop-by-hop header
removal, chunked body limits, binary WebSockets, backend recovery,
non-root/read-only execution, and normalized guest/share-link security and log
redaction.

Python removes dynamically nominated request hop fields. Stock nginx has no
generic directive for removing an arbitrary field named by `Connection`, so it
fails such malformed requests closed with HTTP 400; known protocol options
continue normally and fixed hop fields are stripped. The shared security
contract is that a nominated or fixed hop field never reaches the next hop.
An adapter may independently emit `Connection` for its own downstream
HTTP/1.1 link, so conformance distinguishes that from observable upstream
fields such as `Keep-Alive` and `Trailer`.
The trusted application upstream must not emit an arbitrary response field
nominated by `Connection`: Python removes such fields defensively, while stock
nginx can only remove the fixed protocol fields without an additional header
filter module.

No environment or secret file is read. Container commands use argv arrays and
their bounded output remains in memory; raw container logs are neither printed
nor persisted. Containers, network, and final run image tags are registered
before creation and removed in reverse order. A final label query requires
zero residual resources. Missing engine selection or an unreachable selected
engine is `blocked` with exit code 2, never a passing skip.

## UI fixture engine

`apps/research-desk/playwright.frontend.config.ts` runs the specs in
`apps/research-desk/browser-tests/`, among them
`editorCollaborationLifecycle.spec.ts` and `editorBodyChanges.spec.ts`, against
local Vite fixtures. It uses npm to resolve Vite and writes Playwright
artifacts beneath the current Run ID. It requires no application account or
external service. The collaboration specs (`editorCollaborationReconnect.spec.ts`
and `editorCollaborationSending.spec.ts`) start the real collaboration sidecar
inside the Playwright worker, with a store double behind it, and carry each
page's socket to it frame by frame, so they can assert which updates a page
sent, which the service acknowledged, and what the store holds. The page-exit
scenarios connect through a local relay instead, so the frames a page writes
while it unloads are the engine's own, and the page starts each reload itself
(`e2e/leave-question.ts`): Playwright's own reload in Firefox runs none of the
page's `beforeunload` handlers and keeps its sockets open until `pagehide`,
which a reload the page starts does not. Every scenario must pass in desktop
Chromium, Firefox, and Playwright WebKit unless the inventory declares it for
Chromium alone. The input method composition across a reconnect is such a
scenario: it is driven through the Chromium DevTools protocol, and the other
engines skip it.

Every run starts its own fixture server and never takes over a server that is
already running: on a port in use the run stops before the first test. The
port is 5187 unless `INQTRIX_UI_FIXTURE_PORT` names another one, so two
working copies of the repository can run their specs side by side, each
against its own code. A run of a single spec, a single test or a single
browser exits with status 1 even when every test it ran passed: the scenario
reporter judges the whole `ui-fixture` inventory, and a scenario the run did
not attempt counts as failed. For such a partial run add `--reporter=line`
and read its counted summary line.

## Collaboration Playwright engine

The external-stack scenarios live at
`e2e/scenarios/collaboration.system.spec.ts`. `playwright.config.ts` selects the
profile inventory and runs each selected scenario across all three configured
transports with:

- Chromium desktop and mobile;
- Firefox desktop;
- Playwright WebKit desktop.

The genuine IME scenario uses Chromium's CDP composition API and is declared
Chromium-only in the inventory. It is removed from Firefox/WebKit selection,
not skipped at runtime. Playwright WebKit is engine coverage and does not
replace the mandatory real-Safari smoke gate for a supported Safari release.

Without `--fixture`, `system-smoke` creates its own active-gateway fixture and
`fault-injection` does the same when an explicit container engine is selected.
Both save German on the generated collaborator and require it of the owner
(see "Profiles and engines"); the scenarios read labels only once the page's
`lang` attribute shows the run's language, because a fresh browser paints
English until the saved account language arrives.
The generated fault controller binds only to `127.0.0.1`, requires both an
ephemeral bearer and the exact Run ID, and can target only the run's declared
documents and the label-verified `web` and `collaboration` services of the
canonical Compose project. It exposes no product API. The sidecar installs its
deterministic fault-file and signal handling only when
`INQTRIX_COLLABORATION_VERIFICATION_FAULTS=1`; unset or `0` means no active
fault seam, and every other value is rejected at startup.

For explicit three-transport coverage, copy `e2e/fixture.example.json` outside
version control and pass its path with `--fixture` or
`INQTRIX_E2E_FIXTURE`. Storage-state files under `e2e/.auth/`
remain ignored and, on POSIX systems, must not be accessible by group or other
users (`chmod 600 …`).

All strict profiles require:

- distinct declared owner and collaborator UUIDs and browser storage-state
  files; the live session endpoint must confirm that both states resolve to
  those two different identities;
- disposable direct-edit, revocation, and suggestion documents;
- Vite, nginx, and Python-gateway URLs on distinct credential-free origins
  (`fixture.transports.python-gateway` or
  `INQTRIX_E2E_PYTHON_GATEWAY_BASE_URL`);
- observable transport identity at every endpoint.

`system-smoke` additionally requires the concurrent-edit and detached-transfer
documents.
`fault-injection` additionally requires the downgrade, reconciliation,
sidecar-outage, public-gateway-outage, protocol, and private-anchor documents
plus authenticated fixture controls. Generated fixtures create these resources,
seed each actor's private comment anchors, and generate the private AI proposal
through the visible UI with a deterministic response limited to that one
provider boundary.

Unavailable strict prerequisites are `blocked`; they are never converted into
skipped success. The scenario reporter also fails if a selected required
scenario is absent or skipped at runtime.

## Live editor system engine

`e2e/engines/editor-system-live.mjs` runs the account-level multiuser matrix. It
uses `INQTRIX_VERIFICATION_RUN_ID` for document IDs and artifact paths, opens
isolated browser contexts, and exercises sharing, permissions, suggestions,
comments, guest links when enabled, navigation, and responsive layout.

Required or optional environment variables:

```text
INQTRIX_E2E_ADMIN_EMAIL          required; no seed-account default
INQTRIX_E2E_TESTER_EMAIL         required; must identify a different account
INQTRIX_E2E_ADMIN_PASSWORD       required; no password default
INQTRIX_E2E_USER_PASSWORD        required; no fallback to the admin password
INQTRIX_E2E_BASE_URL             optional; defaults to http://localhost:8080
PLAYWRIGHT_EXECUTABLE_PATH       optional; Playwright resolves its browser otherwise
INQTRIX_E2E_REQUIRE_GUEST_LINKS  optional; `1` fails the run when HTTPS or guest links are missing, instead of skipping the guest-link matrix
```

The engine saves German on its four temporary accounts and requires it of the
admin and tester accounts before any scenario starts (see "Profiles and
engines").

The engine closes pages and contexts, deletes run documents, erases temporary
users, logs out normal account sessions, and closes the browser in `finally`.
Account, document, share/link, and session lifecycle responsibilities live in
the shared modules under `tests/verification/fixtures/`; the engine file keeps
the scenario interactions.

Product cleanup is durable from the parent orchestrator's perspective:

- documents are registered before creation and are deleted by their owner;
- shares and guest links are registered immediately after creation and are
  cleaned by deleting their Run-ID-bound document;
- temporary-user emails are deterministically Run-ID-bound, and each user is
  erased after the run through `DELETE /v1/admin/users/{id}`; its cleanup entry
  completes only once the erasure finished, read without a workspace because an
  account erasure belongs to none;
- each authenticated browser context first registers an exact-session cleanup
  target with the parent and then writes its transient `0600` Playwright
  storage-state file under `.cleanup-secrets` before continuing.

## Local collaboration load smoke

`load-smoke` uses the same product-resource IPC and cleanup ledger as the live
system engine. It needs `INQTRIX_E2E_ADMIN_EMAIL`,
`INQTRIX_E2E_ADMIN_PASSWORD`, and `INQTRIX_E2E_USER_PASSWORD`;
`INQTRIX_E2E_BASE_URL` defaults to `http://localhost:8080`. The owner creates
four deterministic temporary users, shares one Run-ID-bound collaboration
document with Edit access, and issues exactly five leases per temporary
identity. The 20 sessions are ordered across identities so the first five
writer sockets do not all represent one user.

Use HTTPS for the normal hardened cookie contract. A deliberately plain-HTTP
loopback/LAN test must set `INQTRIX_OIDC_INSECURE_DEV_COOKIES=true` in that
temporary test environment; otherwise the login response can succeed while a
standalone API test client correctly refuses to replay the `Secure` cookie.
Never carry this development escape hatch into production.

Over HTTPS with a throwaway certificate, trust that certificate instead of
switching verification off: set `NODE_EXTRA_CA_CERTS` to its file for the run,
or to the file of the local CA that signed it. `INQTRIX_E2E_IGNORE_HTTPS_ERRORS=1`
reaches every browser context and API session of the gates (they all take it
from `tests/verification/fixtures/https-errors.mjs`), not the load engine's own
requests. Without the trusted certificate its API latency probe fails, names
the certificate error and the way out that fits it: trust the certificate, use
a host name the certificate was issued for, issue a new certificate, or use
`https://` only for an HTTPS port.

The generated version-2 fixture contains only protocol fields required by the
load engine. It is atomically written with mode `0600` below the run's private
`.cleanup-secrets` directory, never copied into the report, and deleted after
the child exits. Accounts, sessions, shares, and the document are registered
before or immediately after creation, so parent cleanup still applies after
failure or interruption. `load-capacity` remains operator-provisioned because
its 1,000 sessions, HTTPS control plane, restart control, and lease-reissue
contract are environment-specific.

`load-soak` uses the same lifecycle with 25 distinct identities. Five writers
produce paced durable Yjs updates, five Suggest users create 50 mixed comment
threads, ten readers navigate repeatedly, and five users execute staggered
Research, Knowledge, Agent, and Chat activity. Six five-minute phases apply
normal, delayed, bandwidth-limited, lossy, and normalized network conditions
only to the selected collaboration container. Resource headroom is checked
before every phase; a post-quiet sample proves bounded memory, sockets,
database connections, and restart counts. Provider activity is limited to five
small workflows and a 5 USD usage-ledger budget.

On normal completion the engine performs these actions in `finally` and marks
the records complete. If the child fails, is interrupted, or is killed with
`SIGKILL`, the still-running parent replays the persisted ledger in reverse
order. There is no broad `ed_inqv-*` or `inqv-*@example.invalid` stale sweep,
because that could delete another concurrent verification run.
The harness deliberately exposes no automatic prior-run cleanup mode. If the
parent orchestrator itself is killed and leaves resources behind, an operator
must select that exact Run ID and clean it through the product's owner/admin
APIs; guessing by a shared prefix is not accepted.

Load behavior belongs exclusively to the two load profiles.

## Fault-control contract

Fault controls are authenticated `POST` operations whose URLs, response bodies,
and bearer values are never written to reports. They provide distinct
operations for lost durable acknowledgement, collaboration-sidecar outage,
public FastAPI gateway outage, status, restore, and sidecar restart.

The scenarios require observable effects rather than trusting controller
claims: browser close codes and decoded protocol state, unchanged projections
during outage, independent health behavior, exact-once reconciliation, and
successful recovery. A control response must expose its operation state and
fault layer without returning secrets.
