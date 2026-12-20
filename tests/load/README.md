# Collaboration load profiles

The load engine uses direct `ws` and Yjs protocol clients. It validates routed
rooms, authenticated access scope, complete Yjs sync, exact update hashes,
positive durable acknowledgement sequences, observer visibility, and
reconstruction.

The engine is not a separate quality claim. It is invoked through the common
verification orchestrator as `load-smoke`, `load-soak`, or `load-capacity`.

## Commands

The npm integration points are:

```text
npm run verify:load-smoke
npm run verify:load-soak
npm run verify:load-capacity -- --fixture /protected/load-fixture.json
npm run verify:tooling
```

The same profiles can be invoked directly for diagnostics:

```bash
node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON \
  --experimental-strip-types \
  tests/verification/cli.ts \
  --profile load-smoke

node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON \
  --experimental-strip-types \
  tests/verification/cli.ts \
  --profile load-soak \
  --container-engine podman

node --disable-warning=MODULE_TYPELESS_PACKAGE_JSON \
  --experimental-strip-types \
  tests/verification/cli.ts \
  --profile load-capacity \
  --fixture /protected/load-fixture.json
```

Use `--preflight-only` to validate the local smoke credentials or external
capacity fixture without provisioning resources or opening sockets. Use the
orchestrator's `--list` command to inspect the scenario inventory.

## Load-smoke

The smoke engine defaults to:

- 20 sockets;
- 5 edit-capable writers;
- 3 non-writer observers;
- at least 1 second of sustained writes;
- at least 2 acknowledged rounds per writer;
- visible-update p95 below 250 ms;
- durable-ack p95 below 500 ms.

The public smoke profile requires `INQTRIX_E2E_ADMIN_EMAIL`,
`INQTRIX_E2E_ADMIN_PASSWORD`, and `INQTRIX_E2E_USER_PASSWORD`. Its base URL is
`INQTRIX_E2E_BASE_URL` or `http://localhost:8080`. It creates four
Run-ID-bound temporary users, one collaboration document, four accepted Edit
shares, and five leases per temporary identity through real product APIs. The
resulting 20-session fixture and its health probe are generated automatically;
passing `--fixture` is rejected.

The default HTTP base URL is only a local-development path. Set
`INQTRIX_OIDC_INSECURE_DEV_COOKIES=true` for that temporary plain-HTTP stack,
or use HTTPS and retain the hardened `Secure`/`__Host-` cookies. Never enable
the development cookie option in production.

The internal engine still supports an explicit API-probe opt-out for focused
protocol diagnostics, but the public profile adapter does not add weakening
flags.

## Load-soak

The local soak profile runs for 30 minutes with 25 distinct authenticated
identities: five Edit writers, five Suggest commenters, ten View readers, and
five View users that create staggered Research, Knowledge, Agent, and direct
Chat activity through the real product APIs. It creates 50 comment threads
with replies, long Unicode content, resolved threads, and explicit orphan
anchors while readers repeatedly reopen the document and comment listing.

Six fixed five-minute phases cover normal networking, 100 ms and 300 ms added
latency, 2 Mbit/s bandwidth, 1% packet loss, and final normalization. Shaping
is applied only inside the exact canonical collaboration container's Podman
network namespace. A loopback, bearer-protected, Run-ID-scoped controller
performs shaping and authenticated 60-second session reissue; it stores no
credential or lease token in the fixture or report.

The profile samples every canonical Compose service before each phase. It
refuses more load at 75% Podman-machine memory, 80% PostgreSQL connections, or
80% aggregate CPU per allocated vCPU. After a 30-second quiet period it fails
on an unplanned restart, more than 10% retained stack-memory growth, database
pressure, or Collaboration sockets that do not return to the baseline. The
five staggered feature activities are additionally capped at 5 USD and must be
fully priced by the usage ledger. `--container-engine podman` is mandatory;
the profile does not shape the host or other containers.

## Load-capacity

Capacity mode fixes the following values and rejects overrides:

- exactly 1,000 sockets and 100 edit-capable writers;
- exactly 20 non-writer observers;
- visible-update p95 strictly below 250 ms;
- durable-ACK p95 strictly below 500 ms;
- loaded API p95 degradation at or below 20% from baseline;
- at least 30 seconds of sustained writes;
- at least 10 durably acknowledged rounds from every writer;
- fresh 60-second lease reissue and scheduled rotation;
- ungraceful sidecar restart and exact reconstruction on fresh observers.

Capacity mode rejects insecure TLS, API-probe opt-out, shortened observation
windows, and capacity, duration, round, or latency overrides. The API probe must
use HTTPS `/health`; every WebSocket must use WSS on exact path
`/collaboration`; the instance probe must use HTTPS at
`/collaboration/instance` on the same public origin.

## Fixture contract

The following operator-provided fixture contract applies to `load-capacity`.
Generate the version-2 fixture immediately before a run from real
collaboration-session responses and do not commit it. Capacity requires
`api_probe`, `instance_probe`, `restart_control`, and `session_reissue`. On
POSIX systems the orchestrator rejects a fixture that is accessible by group or
other users; use `chmod 600 /protected/load-fixture.json`.

Minimal structural example:

```json
{
  "version": 2,
  "base_url": "https://app.example.test",
  "api_probe": {
    "contract": "inqtrix-health-v1",
    "url": "/health"
  },
  "instance_probe": {
    "contract": "inqtrix-collaboration-instance-v1",
    "url": "/collaboration/instance"
  },
  "restart_control": {
    "base_url": "https://control.example.test",
    "authorization_env": "INQTRIX_LOAD_RESTART_TOKEN",
    "restart_path": "/v1/test/collaboration/restart"
  },
  "session_reissue": {
    "authorization_env": "INQTRIX_LOAD_REISSUE_TOKEN",
    "contract": "inqtrix-collaboration-session-reissue-v1",
    "lease_ttl_seconds": 60,
    "url": "https://control.example.test/v1/test/collaboration/sessions/reissue"
  },
  "sessions": []
}
```

Each session is the collaboration-session API response plus a unique opaque
`reissue_id`. Required fields are `room`, `lease_token`, `expires_at`,
`refresh_after`, `websocket_path` or `websocket_url`, `access`,
`initial_write_mode`, `protocol_version`, `schema_version`, and `user.id`.

The health probe must return the `inqtrix-health-v1` FastAPI schema as JSON.
HTML, redirects, generic JSON, and malformed payloads fail. The instance probe
must return `inqtrix-collaboration-instance-v1`, `Cache-Control: no-store`, a
non-empty instance identity, and a positive epoch.

The restart controller must terminate the sidecar without graceful close
frames and return only after a replacement is ready. The runner independently
checks the public instance probe before and after restart; controller-provided
before/after identity claims are not accepted as evidence.

The session-reissue controller obtains fresh sessions through the authenticated
product API. It must not fabricate leases or accept permanent login
credentials. Changed room, user, access, schema, protocol, or WebSocket path;
reused tokens; invalid refresh timing; and stale leases fail.
Rotation concurrency consists of independent per-client pipelines: each fresh
session is validated and synchronized to its existing socket immediately,
without waiting for other clients in the same concurrency group.

## Cleanup and secret hygiene

The load engine closes every original and fresh-observer socket and stops the
rotation supervisor in `finally`. Its child process is also registered in the
common cleanup ledger, so interruption triggers termination and reverse-order
cleanup.

For generated `load-smoke` and `load-soak`, the parent additionally records the
temporary fixture, account sessions, temporary users, shares, documents, and
soak-owned product resources. The
fixture lives only below
`e2e/.results/verification/<run-id>/.cleanup-secrets/` with mode `0600` and is
removed after the child exits. The final report and cleanup labels contain
neither credentials, account identifiers, session data, lease tokens, nor the
fixture path.

The orchestrator report contains only scenario IDs, status, timing, exit
metadata, and cleanup state. It does not persist command arguments, fixture
paths, sessions, URLs, headers, document content, authorization values, lease
tokens, cookies, or environment dumps. Generated lease/session/token fixtures
under `tests/load/` remain ignored; the checked-in example is nonfunctional.

Before a successful child exit, the load engine atomically writes explicit
per-scenario results to the orchestrator-owned sidecar. Smoke reports protocol,
durability, and reconstruction separately; capacity reports latency, lease
rotation, and restart/reconstruction separately. The parent accepts only known,
unique scenario IDs with `passed` or `failed`. If the runner fails before a
scenario is reached, that missing result remains `not_run`; it is never inferred
as passed. Soak reports its identity matrix, comments/navigation, network
phases, durability, feature activity, and resource recovery independently.

## Run load

`run-load` is a different kind of load: many signed-in users drive Research,
Knowledge, Agent and direct chat runs with the requests the surface sends,
against a running stack whose models are the provider stand-in from
`mock-providers/`. It costs no model money and makes no capacity claim by itself;
it produces numbers that can be compared between two states of the stack. It is a
profile of the common orchestrator, and it starts nothing: the stack's lifecycle
belongs to the caller.

```bash
INQTRIX_WEB_PORT=8081 \
podman compose -f deploy/compose/compose.stack.yaml \
  -f deploy/compose/compose.loadtest.yaml \
  -f deploy/compose/compose.loadtest-providers.yaml \
  -f tests/load/run-load/compose.run-load.yaml \
  --env-file <secrets-file> --env-file <config-file> \
  --profile knowledge --profile s3 --profile workers --profile collaboration \
  up -d --build

INQTRIX_E2E_BASE_URL=http://localhost:8081 \
INQTRIX_RUN_LOAD_STAGE=smoke \
npm run verify:run-load
```

| Input | Purpose |
| --- | --- |
| `INQTRIX_E2E_BASE_URL` | The stack's public origin. Its port must be published by the named Compose project |
| `INQTRIX_E2E_ADMIN_EMAIL`, `INQTRIX_E2E_ADMIN_PASSWORD` | The owner who creates the temporary accounts; created first on an empty stack |
| `INQTRIX_E2E_USER_PASSWORD` | The password of the temporary accounts |
| `INQTRIX_RUN_LOAD_STAGE` | `fairness` for paired offers, or `smoke`, `l05`, `l1` or `l2`: 3, 25, 50 or 100 active root runs. `l1-live` is `l1` with the load picture of the live channel, see below |
| `INQTRIX_RUN_LOAD_BASELINE` | Optional: an earlier report to hold this run against |
| `INQTRIX_RUN_LOAD_VIEWER_REFERENCE` | Optional, for `l1-live`: an earlier report at one viewer per run, such as one of `l1`, to hold the event reads per wake against |
| `INQTRIX_RUN_LOAD_FAULT` | Optional, no base report with it. `worker-stop` sends one worker SIGTERM half way through the plateau, kills it after 10 s and starts it again 30 s later. Every run it held when it went down must be taken over exactly once, through heartbeat silence and never through the reconcile, and complete; none may be lost. Needs at least two workers. `valkey-restart` stops the Valkey of the job queue half way through the plateau and starts it again 15 s later; it keeps nothing on disk, so it comes back empty. While it is down the run streams must go on delivering, over the 0.3-second poll of the API's tails, and none may end; each API process logs one warning and, once Valkey is back, one line that it reads the live wakes again; the API's probe must hear wakes over Valkey within the next 30 s. The workers must find the group of their job streams gone and create each one again exactly once, and the creator must resend the waiting jobs without a failure; the running jobs go on where they run, none may be resent by the reconcile or taken over, and no run may be lost or fail. Needs the `valkey` service. `valkey-loss-worker-stop` restarts Valkey in the same way and stops one worker as `worker-stop` does 30 s after Valkey is back. The groups must come back as after `valkey-restart`; every run that worker held must be taken over exactly once and complete on another worker, the last of them within 255 s of the stop: the lease of 75 s, the 120 s the reconcile waits beyond it, and the minute between two of its looks. No run may be taken over twice, lost or fail. Needs both |
| `INQTRIX_RUN_LOAD_STALL_MS` | Optional diagnosis of the API and the workers: name what holds their event loop for this long, in a log line per stall, instead of the 2 s of normal operation. No comparison: the finer probe costs time itself |
| `INQTRIX_RUN_LOAD_PROJECT` | Compose project, default `inqtrix-loadtest` |

Stages, the scenario mix, the questions, the think times and every other number
are assumptions of the capacity model. They live in
`run-load/scenarios.json` and nowhere else.

A comparison holds only between runs of the same setup, which the report records:
what the run takes from the scenario file (its shared settings and its own stage;
other stages, the notes and the load matrix stay out, so a new stage leaves the
base reports of the others comparable), the stand-in's latency and selection, the
replicas per service and the limits the operator's files set. So that each process carries about the
same load, `l05` runs with one API and one worker, `l1` with two of each
(`up -d --scale api=2 --scale worker=2`) and `l2` with four of each.

The Python gateway shares the requests between the API replicas. The nginx edge
(`-f deploy/compose/compose.web-nginx.yaml`) gives the same numbers within the scatter
of the runs, and the report does not tell the two apart.

The engine first proves the target. The base URL must be this machine and its
port must belong to the named project; the API and the workers must be wired to
the stand-in, which a check inside each container answers with one digit and no
value; the stand-in must be healthy except for the messages `scenarios.json`
accepts; and every sampler must read. Without that proof nothing is created, and
if a run finishes later while the stand-in saw no call, the load stops. A wrong
target would otherwise send the whole load to paid providers.

Then it creates one temporary account per browser and signs each in with at most eight
at a time; the tabs of an account share its browser session. A few accounts get a small
collection from `tests/eval/golden/corpus`. A
rest phase measures the stack with all of them signed in and no page open. Then the
tabs load the page, keep the user stream open and read the lists the page reads:
the quota every 25 seconds, a desk switch about every three minutes, and what the
user stream asks to refresh. After an idle phase, the number of active root
runs rises linearly to the stage's target and stays there as a closed loop: when
a run ends, another user without an active run starts the next one after a short
think time, with the scenario drawn from the mix by a fixed seed. Direct chats run
beside it as an open stream and count as no root. A person answers gates after a
think time, and one gate in ten stays open for two minutes; meanwhile the stream
of a parked run is closed and its events are polled every 15 seconds, as on the
surface. After the plateau no run starts any more, the rest may finish within the
decay, and what is still active then is cancelled and counts as not finished.
Finally a few research runs are cancelled at once on a quiet stack while their
searches are in flight, to time how soon those provider calls are gone and whether
the client hung up on them.

### Paired provider pressure

Set `INQTRIX_RUN_LOAD_STAGE=fairness` on the isolated stack with two API
processes, three workers and one calibrated stand-in. Run it separately
from ordinary load measurements, without another fault or a baseline.
Use the normal personal limit. The orchestrator provisions fresh accounts.

Here the ramp and plateau are equal offer windows, each followed by a drain.
The first spreads every fifth offer across different accounts. The second
sends that fifth to one account. The same seeded schedule draws the other
four from a disjoint pool by Zipf rank without replacement within each batch.
Open, queued, running and parked peaks are sampled from root events at
offer times. Running peaks are also reported for the fifth offers alone. The schedule
does not replace refused offers. Only personal refusals of the concentrated
fifth are expected. They remain in the raw totals. The load criterion is the
fixed offer count, since completions must not determine who sends next.

The `fairness` section joins worker waits by a temporary root digest, including
children, and reports only aggregates. Physical attempts include a 429 with
no usage. Waiting for admission without dispatch counts only toward wait
statistics. Each window must see the provider
reject requests both during the wave and at full occupancy, start at least
150 research runs and finish
every accepted run. Immediate admissions count as zero. Each window compares
the 95th percentile of provider waits for fast and deep agent runs. The fast
percentile must be no higher. The comparison group's percentile must increase
by less than 20 percent. A zero reference or missing observations cannot pass.

The samplers read from outside the application and only ever counters: Postgres
through one long-lived read-only session, the cgroup of every container of the
project, the broker's command count, the stand-in's statistics, and the probes of
the API and the workers where `compose.run-load.yaml` started them. A value that
cannot be read stays `not_measured`, never zero. Monotonic counters are read at
the phase boundaries, levels on their interval. The samplers are part of what they
measure: every reading is a container exec or a query.

`run-load-report.json` in the run's report directory holds the rest, idle, ramp and
plateau values apart, the actual mix, transactions per provider call and per run net
of the idle rate, new connections per minute, connections, threads, anonymous
memory and CPU per container, slot occupancy and wait per lane, events written and
delivered per second, the delivery delay from an event's commit to its receipt, what
the streams lost or repeated, lock samples, the cancel time, the stand-in's coverage
and the probe values. The loop lag of a phase is the difference of two readings of a
fixed histogram, and a stall counts the wake-ups it swallowed, so a percentile is a
share of the time. `unit_costs` divides what differs between two phases by what
differs between them: a tab by comparing idle with rest, a running slot and an active
root by comparing the plateau with idle. `limits` shows the starting limits of the
capacity model next to the measured value; they are not judged until they are
confirmed. `load_matrix` names the axes of the load and where each number comes from.
Each phase holds `runs_table_updates`: the writes to run rows between its two ends, the
renewals of the leases of running jobs among them, from `pg_stat_user_tables`, and the share
of them that stayed on their page as a HOT update; and `lease_renewal`, from the probes of
the workers: the statements and rows those renewals cost per second, and the rows they skipped
because another transaction held them, which the next beat renews. `runs.takeovers` says how often
the runs of the load were taken over from a holder whose lease ran out: per run, the claims
beyond the segments it opened, since only a claim that opens a segment writes the run's
start or resume event. With a disturbance, `fault` holds what the workers logged about their
job streams, how many runs the stopped worker held and how they ended, and how many
seconds after the stop none was left to it. For each run the end of the decay stopped,
`fault.cut_runs` holds the status the server gave, the seconds without an event and whether
the run waited for its person; `fault.lost` counts those that waited for nobody and stayed
silent as long as the slowest takeover takes. Only those fail `no_run_lost`: a person who
takes longer than the decay lasts cuts a run without losing it. The id of each such run is
in the progress lines, never in the report.
The live answer is counted apart from the events, so it leaves the event rates
comparable with runs before it: `answer_frames`, `answer_bytes`, `answer_live_gaps` and
`answer_degraded` among the client counters, and per API process in each phase
`answer_forwarding`, the frames it handed its viewers with the mean, 50th and 95th
percentile of the time from the answer writer to the viewer. Those come from the
probe's histogram at the phase ends; a percentile is the upper bound of its bucket.
The transactions per run are only reported: across three runs of the same code they
moved by 17 %, because the mix of short and long runs and what the window cuts off
move a count of runs far more than the code does, while the transactions per
provider call moved by about 3 %. A report holds counts, durations and route names;
one that holds a question, an address or a password is not written at all. The run
ends with one counted line:

```text
RUN-LOAD SUMMARY stage=smoke roots_started=... completed=... failed=... success_ratio=... tx_per_run_net=... tx_per_call_net=... conn_new_per_min=... sse_lag_p50_ms=... sse_lag_p95_ms=... residue=... unmatched_share=... synthesised_replies=... tool_calls_dropped=... cancelled=... unfinished=... events_lost=... events_duplicated=... rejected=... http_failures=... active_roots_median=... loop_lag_p99_ms=... latency_scale=...
```

### The load picture of the live channel

Four parameters of a stage say how the load uses the live channel. Without them a
stage keeps the picture it always had, so an old report stays comparable:

| Parameter | Default | What it does |
| --- | --- | --- |
| `viewers_per_run` | 1 | So many streams over `/v1/runs/{id}/events` follow each active root run, all with its owner's account: its driver's own, which counts the events, and the rest as further windows that read every frame until the run ends |
| `tabs_per_user` | 1 | So many of the stage's `tabs` share one account and its browser session. The stage then has `tabs / tabs_per_user` accounts, and an account runs one root at a time from one of its tabs |
| `bundled` | `false` | Each account holds one stream for all its tabs, `/v1/events/stream`, with the user's invalidations and its active runs as subscriptions, as the desk's control tab does. Every tab gets the invalidations and reads its lists as before. When the account's runs change, the stream ends and opens anew from its cursors, so two are never open at once and the tabs read no list for it; a stream that dropped opens again after a pause. Without it every tab holds its own user stream |
| `revocation_probe` | `false` | Times how soon a revocation ends a stream, see below |

Only `l1-live` sets them: three viewers per run, three tabs per account, bundling and
the probe, all else as in `l1`, every size an assumption. The scenario file refuses the
parameters on any other stage, because the orchestrator lists the scenario of the
promises for this stage alone.

Each phase of every report carries what the live channel costs:

| Field | What is counted |
| --- | --- |
| `live_reads.event_reads` | Reads of new run events by the tails of the API processes, one query each, not the replay a stream reads when it opens (probe `live_reads` of the run tail) |
| `live_reads.wakes_at_a_tail` | Wakes that reached a tail with viewers; a run watched in two processes counts its wakes and its reads in both |
| `live_reads.event_reads_per_wake` | The two above divided: about one, however many watch, as long as a tail reads once per wake |
| `live_reads.event_reads_per_viewer_second` | Event reads per second per viewer; a viewer is a run stream or a run subscription of a bundled stream the load held open, `live_reads.run_viewers_median` of them |
| `live_reads.gate_reads`, `gate_reads_per_frame` | Reads of a viewer's authorization generation by the frame gates, one query each, also per keepalive of a quiet stream, and per frame the load received on its run and bundled streams; a gate keeps its decision for at most a quarter of a second, so a revocation ends a stream within a quarter of a second, at the first frame after it |
| `api_threads_per_process` | The highest peak and the highest median of the threads of one API process |
| `runs_list_bytes` | Body bytes of the `GET /v1/runs` answers after decompression: their number, the median within 4 % and the largest |
| `valkey_commands_per_second`, `wake_stream_length` | Commands of the job queue's Valkey per second, and the entries of the wake stream `inqtrix:live:wakes` at the end of the phase |
| `bundled_streams_per_account_max` | The most bundled streams one account held open at once, here and for the whole run |

`load_picture` names the parameters and the number of accounts and tabs;
`comparison.event_reads_per_wake` and `comparison.viewers_per_run` are what a later run
reads from this report as its reference.

A stage of the new picture adds the scenario `run-load.live-promises` and its rules in
`live_promises`. The rules of the base stay as they are:

- `event_reads_per_wake`, with more than one viewer per run: at most the value of the
  reference report at one viewer per run plus 10 %, else red. Without such a reference
  it is a warning with the reason `no_reference`. A named reference that cannot be read,
  was stopped early or has a red scenario other than the base comparison is red
  (`viewer_reference_usable`).
- `api_threads_do_not_grow_with_viewers`: the plateau median of the threads of an API
  process against the reference plus 10 %. It says whether they grow and only warns.
- `bundled_streams_per_account`, with bundling: at most one, else red.
- `revocation_ends_flowing_stream` and `revocation_ends_quiet_stream`, with the probe.

A value that was not measured cannot show that a promise holds and is red.

### The revocation probe

A revoked session must end a flowing stream within a second and a quiet one at its next
keepalive, five seconds. The probe measures it under load. A quarter into the plateau an
account outside the load, which holds no tab and no run of the mix, signs in twice and
starts a run of `research_compact`. Its first session holds two streams: the flowing one,
the run's own stream, and a quiet one, its bundled stream with only the user's
invalidations. The second session follows the same run. As soon as the run delivers a
frame at least every half second and the quiet stream has been silent for a keepalive,
and at most another quarter of the plateau later, the first session signs out. That is
the revocation the streams' live check sees in local mode: it resolves the session of
each request again, and the sign-out deletes it and moves the user's authorization
generation, which ends a flowing stream within a quarter of a second, at the first frame
after it. The second session stays signed in, so its frames show whether the run still
flowed after the sign-out.

`revocation_probe` holds the time from the answer to the sign-out to the end of each
stream. The flowing stream must end in less than a second, the quiet one in at most the
keepalive plus a second. The reading proves itself: if the run did not deliver a frame
at least every half second from a second before the sign-out to a second after it, if
the quiet stream delivered a frame in the keepalive before it, or if a stream ended
before the sign-out was sent, that time stands as a warning and never as passed. A
stream that did not end, a refused sign-out and a probe that could not start are red.
The probe's account is erased with the others; its requests count in no number of the
load, its run is one more run on the stack.

How parallel the tools of a turn and the searches of a round really run cannot be
read from this load: the stand-in's delays are drawn, and the events of a turn are
written together whether its work ran side by side or not. `run-load/trace_timing.py`
reads it from the span timestamps of run trace exports of real runs.

| Scenario | Passes when |
| --- | --- |
| `run-load.provisioned` | The target is proven and every account, tab and collection exists |
| `run-load.workload-completed` | At least 90 % of the started root runs finished regularly; a plausibility check, no acceptance limit |
| `run-load.stand-in-covered` | At most 2 % of the provider calls had no recording to answer from |
| `run-load.events-complete` | Every run that reached its end received each of its events exactly once, at least one such run exists, and events arrived live and not only by polling |
| `run-load.load-applied` | The stage reached the stack: active roots near the target, every tab with its user stream, few rejections, failed requests and dropped streams, readable results, no early stop, and rest, idle and plateau no longer than planned; a defect that breaks a path would otherwise lower the load and improve every other number, and a host that sleeps through a phase leaves numbers that look fine |
| `run-load.report-written` | The report was written and read back |
| `run-load.no-residue` | No account of the run is listed any more, every table was read and no row of its accounts remains, and no cleanup step failed |
| `run-load.baseline-holds` | Only with `INQTRIX_RUN_LOAD_BASELINE`, otherwise `not_run` and missing from `--list` |
| `run-load.live-promises` | Only in `l1-live`: none of the rules in `live_promises` is red |

A base file is an earlier report, or `{"reports": [first, second, ...]}` to show how
far one state scatters by itself. Use several: four runs of the same code spread the
p95 delivery delay from 363 to 537 ms, and the first two of them lay only 4 % apart.
A report that was stopped early or has a red scenario is no base; being red only
against an older base does not count. The rules: more than 10 % more transactions
per provider call is red, counted net of the idle rate over the plateau, commits and
rollbacks together; more connections in a container of any application service than
the base had, plus the range across the base reports, is red; a median delivery
delay above the highest base by more than the tolerance is red, and inside the
tolerance a visible warning, the tolerance being the range across the base reports
and at least two histogram buckets; a p95 delivery delay above 1 second or an
event-loop lag p99 above 50 ms in the plateau is red; another stage, another setup
(scenario file, stand-in latency and selection, replicas) or a value that was not
measured is red as well. The threads of a worker are judged on the median over the
plateau, not the peak: more than 10 % above the highest base is red; a base from
before this measure judges nothing, and the report names the rule as a warning with
the reason `no_base_measure`. Against the base the p95 only warns, because in those four
runs it moved by half while the median moved by two buckets, and the same holds for
the p95 of submit, first event, lists and result.

The temporary accounts carry an address bound to the run by a digest. Before the
engine can create one, the adapter registers one ledger entry that erases exactly
those addresses, with at most eight at a time. The engine erases them itself after
a normal run and counts what remains through `/v1/admin/users`; the entry then
finds nothing. After an interruption the engine has four minutes to wind down, and
the entry does what is left. It tries a refused erasure again for up to two minutes,
because the product refuses while a run of the account is still stopping, and what
remains after that ends the run as `cleanup_failed`. The log inspection stays
`not_run` for this profile.
